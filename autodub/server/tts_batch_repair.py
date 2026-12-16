"""Measured speed, silence, rewrite and same-speaker overflow rescue."""
from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..tts.pacing import budget_seconds, cue_fingerprint, max_syllables, speech_units, syllables, unit_gap
from ..utils import raise_if_cancelled
from ..translate.pacing_constraints import repair_glossary, dedupe_adjacent_repetition, pacing_numbers
from pacing.budget import has_spoken_content


def _safe_candidate(unit, text, glossary):
    import re
    if not isinstance(text, str) or not text.strip():
        return None, 'Mô hình trả lời rỗng/sai kiểu; giữ bản trước.'
    if not has_spoken_content(text):
        return None, 'Đề xuất chỉ có dấu câu/ký hiệu, không có nội dung đọc; giữ bản trước.'
    text = repair_glossary(' '.join(text.split()), unit['source_text'], glossary)
    if re.search(r'[\u3400-\u9fff]|\b(?:placeholder|TODO)\b|\.\.\.|…', text):
        return None, 'Đề xuất còn chữ nguồn/placeholder/cắt cụt.'
    if pacing_numbers(text) != pacing_numbers(unit['text']):
        return None, 'Đề xuất thay đổi chữ số.'
    for key, entry in glossary.items():
        vi = entry.get('vi', '') if isinstance(entry, dict) else ''
        if vi and vi != key and (vi in unit['text'] or key in unit['source_text']) and vi.casefold() not in text.casefold():
            return None, 'Đề xuất thiếu thuật ngữ '+vi
    if text == ' '.join(unit['text'].split()):
        return None, 'Lời được giữ nguyên; cần mượn khoảng lặng hoặc gộp đúng ngữ cảnh.'
    if syllables(text) > syllables(unit['text']):
        return None, 'Lời chưa ngắn hơn; chuyển sang thử gộp cùng ngữ cảnh.'
    return text, ''


def _dedupe_adjacent_repetition(text):
    return dedupe_adjacent_repetition(text)


def _candidate_key(text):
    """Skip exact proposals; punctuation changes can alter measured prosody."""
    return ' '.join(text.split())


def _candidate_measurement(value, pacing_config=None):
    """Keep complete transformed measurements separate from natural seconds.

    Float callbacks remain supported by the pure legacy/test interface. Once
    actual tempo evidence is supplied, absent or invalid factors fail closed;
    an analytical duration cannot replace a failed complete-audio probe.
    """
    if not isinstance(value,dict):
        duration = float(value)
        tempos = None
    else:
        duration = float(value.get('natural_s',value.get('raw_duration')))
        values = value.get('tempo_durations')
        if not isinstance(values,dict):
            raise ValueError('Phép đo audio phải có tempo_durations rõ ràng.')
        tempos = {}
        ceiling = pacing_config.speed_soft_max if pacing_config is not None else math.inf
        tolerance = pacing_config.cut_tolerance if pacing_config is not None else .05
        for factor,actual in values.items():
            factor = float(factor)
            if not math.isfinite(factor) or not 1 <= factor <= ceiling:
                raise ValueError('Hệ số của phép đo tempo không hợp lệ.')
            if factor in tempos:
                raise ValueError('Phép đo tempo trùng hệ số.')
            if actual is None:
                tempos[factor] = None
                continue
            actual = float(actual)
            tempos[factor] = (actual if math.isfinite(actual) and actual > 0
                and abs(duration/factor-actual) <= tolerance else None)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('Thời lượng audio tự nhiên phải hữu hạn và dương.')
    return duration,tempos


def _candidate_seconds(duration, tempos, speed):
    if speed == 1:
        return duration
    if tempos is None:
        return duration/speed
    actual = tempos.get(float(speed))
    return actual if actual is not None else math.inf


def _proposal_failure_feedback(previous, window, speed):
    """Compact failures at the current physical window, without guessing TTS."""
    latest = {}
    for row in previous:
        text = row.get('proposal')
        if isinstance(text,str) and type(row.get('semantic_equivalent')) is bool:
            latest[_candidate_key(text)] = row
    failures = []
    for text,row in latest.items():
        reason = row.get('rejected')
        duration = row.get('natural_s')
        actual = None
        if (row.get('semantic_equivalent') is True and isinstance(duration,(int,float))
                and math.isfinite(duration) and duration > 0):
            reading = _candidate_seconds(duration,row.get('tempo_durations'),speed)
            if math.isfinite(reading):
                actual = reading
        measured_nonfit = actual is not None and actual > window+1e-9
        semantic_failed = row.get('semantic_equivalent') is False
        if measured_nonfit or semantic_failed:
            failures.append(dict(text_vi=text,reason=reason or 'Audio đã đo không vừa cửa sổ hiện tại.',
                semantic_equivalent=row.get('semantic_equivalent'),natural_s=duration,
                measured_s=actual,measured_speed=speed,current_window_s=window,
                previous_window_s=row.get('prospective_budget_sec'),
                excess_s=max(0.,actual-window) if actual is not None else None,
                failure_kind='measured_nonfit' if measured_nonfit else 'semantic_rejected'))
    return failures


def _strict_sentence_joiner(cues, pacing_config):
    """Use the same immutable source ownership as the timeline validator.

    Sharing a narrator or conversational context is not proof that two complete
    sentences may share a voice start. The core source grouping is the proof;
    its speaker, scene, chapter and hard boundary checks still apply at the edge.
    """
    from pacing.config import PacingConfig
    from pacing.models import Cue
    from pacing.timeline import can_join, group_sentences
    config = PacingConfig.from_mapping(pacing_config)
    source = tuple(Cue.from_object(cue) for cue in cues)
    by_id = {cue.index:cue for cue in source}
    owners = {cue.index:group.group_id for group in group_sentences(source,config)
              for cue in group.cues}
    def permitted(left, right):
        before, after = tuple(left['cue_ids']), tuple(right['cue_ids'])
        if not before or not after or any(index not in by_id for index in before+after):
            return False
        owner = owners[before[0]]
        if any(owners[index] != owner for index in before+after):
            return False
        return can_join(by_id[before[-1]],by_id[after[0]],config,
                        first_start=by_id[before[0]].start,cue_count=len(before))
    return permitted


def _planning_rewrite_ids(report, units):
    """Return only the actual core planning failures, with explicit evidence.

    An empty list means no failed groups. Missing/malformed evidence cannot
    silently make every source-slot overflow a provider rewrite candidate.
    """
    clips = report.get('clips')
    if not isinstance(clips,list):
        raise ValueError('Danh sách lỗi planning phải là mảng clips rõ ràng.')
    if 'count' in report and (type(report['count']) is not int or report['count'] != len(clips)):
        raise ValueError('Số lỗi planning không khớp danh sách clips.')
    by_id = {unit['index']:unit for unit in units}
    eligible = set()
    for clip in clips:
        index = clip.get('index') if isinstance(clip,dict) else None
        if type(index) is not int or index not in by_id or index in eligible:
            raise ValueError('Lỗi planning phải tham chiếu một cụm nguồn hợp lệ, không lặp.')
        if 'cue_ids' in clip:
            ids = clip['cue_ids']
            if (not isinstance(ids,list) or any(type(i) is not int for i in ids)
                    or ids != list(by_id[index]['cue_ids'])):
                raise ValueError('Cue của lỗi planning không khớp cụm nguồn đã đo.')
        eligible.add(index)
    return frozenset(eligible)


def _merge_overflow_history(rows, signature, histories):
    """Bind old measured overflow coverage only to matching canonical clocks.

    Historical natural durations are retained as diagnostics, never used to
    fit the new recordings. Validate every entry before deduplicating groups.
    """
    source = {row.get('index',position):row for position,row in enumerate(rows,1)}
    positions = {row.get('index',position):position for position,row in enumerate(rows,1)}
    if len(source) != len(rows) or any(type(index) is not int for index in source):
        raise ValueError('Overflow history: ID nguồn phải là số nguyên duy nhất.')
    observed = {}
    def bound(value,expected):
        return (type(value) in (int,float) and math.isfinite(value)
                and abs(value-expected)<=1e-6)
    def source_text(value):
        import re
        return re.sub(r'(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])','', ' '.join(value.split()))
    for label,history in histories:
        if not isinstance(history,dict) or not isinstance(history.get('clips'),list):
            raise ValueError(f'Overflow history {label}: thiếu mảng clips hợp lệ.')
        if ('source_cues_signature' in history
                and history['source_cues_signature'] != signature):
            raise ValueError(f'Overflow history {label}: chữ ký nguồn đã thay đổi; chưa được phép bỏ lịch sử cũ.')
        if ('count' in history and (type(history['count']) is not int
                or history['count'] != len(history['clips']))):
            raise ValueError(f'Overflow history {label}: count không khớp clips.')
        for clip in history['clips']:
            ids = clip.get('cue_ids') if isinstance(clip,dict) else None
            if (not isinstance(ids,list) or not ids or any(type(index) is not int or index not in source for index in ids)
                    or [positions[index] for index in ids] != sorted({positions[index] for index in ids})):
                raise ValueError(f'Overflow history {label}: cue_ids lạ, lặp hoặc sai thứ tự nguồn.')
            if 'index' in clip and (type(clip['index']) is not int or clip['index'] != ids[0]):
                raise ValueError(f'Overflow history {label}: index không khớp cue đầu cụm.')
            start = min(source[index]['start'] for index in ids)
            end = max(source[index]['end'] for index in ids)
            span = clip.get('source_span')
            if span is None:
                old_start,old_end = clip.get('start'),clip.get('end')
            elif isinstance(span,dict):
                old_start,old_end = span.get('start'),span.get('end')
            elif isinstance(span,(list,tuple)) and len(span)==2:
                old_start,old_end = span
            else:
                raise ValueError(f'Overflow history {label}: source_span sai kiểu.')
            if not bound(old_start,start) or not bound(old_end,end):
                raise ValueError(f'Overflow history {label}: mốc cụm {ids} khác min start/max end nguồn hiện tại.')
            if 'source_text' in clip and (not isinstance(clip['source_text'],str)
                    or source_text(clip['source_text']) != source_text(' '.join(source[index].get('src','') for index in ids))):
                raise ValueError(f'Overflow history {label}: lời nguồn của cụm {ids} đã thay đổi.')
            observed.setdefault(tuple(ids),dict(clip))
    return dict(source_cues_signature=signature,clips=list(observed.values()),count=len(observed),
        scope='All validated measured overflow groups over this source cue timeline, including initial and previous attempts.')


def rescue_overflows(units, ask, measure, *, syl_per_sec, speed_cap=1.25,
                     overhang=.75, gap=.08, total=None, glossary=None,
                     rounds=4, batch_size=35, can_join=None, prepare_joins=None, checkpoint=None, log=None,
                     exempt_tiny=True, pacing_config=None, speed_target=None, round_state=None,
                     eligible_ids=None):
    """Pure orchestration: measure returns natural seconds, never a text estimate.

    units must cover all current speech, not just overflows. Results retain
    source cue IDs; no tail can be cut and no proposed clip enters a next unit.
    """
    from ..translate.semantic import read_json
    if pacing_config is not None:
        from pacing.config import PacingConfig
        pacing_config = PacingConfig.from_mapping(pacing_config)
        if abs(float(speed_cap) - pacing_config.speed_cap) > 1e-9:
            raise ValueError('Trần rescue khác PacingConfig; không được âm thầm ghi đè.')
        overhang, gap = pacing_config.max_borrow, pacing_config.min_gap_guard
        rounds, batch_size = pacing_config.max_rounds, pacing_config.rewrite_batch_size
    planning_speed = float(speed_target) if speed_target is not None else float(speed_cap)
    if not 1 <= planning_speed <= speed_cap:
        raise ValueError('speed_target phải trong [1, speed_cap].')
    short_syllables = max(2,pacing_config.short_syllables) if pacing_config is not None else 2
    tightening = pacing_config.rewrite_tightening if pacing_config is not None else .10
    if log:
        log(f'Cứu nhịp đọc: max_speed={speed_cap:.2f}x, speed_target={planning_speed:.2f}x; '
            f'gap={gap:.3f}s, max_borrow={overhang:.3f}s.','info')
    glossary = glossary or {}
    units = [dict(unit) for unit in units]
    if pacing_config is not None:
        for unit in units:
            count = unit.setdefault('original_syllables',syllables(unit['text']))
            if type(count) is not int or count < 0:
                raise ValueError('Âm tiết lời Việt gốc phải là số nguyên không âm.')
    if eligible_ids is not None:
        eligible_ids = tuple(eligible_ids)
        known_ids = {unit['index'] for unit in units}
        if any(type(index) is not int or index not in known_ids for index in eligible_ids):
            raise ValueError('Ứng viên rewrite phải tham chiếu ID cụm nguồn hợp lệ.')
        eligible_ids = frozenset(eligible_ids)
    eligible_cues = (frozenset(cue for u in units if u['index'] in eligible_ids for cue in u['cue_ids'])
                     if eligible_ids is not None else None)
    counts = dict(a=0, b=0, c=0, d=0, e=0)
    history, remaining = [], []
    def slot(i, allowance=overhang):
        u = units[i]
        if pacing_config is not None:
            from pacing.budget import effective_slot
            if allowance == 0:
                return max(0., min(u['end'], units[i+1]['start'] - gap if i+1 < len(units)
                    else total if total is not None else u['end']) - u['start'])
            return effective_slot(u['start'],u['end'],units[i+1]['start'] if i+1<len(units) else None,
                                  config=pacing_config,total=total)
        return budget_seconds(u['start'], u['end'], units[i+1]['start'] if i+1 < len(units) else None,
                              overhang=allowance, gap=unit_gap(u,gap), total=total)
    def reading_seconds(u):
        if 'measured_s' in u:
            # A failed transformed clip is authoritative even if the natural
            # duration divided by the cap predicted that it would fit.
            try:
                duration = float(u['measured_s'])
                speed = float(u.get('measured_speed', speed_cap))
            except (TypeError, ValueError):
                return math.inf
            if (not math.isfinite(duration) or duration < 0
                    or (duration == 0 and u['natural_s'] > 0) or not 1 <= speed <= (
                        pacing_config.speed_soft_max if pacing_config is not None else speed_cap)):
                return math.inf
            return duration
        return _candidate_seconds(u['natural_s'],u.get('tempo_durations'),planning_speed)
    def overflow():
        return [i for i, u in enumerate(units) if reading_seconds(u) > slot(i)+.003]
    def unresolved():
        return [i for i in overflow() if eligible_cues is None or eligible_cues.intersection(units[i]['cue_ids'])]
    raw_before = sum(u['natural_s'] > slot(i, 0.)+.003 for i, u in enumerate(units))
    for i, u in enumerate(units):
        if u['natural_s'] > slot(i, 0.)+.003:
            if reading_seconds(u) <= slot(i, 0.)+.003:
                counts['a'] += 1
            elif reading_seconds(u) <= slot(i)+.003:
                counts['b'] += 1
    before = len(overflow())
    eligible_before = len(unresolved())
    # The configured gap is a preference, not permission to truncate a word.
    # Use part of it only when the whole utterance still ends before the next.
    for i in overflow() if pacing_config is None else []:
        u=units[i]
        available=budget_seconds(u['start'],u['end'],units[i+1]['start'] if i+1<len(units) else None,
                                 overhang=overhang,gap=0.,total=total)
        if reading_seconds(u) <= available+.003:
            u.update(gap_after=0.,gap_rescued=True)
            counts['b']+=1
            history.append(dict(step='b',id=u['index'],gap_after=0.,budget_sec=available,natural_s=u['natural_s']))
    if checkpoint:
        checkpoint(units,counts,history)
    reasons, previous_proposals, proposal_feedback, pending_rebuild = {}, {}, {}, set()
    candidate_limit = pacing_config.rewrite_candidates_per_group if pacing_config is not None else 1
    next_check_id = max((unit['index'] for unit in units),default=0)+1
    batch_size = int(batch_size) if pacing_config is not None else max(30,min(40,int(batch_size)))
    round_limit = pacing_config.max_rounds if pacing_config is not None else 4
    if round_state is None:
        round_state = dict(max_rounds=round_limit,used_rounds=0)
    if (round_state.get('max_rounds') != round_limit
            or type(round_state.get('used_rounds')) is not int
            or not 0 <= round_state['used_rounds'] <= round_limit):
        raise ValueError('Ngân sách vòng pacing không khớp cấu hình hoặc đã bị sửa.')
    proposal_feedback = round_state.setdefault('proposal_feedback',{})
    proposal_sources = round_state.setdefault('proposal_sources',{})
    if not isinstance(proposal_feedback,dict) or not isinstance(proposal_sources,dict):
        raise ValueError('Phản hồi rewrite phải cùng trạng thái vòng đã xác thực.')
    for unit in units:
        index = unit['index']
        identity = [list(unit['cue_ids']),unit['start'],unit['end'],unit['source_text']]
        if index in proposal_feedback and proposal_sources.get(index) != identity:
            proposal_feedback.pop(index,None)
        prior = proposal_feedback.get(index,[])
        if not isinstance(prior,list) or any(not isinstance(record,dict) for record in prior):
            raise ValueError('Lịch sử phương án rewrite không đúng schema.')
        proposal_sources[index] = identity
        if prior:
            previous_proposals[index] = next((record['proposal'] for record in reversed(prior)
                if isinstance(record.get('proposal'),str)),'')
            reasons[index] = prior[-1].get('rejected','')
    prospective_slots = None
    def rewrite_slot(i):
        return prospective_slots[i] if prospective_slots is not None else slot(i)
    def rewrite_limit(i, round_number):
        u = units[i]
        local_rate = min(syl_per_sec,syllables(u['text'])/max(.01,u['natural_s']))
        available = rewrite_slot(i)
        population = max_syllables(available,local_rate,planning_speed)
        measured = math.floor(syllables(u['text'])*available*planning_speed/max(.01,u['natural_s'])*(1-tightening)**round_number)
        calibrated_population = max_syllables(available,syl_per_sec,planning_speed)
        if pacing_config is not None and calibrated_population >= short_syllables:
            # Tightening must not turn a supported two-syllable utterance into
            # an impossible one-syllable request. A slow old phrase does not
            # prove that a new two-syllable recording cannot fit the calibrated
            # voice window. This floor permits an attempt; measured audio and
            # the rebuilt joint timeline still decide whether it fits.
            population = max(short_syllables,population)
            measured = max(short_syllables,measured)
        return min(population,measured)
    for local_round in range(min(round_limit,max(0,int(rounds)))):
        pending = [i for i in unresolved() if units[i]['index'] not in pending_rebuild and (
                   (pacing_config is None and not exempt_tiny)
                   or units[i].get('original_syllables',syllables(units[i]['text']))>short_syllables)]
        if pacing_config is not None and pending:
            from pacing.planner import placement_windows
            windows = placement_windows(units,pacing_config,total)
            # A neighbor that also needs rewriting does not invalidate an upper
            # bound for this prompt. Only the rebuilt measured joint plan can
            # authorize placement of the shortened recordings.
            prospective_slots = [window.slot_effective for window in windows]
        if pacing_config is not None:
            supported = []
            for i in pending:
                if rewrite_limit(i,round_state['used_rounds']+1) < short_syllables:
                    reasons[units[i]['index']] = 'Ngân sách quá ngắn để rút gọn đủ nghĩa; giữ lời và chuyển mượn/gộp thời gian.'
                else:
                    supported.append(i)
            pending = supported
        if not pending:
            break
        if round_state['used_rounds'] >= round_limit:
            for i in pending:
                reasons[units[i]['index']] = 'Đã hết ngân sách rút gọn của lần chạy; giữ lời trước.'
            if log:
                log(f'Đã dùng {round_limit}/{round_limit} vòng rút gọn; max_speed={speed_cap:.2f}x.','info')
            break
        round_state['used_rounds'] += 1
        round_number = round_state['used_rounds']
        accepted = 0
        for lo in range(0, len(pending), batch_size):
            raise_if_cancelled()
            batch = pending[lo:lo+batch_size]
            payload = []
            for i in batch:
                u = units[i]
                # Measured feedback is tighter than the population voice rate.
                # Quantized atempo needs a little headroom. Never force a
                # one-syllable cue into an empty sentence.
                limit = max(short_syllables if pacing_config is not None else 1,rewrite_limit(i,round_number))
                required_speed = (planning_speed if speed_target is not None or pacing_config is None
                                  else pacing_config.speed_soft_max)
                failures = _proposal_failure_feedback(proposal_feedback.get(u['index'],[]),
                                                      rewrite_slot(i),required_speed)
                prosody_references = [row['text_vi'] for row in failures if row['failure_kind']=='measured_nonfit']
                payload.append(dict(id=u['index'], cue_ids=u['cue_ids'], src=u['source_text'],
                    text_vi=u['text'], budget_sec=rewrite_slot(i), max_syllables=limit,
                    strict_budget_sec=slot(i),
                    budget_scope='prospective_guarded_joint_window' if pacing_config is not None else 'guarded_source_window',
                    natural_s=u['natural_s'], speed_cap=speed_cap, speed_target=planning_speed,
                    previous_translation=u.get('previous_translation',''),
                    previous_proposal=previous_proposals.get(u['index'],''),
                    previous_proposals=proposal_feedback.get(u['index'],[]),
                    failed_proposals=failures,
                    prosody_references=prosody_references,
                    candidate_policy=dict(max_candidates=candidate_limit,max_shared_rounds=round_limit,
                        original_syllables=u.get('original_syllables',syllables(u['text'])),
                        min_request_syllables=short_syllables if pacing_config is not None else 1,
                        never_force_one_syllable=pacing_config is not None,
                        source_is_interrogative=any(mark in u['source_text'] for mark in ('?','？')),
                        preserve_interrogative_meaning=True,
                        avoid_exact_failed_text=True,
                        request_same_word_prosody_variant=bool(prosody_references),
                        punctuation_change_requires_independent_semantics_and_full_tts=True),
                    max_candidates=candidate_limit,
                    previous_rejection=reasons.get(u['index'],''),
                    context_before=[v['source_text'] for v in units[max(0,i-3):i]],
                    context_after=[v['source_text'] for v in units[i+1:i+4]],
                    glossary={k:v for k,v in glossary.items() if k in u['source_text'] or (isinstance(v,dict) and v.get('vi') in u['text'])}))
            prompt = ('Rút gọn lời Việt THEO CỤM để lồng tiếng. Giữ mọi ý chính, tên, số, vai nói/nghe, '
                'phủ định và trình tự hành động. Không thêm chi tiết, không cắt cụt, không placeholder. '
                'Dùng đúng glossary. Mỗi cụm tối đa max_syllables âm tiết (từ cách nhau bởi dấu cách); '
                'không tự ước lượng thời gian. Có thể viết lại ở cấp cụm, không yêu cầu từng cue ngắn hơn. '
                'Viết lại bằng từ ngắn và cách nói tự nhiên, không dịch từng chữ Hán. '
                'Dọn ý lặp sát nhau, ví dụ "Ăn cơm, ăn cơm." thành "Ăn cơm." khi nguồn chỉ có một ý; '
                'không bỏ lời nhấn mạnh hoặc lời gọi lặp có ý nghĩa trong nguồn. '
                'previous_translation là bản trước có cùng nguồn/mốc, có thể dùng lại nếu đủ nghĩa và ngắn hơn. '
                'Đọc previous_rejection và previous_proposals gồm mọi audio đã đo/đề xuất bị từ chối; '
                'ưu tiên đổi từ và cách diễn đạt thay vì lặp đề xuất cũ. '
                'failed_proposals nêu các bản KHÔNG ĐƯỢC lặp y nguyên: semantic_rejected sai nghĩa; '
                'measured_nonfit đã đo còn dài hơn current_window_s ở measured_speed, excess_s là phần còn tràn. '
                'Phải trả phương án khác, không dùng lại bản đo thất bại làm text_vi hoặc alternatives. '
                'Dấu phẩy có thể làm TTS nghỉ lâu: được đổi dấu ngắt mà giữ cú pháp và đủ nghĩa; '
                'bản cùng số tiếng nhưng ít nghỉ hơn vẫn được đo audio thực. '
                'Cho mỗi cụm tối đa max_candidates phương án, ưu tiên KHÁC TỪ VỰNG; '
                'cũng được thử cùng từ với ít dấu nghỉ hơn khi cú pháp và nghĩa vẫn đúng. '
                'Nếu prosody_references không rỗng, dành ít nhất một phương án cho cùng từ nhưng '
                'dấu ngắt/nhịp đọc khác để giảm nghỉ; giữ chức năng nghi vấn/cảm thán và sắc thái của nguồn. '
                'Có thể thay dấu kết câu khi từ và ngữ cảnh vẫn giữ hành động hỏi, nhưng phải qua '
                'kiểm tra nghĩa độc lập và TTS đầy đủ; không tự bảo rằng bỏ dấu là đã vừa audio. '
                'Mỗi phương án tự giữ đủ nghĩa; '
                'text_vi là phương án chính, alternatives là danh sách các phương án khác (có thể rỗng). '
                'Nếu một âm tiết không thể rút nữa, giữ nguyên. '
                'Trả JSON {"groups":[{"id":1,"text_vi":"...","alternatives":["..."]}]}; '
                'đủ mọi id, không lời giải thích. Vòng '+str(round_number)+'\n'+json.dumps(payload,ensure_ascii=False))
            try:
                response = read_json(ask(prompt))
                entries = response.get('groups', [])
                if not isinstance(entries,list):
                    raise ValueError('groups phải là danh sách.')
                proposed, duplicate_ids = {}, set()
                for entry in entries:
                    if not isinstance(entry,dict) or type(entry.get('id')) is not int:
                        continue
                    if entry['id'] in proposed:
                        duplicate_ids.add(entry['id'])
                    proposed[entry['id']] = entry
                for index in duplicate_ids:
                    proposed[index] = dict(text_vi=None)
            except InterruptedError:
                raise
            except Exception as exc:
                history.append(dict(round=round_number, ids=[units[i]['index'] for i in batch], error=str(exc)))
                for i in batch:
                    reasons[units[i]['index']] = 'Lỗi yêu cầu theo lô: '+str(exc)
                continue
            candidates = []
            records = {}
            cached_measurements = {}
            for i in batch:
                u = units[i]
                entry = proposed.get(u['index'],{})
                alternatives = entry.get('alternatives',[])
                proposals = [entry.get('text_vi')]
                if isinstance(alternatives,list):
                    proposals.extend(alternatives)
                else:
                    proposals.append(alternatives)
                previous = proposal_feedback.setdefault(u['index'],[])
                seen = {_candidate_key(row['proposal']) for row in previous
                        if isinstance(row.get('proposal'),str)}
                reusable = {_candidate_key(row['proposal']):row for row in previous
                    if isinstance(row.get('proposal'),str) and row.get('semantic_equivalent') is True
                    and isinstance(row.get('natural_s'),(int,float)) and math.isfinite(row['natural_s'])
                    and row['natural_s'] > 0}
                required_speed = (planning_speed if speed_target is not None or pacing_config is None
                                  else pacing_config.speed_soft_max)
                blocked = {row['text_vi']:row for row in _proposal_failure_feedback(previous,rewrite_slot(i),required_speed)
                           if row['failure_kind']=='measured_nonfit'}
                batch_seen = set()
                valid_count = 0
                for position,proposal in enumerate(proposals):
                    if isinstance(proposal,str):
                        proposal = _dedupe_adjacent_repetition(proposal)
                    if position == 0 and (proposal == u['text'] or not isinstance(proposal,str) or not proposal.strip()):
                        deduped = _dedupe_adjacent_repetition(u['text'])
                        if deduped != u['text']:
                            proposal = deduped
                    record = dict(round=round_number,id=u['index'],proposal=proposal,
                        prospective_budget_sec=rewrite_slot(i),strict_budget_sec=slot(i))
                    history.append(record)
                    previous.append(record)
                    if isinstance(proposal,str):
                        previous_proposals[u['index']] = proposal
                    text,reason = _safe_candidate(u,proposal,glossary)
                    if not isinstance(alternatives,list) and position > 0:
                        text,reason = None,'alternatives phải là danh sách các câu Việt.'
                    if text:
                        key = _candidate_key(text)
                        cached = reusable.get(key)
                        if key in blocked:
                            failure = blocked[key]
                            text,reason = None,'Audio cùng bản đã đo vẫn không vừa cửa sổ hiện tại; cần phương án khác.'
                            record.update(prior_measured_nonfit=True,measured_s=failure['measured_s'],
                                measured_speed=failure['measured_speed'],excess_s=failure['excess_s'])
                        elif key in batch_seen or (key in seen and cached is None):
                            text,reason = None,'Đề xuất trùng bản đã thử; cần phương án khác.'
                        elif valid_count >= candidate_limit:
                            text,reason = None,'Đề xuất vượt số phương án của PacingConfig.'
                        else:
                            seen.add(key)
                            batch_seen.add(key)
                            valid_count += 1
                    if text:
                        # Keep the first check ID compatible with old single-
                        # proposal callbacks; all alternatives get unique IDs.
                        check_id = u['index'] if valid_count == 1 else next_check_id
                        if valid_count != 1:
                            next_check_id += 1
                        candidates.append((i,text,check_id))
                        records[check_id] = record
                        if cached is not None:
                            tempos = cached.get('tempo_durations')
                            cached_measurements[check_id] = (dict(natural_s=cached['natural_s'],
                                tempo_durations=tempos,tempo_errors=cached.get('tempo_errors',{}))
                                if tempos is not None else cached['natural_s'])
                            record['reused_measurement'] = True
                    else:
                        record['rejected'] = reason
                        reasons[u['index']] = reason
            # One independent semantic batch checks every lexical candidate,
            # with distinct IDs; one group's approval cannot approve another.
            if candidates:
                checked = {}
                check_payload = [dict(id=check_id,source_group_id=units[i]['index'],
                    src=units[i]['source_text'],before=units[i]['text'],after=text,budget_sec=round(float(rewrite_slot(i)),3),
                    context_before=[v['source_text'] for v in units[max(0,i-3):i]],
                    context_after=[v['source_text'] for v in units[i+1:i+4]]) for i,text,check_id in candidates]
                try:
                    checked = read_json(ask('Kiểm tra nghiêm ngặt các cặp lời lồng tiếng. '
                        'after phải giữ nghĩa của src: tên/số, phủ định, chủ thể, đối tượng, hành động, '
                        'thời điểm và mức độ. Được bỏ từ đệm/lặp. Nếu chưa chắc chắn equivalent=false. '
                        'before là bản dịch tham khảo, có thể sai; nếu after sửa đúng lỗi của before theo src thì '
                        'equivalent=true và reason phải nêu rõ lỗi đã sửa. '
                        'Đánh giá đủ ngữ cảnh: được lược chỉ định/chủ ngữ đã rõ (như "thế này") khi vẫn nói về đúng đối tượng; '
                        'được bỏ lời lặp, từ đệm; câu hỏi vẫn phải là câu hỏi và phủ định/số/tên không được đổi. '
                        'Đánh giá nghĩa cả câu và thành ngữ, không bắt giữ từng chữ Hán hay cấu trúc dài của before. '
                        'Mỗi id là một phương án độc lập; source_group_id chỉ nối phương án với nguồn, '
                        'không được dùng một kết quả để duyệt các phương án khác. '
                        'Ví dụ "xin thưa" vẫn giữ hành động xin được nói; "canh lăng" vẫn là trông coi lăng. '
                        'Câu có budget_sec dưới 0.8 giây là lời rất ngắn trong phim: được lược chủ ngữ đã rõ, '
                        'lời gọi/từ âu yếm (baby, cưng, anh ơi, em yêu) và từ đệm, miễn giữ đúng ý chính, '
                        'không đổi phủ định/số/tên; ví dụ "Baby, I\'m yours" -> "Của em." là tương đương. '
                        'Trả JSON {"checks":[{"id":1,"equivalent":true,"reason":""}]}.\n'
                        +json.dumps(check_payload,ensure_ascii=False)))
                    check_rows = checked.get('checks',[])
                    if not isinstance(check_rows,list):
                        raise ValueError('checks phải là danh sách.')
                    history.append(dict(round=round_number,meaning_checks=check_rows))
                    decisions,duplicates = {},set()
                    for row in check_rows:
                        if not isinstance(row,dict) or type(row.get('id')) is not int:
                            continue
                        if row['id'] in decisions:
                            duplicates.add(row['id'])
                        decisions[row['id']] = row
                    passed = {index for index,row in decisions.items()
                              if row.get('equivalent') is True and index not in duplicates}
                except InterruptedError:
                    raise
                except Exception:
                    passed,decisions = set(),{}
                safe = []
                for i,text,check_id in candidates:
                    record = records[check_id]
                    record['meaning_check_id'] = check_id
                    record['source_group_id'] = units[i]['index']
                    record['semantic_equivalent'] = check_id in passed
                    if check_id in passed:
                        safe.append((i,text,check_id))
                    else:
                        detail = decisions.get(check_id,{}).get('reason','')
                        reason = 'Kiểm tra nghĩa chưa xác nhận tương đương. '+str(detail)
                        record['rejected'] = reason
                        reasons[units[i]['index']] = reason
                def measured(item):
                    i,text,check_id = item
                    value = None
                    try:
                        value = (cached_measurements[check_id] if check_id in cached_measurements
                                 else measure(dict(units[i],text=text)))
                        duration,tempos = _candidate_measurement(value,pacing_config)
                        return i,text,check_id,duration,tempos,None,value
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        return i,text,check_id,0.,None,str(exc),value
                with ThreadPoolExecutor(max_workers=4) as pool:
                    results = list(pool.map(measured,safe))
                choices = {}
                for i,text,check_id,duration,tempos,error,evidence in results:
                    record = records[check_id]
                    if isinstance(evidence,dict):
                        record['tempo_measurements'] = evidence.get('tempo_durations')
                        record['tempo_errors'] = evidence.get('tempo_errors',{})
                    if error:
                        reason = 'Đo giọng thất bại: '+str(error)
                        record['rejected'] = reason
                        reasons[units[i]['index']] = reason
                        continue
                    record.update(before=units[i]['text'],after=text,natural_s=duration,
                        budget_sec=slot(i),tempo_durations=tempos)
                    planning_duration = _candidate_seconds(duration,tempos,planning_speed)
                    soft_duration = _candidate_seconds(duration,tempos,pacing_config.speed_soft_max) if pacing_config is not None else planning_duration
                    if (pacing_config is not None and syllables(text) <= short_syllables
                            and soft_duration > rewrite_slot(i)):
                        reason = 'Audio đề xuất ngắn vẫn vượt cửa sổ dự kiến ở trần mềm; giữ lời và audio trước.'
                        record.update(rejected=reason,retained_previous=True)
                        reasons[units[i]['index']] = reason
                        continue
                    prospective_fit = (planning_duration <= rewrite_slot(i) if pacing_config is not None
                                       else planning_duration <= slot(i)+.003)
                    short_soft_fit = (pacing_config is not None and syllables(text) <= short_syllables
                                      and soft_duration <= rewrite_slot(i))
                    if (duration >= units[i]['natural_s'] and syllables(text) == syllables(units[i]['text'])
                            and not prospective_fit and not short_soft_fit):
                        reason = 'Đổi dấu/cách nói nhưng audio không ngắn hơn; giữ bản trước.'
                        record['rejected'] = reason
                        reasons[units[i]['index']] = reason
                        continue
                    rank = (0 if prospective_fit else 1 if short_soft_fit else 2,
                            planning_duration,duration)
                    choices.setdefault(i,[]).append((rank,text,duration,tempos,record,planning_duration,short_soft_fit))
                for i,options in choices.items():
                    selected = min(options,key=lambda item:item[0])
                    _,text,duration,tempos,record,planning_duration,short_soft_fit = selected
                    for option in options:
                        option[4]['selected'] = option is selected
                        if option is not selected:
                            option[4]['rejected'] = 'Có phương án đo thực vừa hơn/ngắn hơn trong cùng lô.'
                    units[i].update(text=text,natural_s=duration,rewritten=True)
                    units[i].pop('measured_s',None)
                    units[i].pop('measured_speed',None)
                    units[i].pop('tempo_durations',None)
                    if tempos is not None:
                        units[i]['tempo_durations'] = tempos
                    if planning_duration <= slot(i)+.003:
                        accepted += 1
                        counts['c'] += 1
                    elif pacing_config is not None and (planning_duration <= rewrite_slot(i) or short_soft_fit):
                        pending_rebuild.add(units[i]['index'])
                        record.update(prospective_budget_sec=rewrite_slot(i),pending_actual_rebuild=True)
                        reasons[units[i]['index']] = 'Audio đo lại vừa cửa sổ dự kiến; cần dựng lại toàn bộ timeline để xác nhận.'
                    else:
                        reasons[units[i]['index']] = 'Audio đo lại vẫn dài hơn ngân sách.'
            if checkpoint:
                checkpoint(units, counts, history)
        if log:
            log(f'Rút gọn theo lô vòng {round_number}: max_speed={speed_cap:.2f}x, '
                f'speed_target={planning_speed:.2f}x; {len(pending)} cụm, {accepted} vừa khung; '
                f'còn {len(unresolved())} trong các cụm lỗi đang cứu, '
                f'{len(pending_rebuild)} chờ dựng lại timeline thực.','info')
    # Last automatic option: exact adjacent source union, only with positive
    # speaker/context evidence. Never move starts or cross a dialogue boundary.
    if prepare_joins:
        can_join = prepare_joins(units,overflow())
    attempted = set()
    while True:
        joined = False
        for i in overflow():
            for j in (i-1,i+1):
                if not 0 <= j < len(units):
                    continue
                lo,hi = sorted((i,j))
                left,right = units[lo],units[hi]
                token = (tuple(left['cue_ids']),tuple(right['cue_ids']))
                if token in attempted or can_join is None or not can_join(left,right):
                    continue
                attempted.add(token)
                candidate = dict(left, end=right['end'], cue_ids=left['cue_ids']+right['cue_ids'],
                    text=left['text']+' '+right['text'],source_text=left['source_text']+' '+right['source_text'],
                    original_syllables=left.get('original_syllables',syllables(left['text']))+right.get('original_syllables',syllables(right['text'])),
                    gap_after=unit_gap(right,gap),merged=True)
                # The concatenated text needs its own natural recording; an
                # earlier transformed measurement describes only its left part.
                candidate.pop('measured_s', None)
                candidate.pop('measured_speed', None)
                candidate.pop('tempo_durations', None)
                # Two adjacent short slots may both overflow. A third slot
                # can supply spare time; every added boundary must be proven.
                for last in range(hi,min(len(units),hi+3)):
                    if last > hi:
                        extra=units[last]
                        if not can_join(candidate,extra):
                            break
                        candidate=dict(candidate,end=extra['end'],cue_ids=candidate['cue_ids']+extra['cue_ids'],
                            text=candidate['text']+' '+extra['text'],source_text=candidate['source_text']+' '+extra['source_text'],gap_after=unit_gap(extra,gap),
                            original_syllables=candidate['original_syllables']+extra.get('original_syllables',syllables(extra['text'])))
                    if candidate['end']-candidate['start'] > (pacing_config.max_group_seconds if pacing_config is not None else 12.):
                        break
                    if pacing_config is not None:
                        from pacing.budget import effective_slot
                        budget = effective_slot(candidate['start'],candidate['end'],
                            units[last+1]['start'] if last+1<len(units) else None,config=pacing_config,total=total)
                    else:
                        budget = budget_seconds(candidate['start'],candidate['end'],units[last+1]['start'] if last+1<len(units) else None,
                                                overhang=overhang,gap=unit_gap(candidate,gap),total=total)
                    try:
                        duration,tempos = _candidate_measurement(measure(candidate),pacing_config)
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        reasons[left['index']] = 'Đo cụm gộp thất bại: '+str(exc)
                        break
                    if 0 < _candidate_seconds(duration,tempos,planning_speed) <= budget+.003:
                        n = sum(k in overflow() for k in range(lo,last+1))
                        candidate['natural_s'] = duration
                        if tempos is not None:
                            candidate['tempo_durations'] = tempos
                        units[lo:last+1] = [candidate]
                        counts['d'] += n
                        history.append(dict(step='d',cue_ids=candidate['cue_ids'],natural_s=duration,budget_sec=budget))
                        if checkpoint:
                            checkpoint(units, counts, history)
                        joined = True
                        break
                if joined:
                    break
            if joined:
                break
        if not joined:
            break
    for i in overflow():
        u = units[i]
        remaining.append(dict(id=u['index'],cue_ids=u['cue_ids'],start=u['start'],end=u['end'],
            text=u['text'],natural_s=u['natural_s'],budget_sec=slot(i),
            **({k:u[k] for k in ('measured_s','measured_speed') if k in u}),
            reason=reasons.get(u['index'],'Không có cụm kề cùng người nói/ngữ cảnh đủ thời gian.')))
    counts['e'] = len(remaining)
    return dict(version=1,speed_limit=speed_cap,overflow_before=before,overflow_after=len(remaining),
                raw_overflow_before_speed=raw_before,rescued=counts,remaining=remaining,history=history,units=units,
                proposal_feedback=proposal_feedback,
                rewrite_eligible_overflow_before=eligible_before,rewrite_eligible_overflow_after=len(unresolved()),
                rewrite_rounds_used=round_state['used_rounds'],max_rounds=round_limit)


def repair_batch_voice_track(rows, report, clips_dir, kwargs, tr, cache_path, audit_path, *, commit=None, log=None,
                             speed_target=None, round_state=None):
    from ..translate.api import _api_call
    from ..translate.resume import artifact_paths, load_glossary
    from ..translate.semantic import atomic_json, read_json
    from ..tts.timeline import build_voice_track
    from ..srt_utils import Segment
    from .projects import _segments_from_rows
    from .config_api import _translation_api_params
    provider = str(tr.get('provider') or '').lower()
    if provider == 'browser':
        raise ValueError('Rút gọn theo lô cần nhà cung cấp API.')
    key,model,base,timeout = _translation_api_params(tr,provider)
    glossary = load_glossary(artifact_paths(cache_path)['glossary'],tr)
    ask = lambda prompt:_api_call(prompt,key,model,.15,provider,base,timeout,api_retries=2,allow_model_fallback=False)
    cues = _segments_from_rows(rows)
    for cue,row in zip(cues,rows):
        if 'index' in row:
            cue.index=int(row['index'])
    by_id = {s.index:s for s in cues}
    original_cfg = dict(kwargs.get('semantic_cfg') or {})
    original_cfg.pop('tts_pacing_overrides',None)
    base_spans, _ = speech_units(cues,original_cfg)
    base_groups = {tuple(s.index for s in cues[lo:hi]) for lo,hi in base_spans}
    pacing_config = kwargs.get('pacing_config') or tr.get('pacing_config')
    units = []
    measured_clips = {u.get('index'):u for u in report.get('clips', [])}
    for u in report['units']:
        source = [by_id[i] for i in u['cue_ids']]
        unit = dict(u,source_text=' '.join(s.source_text for s in source),
            previous_translation=' '.join(str((tr.get('tts_translation_fallback') or {}).get(str(s.index),'')) for s in source),
            speaker=source[0].speaker, scene=source[0].scene,chapter=source[0].chapter,
            semantic_group=source[0].semantic_group,hard_boundary=source[0].hard_boundary)
        if pacing_config is not None:
            unit['original_syllables'] = sum(syllables(s.text) for s in source)
        if report.get('phase') == 'measured' and u['index'] in measured_clips:
            clip = measured_clips[u['index']]
            # Also consume older reports whose all-unit rows contain only nat.
            # A missing measurement in a known failed clip must fail closed.
            unit['measured_s'] = clip.get('measured_s', unit.get('measured_s'))
            unit['measured_speed'] = clip.get('speed', unit.get('measured_speed', kwargs['max_speed']))
        units.append(unit)
    eligible_ids = (_planning_rewrite_ids(report,units)
                    if pacing_config is not None and speed_target is None and report.get('phase') in ('planning','measured')
                    else None)
    def measure(unit):
        import hashlib
        token = hashlib.sha256((unit['text']+json.dumps(kwargs,sort_keys=True,default=str)).encode()).hexdigest()[:20]
        work = Path(clips_dir).parent/'tts_batch_measure'/token
        work.mkdir(parents=True,exist_ok=True)
        # Share content-addressed source recordings; only transforms are local.
        import shutil
        if str(kwargs.get('engine')).lower() == 'capcut':
            from ..tts.capcut import _capcut_cached_clips, _capcut_content_key, _capcut_rate
            opts = kwargs.get('capcut_options') or {}
            rate = str(opts.get('rate') or _capcut_rate(kwargs.get('base_rate','+0%')))
            token_key = _capcut_content_key(unit['text'],kwargs['narrator']['voice'],rate,
                int(opts.get('speed',round(float(rate)*10))),opts.get('kuwacom_api_url') or opts.get('api_url'),opts.get('device_json'))
            raw = _capcut_cached_clips(str(clips_dir)).get(token_key)
            if raw:
                raw = Path(raw)
                dest = work/raw.name
                if not dest.exists():
                    shutil.copy2(raw,dest)
        segment = Segment(unit['index'],0.,120.,unit['text'])
        options = dict(kwargs,total_duration=120.,max_speed=1.,semantic_cfg=None,
            max_overhang=0.,min_gap=0.,sync_offset_seconds=0.,fit_full_text=True,
            natural_pacing=False,trim_overflow=False,concurrency=1,fail_report_path=None,
            measurement_only=True)
        # This private 120s probe measures an unaccelerated natural recording.
        # It is not a film pacing round and must not inherit the immutable run
        # planner, which would turn its deliberate 1.0x probe into a cap override.
        options.pop('pacing_config', None)
        natural_clips,_,_ = build_voice_track([segment],str(work),**options)
        for raw in work.glob('capcut_*.mp3'):
            dest = Path(clips_dir)/raw.name
            if not dest.exists():
                shutil.copy2(raw,dest)
        if pacing_config is None:
            return segment.voice_duration
        from pacing.config import PacingConfig
        from ..tts.timeline import probe_tempo_clip
        from ..utils import ffprobe_duration
        cfg = PacingConfig.from_mapping(pacing_config)
        if len(natural_clips) != 1 or not natural_clips[0]:
            raise ValueError('Phép đo TTS phải trả đúng một clip tự nhiên hoàn chỉnh.')
        raw_path = str(natural_clips[0])
        natural_s = ffprobe_duration(raw_path)
        tempos,errors = {},{}
        for factor in sorted({cfg.speed_target,cfg.speed_cap,cfg.speed_soft_max,float(speed_target or cfg.speed_cap)}):
            try:
                _,actual = probe_tempo_clip(raw_path,factor,str(work),
                    raw_duration=natural_s,cut_tolerance=cfg.cut_tolerance)
                tempos[factor] = actual
            except InterruptedError:
                raise
            except Exception as exc:
                tempos[factor] = None
                errors[factor] = str(exc)
        return dict(natural_s=natural_s,tempo_durations=tempos,tempo_errors=errors)
    approved_joins = set()
    join_checks = []
    strict_join = _strict_sentence_joiner(cues,pacing_config) if pacing_config is not None else None
    def can_join(left,right):
        if strict_join is not None:
            return strict_join(left,right)
        a,b = by_id[left['cue_ids'][-1]],by_id[right['cue_ids'][0]]
        from ..tts.pacing import packed_source_tail
        packed = packed_source_tail(a,b,kwargs.get('pacing_config') or tr.get('pacing_config'))
        if b.hard_boundary or (b.start-a.end > 1.4 and not packed) or b.start < a.start or right['end']-left['start'] > 12.:
            return False
        if any(getattr(a,k) is not None and getattr(b,k) is not None and getattr(a,k)!=getattr(b,k)
               for k in ('speaker','scene','chapter')):
            return False
        # Known identical speaker, or explicit sentence/source continuation.
        same_speaker = a.speaker is not None and a.speaker == b.speaker
        same_owner = a.semantic_group is not None and a.semantic_group == b.semantic_group
        from ..vi_reflow import ends_strong
        continuation = bool(a.source_text) and not ends_strong(a.source_text)
        from ..vi_clauses import _source_speech_tail, _tiny_speech_tail
        return same_speaker or same_owner or continuation or packed or _source_speech_tail(a,b) or _tiny_speech_tail(a.text,a,b) or (a.index,b.index) in approved_joins
    def prepare_joins(current,pending):
        if strict_join is not None:
            # Context/speaker answers cannot change immutable sentence owners.
            # Every strict join already has positive source-fragment evidence.
            return can_join
        # Complete adjacent sentences need independent evidence of speaker and
        # context; voice equality alone does not establish either.
        candidates = []
        positions = sorted({j for i in pending for j in range(max(0,i-1),min(len(current)-1,i+3))})
        for i in positions:
            left,right = current[i:i+2]
            a,b = by_id[left['cue_ids'][-1]],by_id[right['cue_ids'][0]]
            if can_join(left,right) or b.hard_boundary or b.start-a.end > 1.4 or right['end']-left['start']>12.:
                continue
            if any(getattr(a,k) is not None and getattr(b,k) is not None and getattr(a,k)!=getattr(b,k) for k in ('speaker','scene','chapter')):
                continue
            candidates.append(dict(id=a.index,right_id=b.index,left_src=left['source_text'],right_src=right['source_text'],
                left_vi=left['text'],right_vi=right['text'],gap_sec=b.start-a.end,
                context_before=current[i-1]['source_text'] if i else '',
                context_after=current[i+2]['source_text'] if i+2<len(current) else ''))
        for lo in range(0,len(candidates),35):
            batch=candidates[lo:lo+35]
            try:
                answer=read_json(ask('Xác định hai cụm thoại kề có CÙNG NGƯỜI NÓI và CÙNG NGỮ CẢNH không. '
                    'Chỉ cho gộp khi lời sau tiếp tục lời người trước, ví dụ giải thích sau lời phủ định hoặc cùng một bài nói. '
                    'Câu hỏi rồi câu trả lời của người khác, lời gọi rồi lời đáp, người kể rồi nhân vật: không gộp. '
                    'Không dùng việc TTS cùng giọng làm bằng chứng. Nếu không chắc uncertain=true. '
                    'Trả JSON {"joins":[{"id":1,"right_id":2,"same_speaker":true,"same_context":true,"uncertain":false,"reason":"..."}]}.\n'
                    +json.dumps(batch,ensure_ascii=False)))
                join_checks.extend(answer.get('joins',[]))
                allowed={(r['id'],r['right_id']) for r in answer.get('joins',[]) if isinstance(r,dict)
                    and r.get('same_speaker') is True and r.get('same_context') is True and r.get('uncertain') is False}
                approved_joins.update(allowed.intersection((r['id'],r['right_id']) for r in batch))
                if log: log(f'Kiểm tra ngữ cảnh gộp theo lô: {len(allowed)} / {len(batch)} cặp cùng người nói.','info')
            except InterruptedError:
                raise
            except Exception as exc:
                if log: log(f'Chưa xác nhận được ngữ cảnh gộp: {exc}','warn')
        return can_join
    def checkpoint(current,counts,history):
        overrides = []
        for u in current:
            source = [by_id[i] for i in u['cue_ids']]
            if (u.get('rewritten') or u.get('merged') or u.get('gap_rescued') or unit_gap(u,kwargs.get('min_gap',.08)) < kwargs.get('min_gap',.08) or tuple(u['cue_ids']) not in base_groups
                    or u['text'] != ' '.join(s.text.strip() for s in source)):
                overrides.append(dict(cue_ids=u['cue_ids'],fingerprint=cue_fingerprint(source),
                                      fingerprint_version=2,
                                      text_vi=u['text'],natural_s=u['natural_s'],gap_after=unit_gap(u,kwargs.get('min_gap',.08))))
        if commit:
            commit(overrides)
        atomic_json(audit_path,dict(status='running',rescued=counts,history=history))
    result = rescue_overflows(units,ask,measure,syl_per_sec=tr['tts_voice_profile']['syl_per_sec'],
        speed_cap=kwargs['max_speed'],overhang=kwargs.get('max_overhang',.75),gap=kwargs.get('min_gap',.08),
        rounds=4,pacing_config=kwargs.get('pacing_config') or tr.get('pacing_config'),speed_target=speed_target,
        round_state=round_state,eligible_ids=eligible_ids,
        total=kwargs['total_duration'],glossary=glossary,can_join=can_join,prepare_joins=prepare_joins,checkpoint=checkpoint,log=log)
    checkpoint(result['units'],result['rescued'],result['history'])
    # Audio paths and immutable source information aid external verification.
    result['status'] = 'complete' if not result['remaining'] else 'needs_review'
    result['join_context_checks'] = join_checks
    atomic_json(audit_path,result)
    return result


def build_with_batch_rescue(rows, segments, clips_dir, kwargs, tr, cache_path, audit_path, options, *, commit, log,
                            _round_state=None):
    from ..tts.timeline import build_voice_track, NaturalPacingRequired
    from ..translate.semantic import atomic_json
    from ..tts.pacing import syllables
    cfg = dict(kwargs.get('semantic_cfg') or {}, measured_tts_budget=True,
               tts_pacing_overrides=options.get('tts_pacing_overrides', []))
    kwargs = dict(kwargs,semantic_cfg=cfg)
    def save(overrides):
        options['tts_pacing_overrides'] = overrides
        cfg['tts_pacing_overrides'] = overrides
        commit()
    result = None
    pacing_config = kwargs.get('pacing_config') or tr.get('pacing_config')
    if pacing_config is not None:
        from pacing.config import PacingConfig
        pacing_config = PacingConfig.from_mapping(pacing_config)
    max_rounds = pacing_config.max_rounds if pacing_config is not None else 4
    if _round_state is None:
        _round_state = dict(max_rounds=max_rounds,used_rounds=0)
    def remember_overflows(report):
        import hashlib
        path=Path(audit_path).parent/'ever_overflowed.json'
        signature=hashlib.sha256(json.dumps([[r.get('start'),r.get('end'),r.get('src')] for r in rows],
            ensure_ascii=False).encode()).hexdigest()
        histories = []
        # A previous run on a different source timeline (re-recognised or
        # re-timed cues) cannot contribute evidence. Keep it beside the
        # output for review instead of aborting the user's new run.
        if path.is_file():
            try:
                previous = json.loads(path.read_text(encoding='utf-8-sig'))
            except ValueError:
                previous = None
            if (isinstance(previous, dict) and 'source_cues_signature' in previous
                    and previous['source_cues_signature'] != signature):
                stale = path.with_name('ever_overflowed.stale.json')
                atomic_json(stale, dict(previous, superseded_by=signature,
                    current_rows=[[r.get('start'), r.get('end'), r.get('src')] for r in rows]))
                path.unlink()
                if log:
                    log('Lịch sử tràn nhịp của lần chạy trước thuộc mốc phụ đề khác; '
                        'đã lưu sang ever_overflowed.stale.json và bắt đầu lịch sử mới.', 'warn')
        # Initial recovery evidence must participate even when a signed current
        # history already exists or the first build has no new overflow.
        initial=Path(audit_path).parent/'initial_measured_overflow.json'
        for history_path in (initial,path):
            if history_path.is_file():
                histories.append((history_path.name,json.loads(history_path.read_text(encoding='utf-8-sig'))))
        histories.append(('current measured report',report))
        atomic_json(path,_merge_overflow_history(rows,signature,histories))
    remember_overflows(dict(clips=[],count=0))
    failed_inputs = set()
    muted_fallback = None
    # The initial recording is evidence, not a consumed rewrite round. The
    # shared runtime state caps all repair/optimization requests at max_rounds.
    for build_round in range(max_rounds + 1):
        build_identity = json.dumps(cfg.get('tts_pacing_overrides',[]),sort_keys=True,ensure_ascii=False)
        try:
            output = build_voice_track(segments,clips_dir,**kwargs)
            if result is None:
                result = dict(version=1,status='complete',speed_limit=kwargs['max_speed'],overflow_before=0,
                    overflow_after=0,rescued=dict(a=0,b=0,c=0,d=0,e=0),remaining=[],history=[])
            else:
                # The rebuilt full timeline is authoritative: a phrase still
                # over the normal cap can fit through the configured soft cap.
                result.update(status='complete',overflow_after=0,remaining=[])
                result['rescued']['e'] = 0
            break
        except NaturalPacingRequired as exc:
            remember_overflows(exc.report)
            if 'units' not in exc.report or exc.report.get('phase') == 'transform':
                raise
            stopped = ('rewrite_budget_exhausted' if _round_state['used_rounds'] >= max_rounds
                       else 'unchanged_failed_timeline' if build_identity in failed_inputs
                       else 'build_limit_reached' if build_round == max_rounds else None)
            if stopped is not None and muted_fallback is None:
                # Last resort for a handful of impossible phrases (e.g. a 0.1 s
                # cue): keep the subtitle, skip only that voice clip, finish the
                # video and report the lines for manual review instead of
                # failing a whole film on one line.
                unit_count = len(exc.report.get('units') or rows)
                limit = max(1, math.ceil(0.01 * unit_count))
                muted_fallback = []
                pending = exc
                from ..tts.pacing import cue_fingerprint
                by_index = {seg.index: seg for seg in segments}
                for _attempt in range(3):
                    clips = list(pending.report.get('clips') or [])
                    if (unit_count < 10 or not clips or pending.report.get('phase') == 'transform'
                            or len(muted_fallback) + len(clips) > limit):
                        break
                    for clip in clips:
                        ids = [i for i in clip.get('cue_ids') or [clip.get('index')] if i in by_index]
                        if ids:
                            muted_fallback.append(dict(cue_ids=ids, fingerprint=cue_fingerprint(
                                [by_index[i] for i in ids]), fingerprint_version=2, text_vi='…',
                                natural_s=0.0, muted_fallback=True,
                                original_text=' '.join(by_index[i].text for i in ids)))
                    muted_ids = {i for m in muted_fallback for i in m['cue_ids']}
                    kept = [o for o in cfg.get('tts_pacing_overrides', [])
                            if not muted_ids.intersection(o.get('cue_ids', []))]
                    save(kept + [m for m in muted_fallback if m not in kept])
                    try:
                        output = build_voice_track(segments, clips_dir, **kwargs)
                    except NaturalPacingRequired as again:
                        remember_overflows(again.report)
                        pending = again
                        continue
                    report_path = Path(audit_path).with_name('cau_bo_giong_can_sua.txt')
                    report_path.write_text('\n'.join(
                        f"Cue {m['cue_ids']}: {m['original_text']}" for m in muted_fallback) + '\n',
                        encoding='utf-8')
                    if log:
                        log(f'{len(muted_fallback)} câu quá ngắn không thể đọc kịp: giữ phụ đề, bỏ giọng riêng '
                            f'câu đó để xuất tiếp video. Danh sách cần sửa tay: {report_path}', 'warn')
                    if result is None:
                        result = dict(version=1, speed_limit=kwargs['max_speed'],
                                      overflow_before=exc.report['count'],
                                      rescued=dict(a=0, b=0, c=0, d=0, e=0), history=[])
                    result.update(status='complete', overflow_after=0, remaining=[],
                                  muted_fallback=[dict(cue_ids=m['cue_ids'], text=m['original_text'])
                                                  for m in muted_fallback])
                    break
                else:
                    pending = None
                if result is not None and result.get('muted_fallback'):
                    break
                if muted_fallback:
                    # Could not finish even after muting: restore the user's overrides.
                    muted_ids = {id(m) for m in muted_fallback}
                    save([o for o in cfg.get('tts_pacing_overrides', []) if id(o) not in muted_ids])
            if stopped is not None:
                if result is None:
                    result = dict(version=1,speed_limit=kwargs['max_speed'],overflow_before=exc.report['count'],
                                  rescued=dict(a=0,b=0,c=0,d=0,e=0),history=[],units=exc.report['units'])
                result.update(status='needs_review',overflow_after=exc.report['count'],remaining=exc.report['clips'],
                              units=exc.report['units'])
                result['rescued']['e']=exc.report['count']
                result.update(rewrite_rounds_used=_round_state['used_rounds'],max_rounds=max_rounds,
                              stop_reason=stopped,timeline_builds=build_round+1)
                atomic_json(audit_path,result)
                reason_vi = {'rewrite_budget_exhausted': 'đã hết số vòng rút gọn lời',
                             'unchanged_failed_timeline': 'rút gọn thêm không thay đổi được câu nào',
                             'build_limit_reached': 'đã dựng lại đủ số lần cho phép'}.get(stopped, stopped)
                log(f'Còn {exc.report["count"]} câu đọc không kịp khung hình ({reason_vi}; '
                    f'{_round_state["used_rounds"]}/{max_rounds} vòng). Mở file tts_overflow.json hoặc tab Duyệt '
                    'để sửa ngắn các câu đó rồi bấm chạy lại — phần đã làm được giữ nguyên.','warn')
                raise
            failed_inputs.add(build_identity)
            log(f'Bắt đầu cứu theo lô: {exc.report["count"]} cụm còn tràn ở trần {kwargs["max_speed"]:.2f}x.','info')
            repaired = repair_batch_voice_track(rows,exc.report,clips_dir,kwargs,tr,cache_path,audit_path,
                commit=save,log=log,round_state=_round_state)
            repaired['overflow_before'] = exc.report['count']
            if result is None:
                result = repaired
            else:
                result['overflow_after']=repaired['overflow_after']
                result['remaining']=repaired['remaining']
                result['units']=repaired['units']
                result['history'].extend(repaired['history'])
                for step in ('c','d'):
                    result['rescued'][step]+=repaired['rescued'][step]
                result['rescued']['e']=repaired['rescued']['e']
            if result['overflow_after'] and pacing_config is None:
                atomic_json(audit_path,result)
                raise NaturalPacingRequired(f'Còn {result["overflow_after"]} cụm cần duyệt tay; chưa ghép audio vượt khung.',result)
    manifest_path = Path(str(kwargs['fail_report_path']).replace('.tts_loi.txt','.tts_placements.json'))
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    result['placements_path'] = str(manifest_path)
    result['max_speed_used'] = max((u['speed'] for u in manifest['units']),default=1.)
    result['measured_reading_sec'] = sum(u['duration'] for u in manifest['units'])
    result['budget_sec'] = sum(u['budget_sec'] for u in manifest['units'])
    result['estimated_syllable_sec'] = sum(syllables(u['text'])/tr['tts_voice_profile']['syl_per_sec']/kwargs['max_speed'] for u in manifest['units'])
    result['voice_profile'] = tr['tts_voice_profile']
    result['rewrite_rounds_used'] = _round_state['used_rounds']
    result['max_rounds'] = max_rounds
    from ..tts.pacing import percentile
    speeds=[u['speed'] for u in manifest['units']]
    result['speed_mean']=sum(speeds)/max(1,len(speeds))
    result['speed_p95']=percentile(speeds,.95)
    speed_target = pacing_config.speed_target if pacing_config is not None else 1.15
    natural_fraction = pacing_config.natural_speed_fraction if pacing_config is not None else .90
    result['fraction_at_or_below_target']=sum(s<=speed_target+1e-9 for s in speeds)/max(1,len(speeds))
    require_distribution = pacing_config.require_natural_speed_distribution if pacing_config is not None else True
    if result['fraction_at_or_below_target']<natural_fraction and not require_distribution:
        result['natural_speed_distribution_warning'] = True
        log(f'Nhịp đọc: {result["fraction_at_or_below_target"]:.1%} cụm ≤{speed_target:.2f}x; '
            'giữ đầy đủ lời và timeline đã đo đạt, không rút gọn chỉ để đạt tỷ lệ tốc độ mục tiêu.', 'info')
    if result['fraction_at_or_below_target']<natural_fraction and require_distribution:
        if not tr.get('tts_natural_optimized') and _round_state['used_rounds'] < max_rounds:
            # Optimize only fast phrases, then fit all audio again at the hard
            # cap. Residual 1.15x failures are naturalness candidates, not
            # permission to exceed the actual 1.25x synchronization ceiling.
            optimization_units=[dict(index=u['index'],cue_ids=u['cue_ids'],
                start=u['source_start'],end=u['source_end'],text=u['text'],
                natural_s=u['natural_s'],gap_after=u.get('gap_after',.08)) for u in manifest['units']]
            optimization=repair_batch_voice_track(rows,dict(phase='planning',units=optimization_units,clips=[]),
                clips_dir,kwargs,tr,cache_path,audit_path,commit=save,log=log,speed_target=speed_target,
                round_state=_round_state)
            output=build_with_batch_rescue(rows,segments,clips_dir,kwargs,dict(tr,tts_natural_optimized=True),
                cache_path,audit_path,options,commit=commit,log=log,_round_state=_round_state)
            final=json.loads(Path(audit_path).read_text(encoding='utf-8'))
            final['prior_overflow_rescue'] = dict(overflow_before=result['overflow_before'],
                overflow_after=result['overflow_after'],rescued=result['rescued'],history=result['history'])
            final['overflow_before'] = max(final.get('overflow_before',0),result['overflow_before'])
            final['history'] = result['history'] + optimization['history'] + final.get('history',[])
            for step in ('c','d'):
                final['rescued'][step] += result['rescued'][step] + optimization['rescued'][step]
            final['natural_speed_optimization']=dict(target=speed_target,before_fraction=result['fraction_at_or_below_target'],
                after_fraction=final['fraction_at_or_below_target'],history=optimization['history'],
                unresolved_at_target=optimization['remaining'])
            atomic_json(audit_path,final)
            return output
        result.update(status='needs_review',natural_speed_distribution_failed=True)
        atomic_json(audit_path,result)
        raise NaturalPacingRequired(f'Chưa đạt {natural_fraction:.0%} cụm không vượt {speed_target:.2f}x; '
                                   'cần rút gọn thêm các cụm nhanh.',result)
    if result['overflow_before'] == 0:
        for u in manifest['units']:
            base = max(0.,u['source_end']-u['source_start'])
            if u['natural_s'] > base+.003:
                result['rescued']['a' if u['natural_s']/kwargs['max_speed'] <= base+.003 else 'b'] += 1
    atomic_json(audit_path,result)
    log(f'Ước tính nhịp đọc theo giọng đo: {result["estimated_syllable_sec"]/60:.1f} phút / quỹ {result["budget_sec"]/60:.1f} phút; '
        f'audio thực {result["measured_reading_sec"]/60:.1f} phút. Còn {result["overflow_after"]} cụm tràn.','ok')
    return output
