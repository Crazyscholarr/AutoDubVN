#!/usr/bin/env python3
"""AutoDubVN - Tự động lồng tiếng Việt cho video.

Chạy:  python main.py            (sẽ hỏi đường dẫn video)
   hoặc python main.py "E:\\Video\\phim.mp4"

Quy trình: tách audio -> nhận phụ đề (ASR) -> (tùy chọn tách nhân vật) ->
dịch sang tiếng Việt -> tổng hợp giọng + chống đè thoại -> ghép & render.
"""
from __future__ import annotations
from autodub.vi_export import save_vi_srt_file, load_vi_srt_file
from autodub.vi_clauses import display_clauses
from autodub.semantic import restore_metadata

import os
import json
import shutil
import sys
import time

# Cho phép chạy trực tiếp không cần cài như package
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from autodub import (srt_utils, asr, translate, tts, video, diarize, downloader,
                     overlays, speechmap)
from autodub.utils import (log, require, ffprobe_duration, has_nvenc,
                           ffprobe_has_stream, ffprobe_is_blank_video,
                           ffprobe_video_size, start_process_log, C,
                           ffmpeg_dir_to_path)
from autodub.media_clock import (apply_picture_clock, probe_media_clocks,
                                 sidecar_path)


def load_config(path: str) -> dict:
    try:
        import yaml
    except ModuleNotFoundError:
        print("[x] Thiếu thư viện. Kích hoạt venv rồi cài gói nhẹ:\n"
              "    venv\\Scripts\\activate\n"
              "    python -m pip install pyyaml edge-tts yt-dlp playwright\n"
              "  (ASR cài thêm: python -m pip install \"funasr!=1.3.9\" modelscope "
              "faster-whisper)")
        raise SystemExit(1)
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
            
        # Đọc file .env đơn giản (không thêm thư viện)
        env_path = os.path.join(os.path.dirname(path), ".env")
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as ef:
                for line in ef:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        os.environ[k.strip()] = v.strip().strip("'\"")
        
        # Hỗ trợ đọc API key từ biến môi trường nếu trong YAML rỗng
        if "translation" in cfg:
            tr = cfg["translation"]
            if not tr.get("gemini_api_key"):
                tr["gemini_api_key"] = os.environ.get("GEMINI_API_KEY", "")
            if not tr.get("intern_api_key"):
                tr["intern_api_key"] = os.environ.get("INTERN_API_KEY", "")
            if not tr.get("tokenrouter_api_key"):
                tr["tokenrouter_api_key"] = os.environ.get("TOKENROUTER_API_KEY", "")
            if not tr.get("tokenrouter_gemini_api_key"):
                tr["tokenrouter_gemini_api_key"] = os.environ.get("TOKENROUTER_GEMINI_API_KEY", "")
            if not tr.get("inferx_api_key"):
                tr["inferx_api_key"] = os.environ.get("INFERX_API_KEY", "")
            if not tr.get("nvidia_api_key"):
                tr["nvidia_api_key"] = os.environ.get("NVIDIA_API_KEY", "")
                
        return cfg
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" (dòng {mark.line + 1})" if mark else ""
        print(f"\n[x] config.yaml bị lỗi cú pháp{where}: {getattr(e, 'problem', e)}\n")
        print("  Nguyên nhân hay gặp nhất: đường dẫn Windows đặt trong NHÁY KÉP.")
        print("  Trong YAML, dấu \\ trong nháy kép là ký tự thoát nên đường dẫn bị vỡ.\n")
        print("  SAI :  ffmpeg_dir: \"D:\\ffmpeg\\bin\"")
        print("  ĐÚNG:  ffmpeg_dir: 'D:\\ffmpeg\\bin'      <- nháy ĐƠN")
        print("  hoặc:  ffmpeg_dir: \"D:\\\\ffmpeg\\\\bin\"   <- nháy kép thì phải gấp đôi \\\n")
        raise SystemExit(1)


def ask_video_path() -> str:
    print(f"\n{C.B}==> Nhập đường dẫn video HOẶC link (Bilibili/YouTube/Douyin...){C.E}")
    print(f"{C.DIM}   (kéo-thả file vào cửa sổ, hoặc dán link https://...){C.E}")
    raw = input("   Video/Link: ").strip().strip('"').strip("'")
    return raw


def _resolve_cli_pacing_config(cfg):
    """Check application speed settings before download, clocks or recognition."""
    tr, tc = cfg.get('translation', {}), cfg.get('tts', {})
    if not tr.get('measured_tts_budget', tc.get('measured_tts_budget', False)):
        return None, []
    from pacing.config import PacingConfig
    adaptations = []
    config = PacingConfig.from_runtime(cfg, adaptations=adaptations)
    return config, adaptations


def _prepare_cli_pacing(cfg, segments, clips_dir, duration, out_dir):
    """Measure the selected voice and freeze its policy before translation."""
    tr, tc = cfg['translation'], cfg['tts']
    config, adaptations = _resolve_cli_pacing_config(cfg)
    if config is None:
        return None
    from autodub.tts.pacing import measured_profile, translation_budgets
    from autodub.translate.semantic import atomic_json
    if adaptations:
        log('PACING LEGACY CONFIG ADAPTATION ' + json.dumps(
            adaptations, sort_keys=True, ensure_ascii=False), 'info')
    for segment in segments:
        if not segment.source_text:
            segment.source_text = segment.text
    engine = str(tc.get('engine') or 'edge').lower()
    voice = (tc.get('vieneu_voice') if engine == 'vieneu' else
             tc.get('capcut_voice') if engine == 'capcut' else tc.get('narrator_voice'))
    voice = voice or 'vi-VN-NamMinhNeural'
    profile = measured_profile(segments, clips_dir, engine=engine, voice=voice,
        base_rate=tc.get('base_rate', '+0%'), pitch=tc.get('narrator_pitch', '+0Hz'),
        capcut_options=tc.get('capcut_options'), cfg=tr,
        recalibrate=bool(tr.get('tts_recalibrate', tc.get('tts_recalibrate', False))))
    config = config.with_calibration(profile)
    serialized = config.to_dict()
    cfg['pacing_config'] = serialized
    tr['pacing_config'] = serialized
    budgets = translation_budgets(segments, profile, config.speed_cap, cfg=tr,
        overhang=config.max_borrow, gap=config.min_gap_guard, total=duration,
        speed_target=config.speed_target)
    tr.update(tts_voice_profile=profile, tts_cue_budgets=budgets, measured_tts_budget=True)
    atomic_json(os.path.join(out_dir, 'budget_plan.json'), dict(
        config=serialized, config_fingerprint=config.fingerprint(), profile=profile,
        speed_limit=config.speed_cap, speed_target=config.speed_target, cues=budgets))
    log('PACING CONFIG '+json.dumps(serialized, sort_keys=True, ensure_ascii=False), 'info')
    log(f'Ngân sách trước dịch: {profile["samples"]} clip thật; '
        f'{profile["syl_per_sec_p50"]:.3f} âm tiết/s; trần {config.speed_cap:.2f}x.', 'info')
    return config


def _cli_pacing_rows(segments):
    """Keep all source text, clocks and ownership at the application boundary."""
    return [dict(index=s.index, start=s.start, end=s.end, src=s.source_text, vi=s.text,
                 speaker=s.speaker, semantic_group=s.semantic_group,
                 hard_boundary=s.hard_boundary, scene=s.scene, chapter=s.chapter,
                 allowed_source_names=list(s.allowed_source_names or ())) for s in segments]


def _cli_measured_tts_kwargs(kwargs, config):
    """Use the same frozen limits without imposing them on legacy TTS runs."""
    from autodub.tts.pacing_adapter import measured_tts_kwargs
    return measured_tts_kwargs(kwargs, config)


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    cfg = load_config(os.path.join(here, "config.yaml"))
    _, pacing_adaptations = _resolve_cli_pacing_config(cfg)
    if pacing_adaptations:
        log('PACING LEGACY CONFIG ADAPTATION ' + json.dumps(
            pacing_adaptations, sort_keys=True, ensure_ascii=False), 'info')

    # Ưu tiên ffmpeg do người dùng chỉ định (bản static) để né lỗi DLL/WDAC.
    fdir = (cfg.get("ffmpeg_dir") or "").strip()
    if fdir:
        ffmpeg_dir_to_path(fdir)

    require("ffmpeg", "Tải bản STATIC (ffmpeg-release-essentials.zip) ở https://www.gyan.dev/ffmpeg/builds/ rồi điền ffmpeg_dir trong config.yaml.")
    require("ffprobe", "ffprobe đi kèm ffmpeg (cùng thư mục bin).")

    # 1) Đường dẫn video HOẶC link
    video_path = sys.argv[1] if len(sys.argv) > 1 else ask_video_path()

    if downloader.is_url(video_path):
        video_path = downloader.extract_url(video_path)
        dl = cfg.get("download", {})
        video_path = downloader.download_video(
            video_path, os.path.join(here, "downloads"),
            quality=dl.get("quality", "best"),
            cookies_from_browser=dl.get("cookies_from_browser"),
            cookies_file=dl.get("cookies_file"),
            concurrent_fragments=dl.get("concurrent_fragments", 8),
            external_downloader=dl.get("external_downloader", "auto"),
            proxy=dl.get("proxy"),
        )

    if not video_path or not os.path.isfile(video_path):
        log(f"Không tìm thấy file: {video_path!r}", "err")
        return 1

    stem = os.path.splitext(os.path.basename(video_path))[0]
    out_dir = os.path.join(here, cfg["output"]["dir"], stem)
    tmp_dir = os.path.join(out_dir, "_tmp")
    clips_dir = os.path.join(tmp_dir, "clips")
    os.makedirs(out_dir, exist_ok=True)
    try:
        os.mkdir(tmp_dir)
        owns_tmp_dir = True
    except FileExistsError:
        owns_tmp_dir = False
    os.makedirs(clips_dir, exist_ok=True)
    from autodub.asr.nonspeech import bind_source
    review_context = bind_source(tmp_dir, video_path)

    try:
        # Ghi lại TOÀN BỘ nhật ký lần chạy này ra file để xem lại / gửi khi có lỗi.
        log_path = os.path.join(out_dir, f"{stem}.quy_trinh.log")
        if start_process_log(log_path):
            log(f"Nhật ký phiên chạy được lưu vào: {log_path}", "info")

        src_srt = os.path.join(out_dir, f"{stem}.src.srt")
        asr_srt = os.path.join(out_dir, f"{stem}.asr.srt")
        vi_srt = os.path.join(out_dir, f"{stem}.vi.srt")
        dub_wav = os.path.join(tmp_dir, "dub.wav")
        audio_wav = os.path.join(tmp_dir, "audio16k.wav")
        suffix = cfg["output"].get("suffix", ".vietsub_dub")
        suffix = ".vietsub_dub" if suffix is None else str(suffix)
        final_out = os.path.join(out_dir, f"{stem}{suffix}.mp4")

        t0 = time.time()
        clocks = probe_media_clocks(video_path)
        duration = float(clocks.get("picture_duration") or 0.0) or ffprobe_duration(video_path)
        if duration <= 0:
            log(f"Không đọc được thời lượng video (file hỏng?): {video_path}", "err")
            log("Nếu tiếp tục, mọi mốc thời gian sẽ bị kẹp về 0 và cả track thoại "
                "chồng lên nhau - nên dừng ngay tại đây.", "err")
            return 1
        scale = float(clocks.get("time_scale") or 1.0)
        log(f"Video: {stem}  |  dài {duration/60:.1f} phút  |  NVENC: {'CÓ' if has_nvenc() else 'KHÔNG'}", "info")
        if abs(scale - 1.0) >= 0.00005:
            log(f"Đồng hồ hình {duration:.3f}s / tiếng "
                f"{float(clocks.get('audio_ref') or 0):.3f}s — tỉ lệ {scale:.6f}. "
                "Thoại sẽ được kéo theo PTS hình xuyên suốt (lệch sau 1 phút là lệch tốc độ, "
                "không phải từng câu).", "warn" if abs(scale - 1) * duration >= 0.4 else "info")
        if duration >= 2 * 3600:
            log("Video dài: nếu bật ghi cứng phụ đề/làm mờ/xoá logo thì phải mã hoá "
                "lại toàn bộ hình nên sẽ lâu. Nhanh nhất cho phim nhiều giờ là tắt "
                "hardsub/blur/delogo và xuất SRT rời; khi chỉ thay audio, backend "
                "MP4Box sẽ copy video thay vì render lại.", "info")

        # Kiểm tra sớm file có ĐỦ cả hình lẫn tiếng - tránh để ffmpeg crash khó hiểu
        # ở giữa chừng (hay gặp với video tải từ Bilibili bằng công cụ khác, chỉ lấy
        # được 1 trong 2 luồng do DASH tách riêng hình/tiếng).
        if not ffprobe_has_stream(video_path, "a"):
            log(f"File KHÔNG CÓ luồng tiếng (audio): {video_path}", "err")
            log("Thường do tải bằng công cụ khác chỉ lấy luồng hình (Bilibili tách "
                "riêng DASH hình/tiếng). Hãy tải lại file gốc đủ tiếng, hoặc dán "
                "thẳng link Bilibili vào chương trình để nó tự tải bằng yt-dlp "
                "(đã có sẵn kiểm tra đủ hình+tiếng).", "err")
            return 1
        if not ffprobe_has_stream(video_path, "v"):
            log(f"File KHÔNG CÓ luồng hình (video): {video_path}", "err")
            log("Hãy tải lại file gốc đủ hình, hoặc dán thẳng link Bilibili vào "
                "chương trình để nó tự tải bằng yt-dlp.", "err")
            return 1
        if ffprobe_is_blank_video(video_path):
            log(f"File CÓ luồng hình nhưng nội dung TOÀN MÀU ĐEN: {video_path}", "err")
            log("Thường do Bilibili trả 'hình giả' (placeholder đen) kèm tiếng thật "
                "khi độ phân giải yêu cầu bị khoá sau đăng nhập/VIP - dù luồng vẫn "
                "khai đúng kích thước nên không phát hiện được ở bước trên. Hãy dán "
                "thẳng link Bilibili + bật download.cookies_from_browser trong "
                "config.yaml (trình duyệt bạn đã đăng nhập Bilibili) rồi tải lại.", "err")
            return 1

        # 2) ASR -> phụ đề gốc
        a = cfg["asr"]
        asr.set_caption_options(a)
        keep_zh = srt_utils.keep_source_timing(cfg.get("translation") or {})
        from autodub.asr.common import source_reuse_path
        reuse_path = source_reuse_path(a, keep_zh, asr_srt, src_srt)
        if review_context.get('require_asr'):
            reuse_path = ''
        reused_src = bool(reuse_path)
        if reused_src:
            log(f"Dùng lại phụ đề gốc: {reuse_path}", "ok")
            # Restore the original speech map for review and later timing work.
            asr.ensure_speech_map(out_dir, stem, video_path=video_path)
            segments = srt_utils.load_srt_file(reuse_path)
            # Dùng lại file cũ thì không còn kết quả nhận diện ngôn ngữ của ASR ->
            # đoán từ chính nội dung, để bước sau biết là DỊCH hay SỬA LỖI.
            src_lang = (a.get("source_language")
                        or asr.guess_language(segments) or "auto")
            from autodub.asr.artifacts import reused_caption_source
            from autodub.asr.screen_pack import ensure_complete
            raw_segments, review = reused_caption_source(tmp_dir, segments)
            log(f"Giữ nguyên {len(segments)} dòng và mốc phụ đề đã nhận dạng; "
                "không chia lại phụ đề đã hoàn tất.", "ok")
            # File cũ có thể còn câu BỊA từ lần nhận diện trước - lọc luôn, nếu
            # không chúng sẽ được dịch rồi ĐỌC TO trong video lồng tiếng.
            if a.get("filter_hallucinations", True):
                segments, removed = asr.drop_hallucinations(segments)
                if removed:
                    log(f"Đã bỏ {len(removed)} dòng nghi là câu BỊA trong file cũ:", "warn")
                    for line in removed[:5]:
                        print(f"      - {line}")
                    if len(removed) > 5:
                        print(f"      ... và {len(removed) - 5} dòng nữa")
                    srt_utils.save_srt_file(src_srt, segments)
            # Bảng sửa lỗi nghe nhầm cũng áp cho file cũ - thêm luật mới vào
            # config.yaml rồi chạy lại là sửa được ngay, khỏi nhận diện lại.
            if a.get("corrections"):
                nfix = asr.apply_corrections(segments, a["corrections"])
                if nfix:
                    log(f"Đã sửa {nfix} dòng theo bảng asr.corrections.", "ok")
            ensure_complete(segments, raw_segments, tmp_dir, review=review)
            srt_utils.save_srt_file(src_srt, segments)
        else:
            log("Tách audio...", "step")
            audio_wav = video.ensure_audio(video_path, audio_wav,
                                           loudnorm=a.get("loudnorm", True),
                                           reuse_existing=not review_context.get('require_asr', False))
            log(f"Nhận diện phụ đề (backend={a['backend']})...", "step")
            segments, src_lang = asr.transcribe(
                audio_wav, backend=a["backend"], language=a.get("source_language"),
                model_size=a.get("model_size", "large-v3"), device=a["device"],
                compute_type=a["compute_type"], batch_size=a.get("batch_size", 16),
                beam_size=a.get("beam_size", 5),
                rescue_gaps=a.get("rescue_gaps", True),
                min_gap_seconds=a.get("min_gap_seconds", 25),
                max_rescue_rounds=a.get("max_rescue_rounds", 2),
                silence_db=a.get("silence_db", -45),
                audio_gap_rescue=a.get("audio_gap_rescue", True),
                speech_gap_seconds=a.get("speech_gap_seconds", 1.2),
                speech_silence_db=a.get("speech_silence_db", -42),
                speech_min_silence=a.get("speech_min_silence", 0.35),
                min_coverage=a.get("min_coverage", 0.35),
                fallback_backend=a.get("fallback_backend", "faster-whisper"),
                filter_hallucinations=a.get("filter_hallucinations", True),
                corrections=a.get("corrections"),
                vocab_hint=a.get("vocab_hint"),
                caption_style=a.get("caption_style"),
                screen_max_chars=a.get("screen_max_chars"),
                screen_min_chars=a.get("screen_min_chars"),
                screen_max_duration=a.get("screen_max_duration"),
                screen_hard_max_chars=a.get("screen_hard_max_chars"),
                screen_hard_max_duration=a.get("screen_hard_max_duration"),
                screen_gap=a.get("screen_gap"),
                funasr_merge_length_s=a.get("funasr_merge_length_s"),
                include_singing=a.get("include_singing", False),
                dialogue_model=a.get("dialogue_model", "qwen3"),
                dialogue_batch_size=a.get("dialogue_batch_size", 4),
                video_path=video_path,
                visual_verify=a.get("visual_verify", True),
            )
            # SRT lưu mốc theo mili-giây; giữ cùng độ chính xác trong bộ nhớ để lần
            # chạy tiếp (đọc lại SRT) có đúng chữ ký nguồn như lần chạy đầu.
            for seg in segments:
                seg.start = round(float(seg.start), 3)
                seg.end = round(float(seg.end), 3)
            srt_utils.save_srt_file(asr_srt, segments)
            srt_utils.save_srt_file(src_srt, segments)
            sm = speechmap.get_active()
            if sm is not None:
                sm.save(speechmap.default_path(out_dir, stem))
            log(f"Đã lưu phụ đề gốc: {src_srt}", "ok")
            print(f"\n{C.Y}  → Hãy MỞ FILE NÀY KIỂM TRA trước khi dịch:{C.E} {src_srt}\n")

        if not segments:
            log("Không có phụ đề nào được tạo. Dừng.", "err")
            return 1

        # 3) Tách nhân vật (tùy chọn)
        d = cfg.get("diarization", {})
        if d.get("enabled"):
            if not os.path.exists(audio_wav):
                audio_wav = video.ensure_audio(video_path, audio_wav)
            diarize.diarize(audio_wav, segments, d.get("hf_token", ""),
                            device=a["device"], num_speakers=d.get("num_speakers"))
        if str(cfg["tts"].get("voice_mode", "narrator")).lower() == "gender":
            # Nhiều giọng không cần model: bước TTS đo cao độ từng cụm trên audio gốc.
            if not os.path.exists(audio_wav):
                audio_wav = video.ensure_audio(video_path, audio_wav)
            from autodub.asr.gender import set_active_audio
            set_active_audio(audio_wav)

        # Tách giọng gốc giữ nhạc nền: chạy GPU song song với dịch + TTS (dùng mạng).
        bg_job = None
        vcfg = cfg.get("video", {})
        if vcfg.get("separate_vocals", True) and vcfg.get("keep_original_db", -24) is not None:
            try:
                import torch
                if torch.cuda.is_available() or vcfg.get("separate_vocals_cpu", False):
                    from autodub.audio_separation import BackgroundJob
                    bg_job = BackgroundJob(video_path, tmp_dir)
                    log("Đang tách giọng gốc để giữ nhạc nền (chạy song song).", "info")
            except Exception as exc:
                log(f"Bỏ qua tách nhạc nền: {str(exc)[:120]}", "warn")
        # 4) Dịch sang tiếng Việt
        tr = cfg["translation"]
        prep_source = (not srt_utils.keep_source_timing(tr)) and bool(
            tr.get("split_on_punctuation", True)
            or tr.get("merge_source_fragments", True))
        if srt_utils.keep_source_timing(tr):
            log("Giữ nhịp SRT Trung: 1 câu gốc = 1 câu Việt, cùng start/end.", "ok")
        if prep_source:
            before_prep = len(segments)
            segments = srt_utils.prepare_source_segments_for_translation(
                segments,
                split_on_punctuation=bool(tr.get("split_on_punctuation", True)),
                merge_fragments=bool(tr.get("merge_source_fragments", True)),
                max_chars=int(tr.get("source_merge_max_chars", 180) or 180),
                min_chars=int(tr.get("source_merge_min_chars", 24) or 24),
                max_gap=float(tr.get("source_merge_max_gap", 1.2) or 1.2),
                max_duration=float(tr.get("source_merge_max_duration", 18.0) or 18.0),
            )
            if len(segments) != before_prep:
                log(f"Đã chuẩn bị câu gốc để dịch theo ý nghĩa: "
                    f"{before_prep} -> {len(segments)} dòng.", "ok")
                srt_utils.save_srt_file(src_srt, segments)
        wav_for_clock = audio_wav if os.path.exists(audio_wav) else None
        clock = apply_picture_clock(
            segments,
            video_path=video_path,
            audio_wav=wav_for_clock,
            trust_wav=bool(wav_for_clock),
            sidecar=sidecar_path(out_dir, stem),
            speechmap_path=speechmap.default_path(out_dir, stem),
            reset=not reused_src,
        )
        if clock.get("applied"):
            for seg in segments:
                seg.start = round(float(seg.start), 3)
                seg.end = round(float(seg.end), 3)
            srt_utils.save_srt_file(asr_srt, segments)
            srt_utils.save_srt_file(src_srt, segments)
        pacing_config = _prepare_cli_pacing(cfg, segments, clips_dir, duration, out_dir)
        from autodub.translate.reuse import reuse_translated_cues
        reuse_vi = bool(tr.get("reuse_existing") and os.path.exists(vi_srt))
        reuse_vi_direct = False
        translate_dirty = None
        if reuse_vi:
            vi_probe = load_vi_srt_file(vi_srt)
            restore_metadata(vi_probe, os.path.join(out_dir, f"{stem}.dich_cache.json"))
            ok, dirty_idx, copied, repaired = reuse_translated_cues(segments, vi_probe)
            if ok:
                if repaired:
                    log(f"Da va {repaired} tu Trung con sot trong ban dich cu, khong dich lai ca phim.",
                        "ok")
                if len(vi_probe) != len(segments):
                    log(f"Khop ban dich cu theo dong ho: giu {copied}/{len(segments)} dong "
                        f"(file cu {len(vi_probe)} dong). Khong dich lai ca phim.", "ok")
                if dirty_idx:
                    sample = ", ".join(str(segments[i].index) for i in dirty_idx[:8])
                    more = "" if len(dirty_idx) <= 8 else f", ... +{len(dirty_idx) - 8}"
                    log(f"Ban dich cu con tieng Trung o dong {sample}{more} "
                        "-> chi dich lai cac dong do, khong dich lai ca phim.", "warn")
                    translate_dirty = [segments[i] for i in dirty_idx]
                save_vi_srt_file(vi_srt, segments, cfg=tr)
            elif vi_probe and len(vi_probe) > len(segments):
                log(f"Ban dich cu co {len(vi_probe)} dong, phu de goc co {len(segments)} dong. "
                    "Co ve day la ban da chia lai/polish tu lan truoc -> dung truc tiep.", "ok")
                doi = srt_utils.reanchor_translated_segments(vi_probe, segments)
                if doi:
                    log(f"Da neo lai moc thoi gian cho {doi} dong cua ban dich cu "
                        "theo ban do thoai.", "ok")
                segments = vi_probe
                reuse_vi_direct = True
            else:
                log(f"Ban dich cu co {len(vi_probe)} dong, phu de goc hien tai co "
                    f"{len(segments)} dong va dong ho khong khop -> bo qua file .vi.srt cu "
                    "va dich lai.", "warn")
                reuse_vi = False

        if reuse_vi and not translate_dirty:
            log(f"Dùng lại bản dịch: {vi_srt}", "ok")
            if not reuse_vi_direct:
                # Text already copied onto current source clocks.
                pass
            cps_cfg = float(tr.get("chars_per_sec", 0) or 0)
            if cps_cfg > 0 and segments:
                need = sum(len(s.text) for s in segments)
                have = sum(max(0.3, s.end - s.start) for s in segments) * cps_cfg
                if have > 0 and need > have * 1.25:
                    log(f"Bản dịch cũ dài gấp {need/have:.1f} lần mức đọc kịp -> "
                        "giọng sẽ TRỄ so với hình.", "warn")
                    log(f"  Muốn hết trễ: XOÁ file {os.path.basename(vi_srt)} rồi "
                        "chạy lại để dịch lại theo đúng thời lượng.", "warn")
        prefetcher = None
        if ((not reuse_vi) and not translate_dirty and pacing_config is not None
                and str(cfg['tts'].get('engine', '')).lower() == 'capcut'
                and cfg['tts'].get('prefetch_during_translation', True)):
            # Tầng B: CapCut tạo giọng cho cụm đã dịch xong trong lúc vẫn đang dịch phần còn lại.
            try:
                from autodub.tts.prefetch import TTSPrefetcher
                tcfg_p = cfg['tts']
                prefetcher = TTSPrefetcher(
                    segments, tr, os.path.join(out_dir, f"{stem}.dich_cache.json"), clips_dir,
                    base_rate=tcfg_p.get('base_rate', '+0%'), capcut_options=tcfg_p.get('capcut_options'),
                    narrator={'voice': tcfg_p.get('capcut_voice'), 'pitch': tcfg_p.get('narrator_pitch', '+0Hz')},
                    voice_mode=str(tcfg_p.get('voice_mode', 'narrator')),
                    concurrency=int(tcfg_p.get('prefetch_concurrency', 6))).start()
                log('Tạo giọng song song với bước dịch (cụm nào dịch xong là đọc luôn).', 'info')
            except Exception as exc:
                prefetcher = None
                log(f'Bỏ qua tạo giọng song song: {str(exc)[:120]}', 'warn')
        if (not reuse_vi) or translate_dirty:
            targets = translate_dirty if translate_dirty else segments
            if translate_dirty:
                log(f"Dịch {len(targets)} dòng lệch đồng hồ/còn tiếng Trung, "
                    "giữ các dòng Việt đã khớp.", "step")
            else:
                log("Dịch sang tiếng Việt (giữ ngữ điệu, nhất quán nhân vật)...", "step")
            # Cache theo lô: lỗi giữa chừng thì lần chạy sau dịch tiếp, không làm lại.
            tr_cache = os.path.join(out_dir, f"{stem}.dich_cache.json")
            partial_srt = os.path.join(out_dir, f"{stem}.vi.CHUA_XONG.srt")
            try:
                provider = str(tr.get("provider", "browser")).lower()
                name_hint = translate.build_name_hint(
                    tr.get("male_lead_name", ""),
                    tr.get("female_lead_name", ""))
                film_hint = translate.build_film_hint(stem)
                if provider == "browser":
                    translate.translate_via_browser(
                        targets, os.path.join(here, tr.get("browser_profile", "browser_profile")),
                        channel=tr.get("browser_channel", "msedge"),
                        chunk_size=tr.get("chunk_size", 25),
                        wait_reply=tr.get("wait_reply", 120),
                        reset_every=tr.get("reset_every", 10),
                        cache_path=tr_cache, source_lang=src_lang,
                        chars_per_sec=tr.get("chars_per_sec", 0.0),
                        name_hint=name_hint,
                        film_hint=film_hint,
                        shorten_long_lines_enabled=bool(
                            tr.get("shorten_long_lines", True)),
                        translation_cfg=tr)
                else:
                    api_key, model, api_base_url, api_timeout = \
                        translate.api_params_for_provider(tr, provider)
                    translate.translate_segments(
                        targets, api_key=api_key,
                        model=model,
                        provider=provider,
                        api_base_url=api_base_url,
                        api_timeout=api_timeout,
                        chunk_size=tr.get("chunk_size", 40),
                        cache_path=tr_cache,
                        chars_per_sec=tr.get("chars_per_sec", 0.0),
                        name_hint=name_hint,
                        film_hint=film_hint,
                        shorten_long_lines_enabled=bool(
                            tr.get("shorten_long_lines", True)),
                        translation_cfg=tr)
            except Exception as e:
                # KHÔNG ghi đè <stem>.vi.srt bằng bản dở dang: lần chạy sau
                # reuse_existing sẽ tưởng đã dịch xong rồi lồng tiếng luôn.
                if prefetcher is not None:
                    prefetcher.cancel()
                save_vi_srt_file(partial_srt, segments, cfg=tr)
                log(f"Dịch chưa xong. Phần đã dịch được lưu ở: {partial_srt}", "warn")
                log("CHẠY LẠI chương trình để dịch tiếp phần còn thiếu - các lô đã "
                    "xong được nhớ trong cache, không phải làm lại từ đầu.", "info")
                if isinstance(e, translate.TranslationIncomplete):
                    log(str(e), "err")
                    return 1
                raise
            save_vi_srt_file(vi_srt, segments, cfg=tr)
            log(f"Đã lưu bản dịch: {vi_srt}", "ok")
            if prefetcher is not None:
                prefetcher.finish(timeout=600)
                prefetcher = None
            for stale in (partial_srt,):
                if os.path.exists(stale):
                    try:
                        os.remove(stale)
                    except OSError:
                        pass

        # 5) Tổng hợp giọng + chống đè thoại
        tcfg = cfg["tts"]
        preserve_tts_text = pacing_config is not None or bool(tcfg.get("fit_full_text", False))
        if not preserve_tts_text and (not srt_utils.keep_source_timing(tr)) and tr.get("polish_subtitles", True):
            before_polish = len(segments)
            before_polish_state = [(s.start, s.end, s.text) for s in segments]
            segments = srt_utils.polish_translated_segments(
                segments,
                max_chars=int(tr.get("polish_max_chars", 125) or 125),
                min_chars=int(tr.get("polish_min_chars", 24) or 24),
                min_gap=float(tr.get("polish_min_gap", 0.04) or 0.04),
            )
            polish_changed = (
                len(segments) != before_polish
                or len(segments) != len(before_polish_state)
                or any((s.start, s.end, s.text) != before_polish_state[i]
                       for i, s in enumerate(segments))
            )
            if len(segments) != before_polish:
                log(f"Da chia lai sub Viet theo y cau: {before_polish} -> {len(segments)} dong.", "ok")
            elif polish_changed:
                log("Da don sach/chuan hoa lai text sub Viet.", "ok")
            if polish_changed:
                save_vi_srt_file(vi_srt, segments, cfg=tr)

        if not preserve_tts_text and tr.get("split_translated_on_punctuation", False):
            before_split = len(segments)
            segments = srt_utils.split_segments_on_punctuation(segments)
            if len(segments) != before_split:
                log(f"Da tach sub Viet theo dau cau: {before_split} -> {len(segments)} dong.", "ok")
                save_vi_srt_file(vi_srt, segments, cfg=tr)

        from autodub.vi_cues import finalize_spoken_vi_cues
        n_clean = 0 if preserve_tts_text else finalize_spoken_vi_cues(segments, tr)
        if n_clean:
            log(f"Đã làm sạch {n_clean} dòng SRT Việt lần cuối "
                "(đủ nhịp đọc, giữ mốc).", "ok")
            save_vi_srt_file(vi_srt, segments, cfg=tr)

        # Cảnh báo TRƯỚC khi tổng hợp giọng: nếu bản dịch dài hơn khung thời gian
        # thì mọi câu sẽ bị nén/cắt và thoại kết thúc sớm hơn hình. Biết trước ở đây
        # còn kịp sửa, thay vì render xong 30 phút mới phát hiện.
        tcfg = cfg["tts"]
        reading_cap = pacing_config.speed_cap if pacing_config is not None else (
            min(1.4, tcfg.get("max_speed", 1.4), tcfg.get("natural_max_speed", 1.4))
            if tcfg.get("natural_pacing", True) and not tcfg.get("fit_full_text", False)
            else min(1.4, tcfg.get("max_speed", 1.4)))
        translate.log_reading_pressure(segments, tr.get("chars_per_sec", 15.0) or 15.0,
            max_speed=reading_cap,
            natural_pacing=tcfg.get("natural_pacing", True) and not tcfg.get("fit_full_text", False),
            fit_full_text=tcfg.get("fit_full_text", False))

        clock = apply_picture_clock(
            segments,
            video_path=video_path,
            audio_wav=audio_wav if os.path.exists(audio_wav) else None,
            trust_wav=os.path.exists(audio_wav),
            sidecar=sidecar_path(out_dir, stem),
            speechmap_path=speechmap.default_path(out_dir, stem),
            reset=False,
        )
        if clock.get("applied"):
            save_vi_srt_file(vi_srt, segments, cfg=tr)

        tcfg = cfg["tts"]
        t_engine = (tcfg.get("engine", "edge") or "edge").lower()
        t_voice = (tcfg.get("vieneu_voice") if t_engine == "vieneu"
                   else tcfg.get("capcut_voice") if t_engine == "capcut"
                   else tcfg.get("narrator_voice", "vi-VN-NamMinhNeural"))
        narrator = {"voice": t_voice or "vi-VN-NamMinhNeural",
                    "pitch": tcfg.get("narrator_pitch", "+0Hz")}
        tts_fail_report = os.path.join(out_dir, f"{stem}.tts_loi.txt")
        if os.path.exists(tts_fail_report):
            os.remove(tts_fail_report)  # xoá báo cáo lỗi cũ để không nhầm với lần chạy này
        tts_kwargs = dict(total_duration=duration,
            engine=t_engine,
            voice_mode=tcfg.get("voice_mode", "narrator"), narrator=narrator,
            base_rate=tcfg.get("base_rate", "+0%"), max_speed=min(1.4, tcfg.get("max_speed", 1.4)),
            min_gap=tcfg.get("min_gap", 0.08), concurrency=tcfg.get("concurrency", 8),
            max_retries=tcfg.get("max_retries", 4), retry_base_delay=tcfg.get("retry_delay", 1.2),
            fail_report_path=tts_fail_report, recover_drift=tcfg.get("recover_drift", False),
            vieneu_voice=tcfg.get("vieneu_voice"), vieneu_voices=tcfg.get("vieneu_voices"),
            vieneu_options=tcfg.get("vieneu_options"),
            capcut_options=tcfg.get("capcut_options"),
            trim=tcfg.get("trim_silence", True),
            sync_offset_seconds=tcfg.get("sync_offset_seconds", 0.0),
            sync_mode=tcfg.get("sync_mode", "strict"),
            trim_overflow=tcfg.get("trim_overflow", True),
            max_overhang=tcfg.get("max_overhang_seconds", 0.75),
            lock_av=tcfg.get("lock_av", True),
            max_start_drift=tcfg.get("max_start_drift_seconds", 5.0),
            semantic_cfg=tr if (tr.get("sentence_captions", True) or tcfg.get("semantic_groups", tr.get("semantic_translation", True))) else None,
            natural_pacing=tcfg.get("natural_pacing", True),
            natural_max_speed=min(1.4, tcfg.get("natural_max_speed", 1.4)),
            fit_full_text=tcfg.get("fit_full_text", False),
        )
        if pacing_config is not None:
            from autodub.server.tts_batch_repair import build_with_batch_rescue
            from autodub.translate.semantic import atomic_json
            tts_kwargs = _cli_measured_tts_kwargs(tts_kwargs, pacing_config)
            tts_kwargs['semantic_cfg'] = tr
            options_path = os.path.join(out_dir, f'{stem}.pacing_options.json')
            try:
                with open(options_path, encoding='utf-8') as stream:
                    pacing_options = json.load(stream)
                if (not isinstance(pacing_options, dict)
                        or pacing_options.get('config_fingerprint') != pacing_config.fingerprint()):
                    pacing_options = {}
            except (OSError, ValueError, TypeError):
                pacing_options = {}
            pacing_options['config_fingerprint'] = pacing_config.fingerprint()
            def commit_pacing():
                atomic_json(options_path, pacing_options)
            pacing_rows = _cli_pacing_rows(segments)
            clips, placed_starts, placements = build_with_batch_rescue(
                pacing_rows, segments, clips_dir, tts_kwargs, tr,
                os.path.join(out_dir, f'{stem}.dich_cache.json'),
                os.path.join(out_dir, 'tts_batch_rescue.json'), pacing_options,
                commit=commit_pacing, log=log)
        else:
            clips, placed_starts, placements = tts.build_voice_track(segments, clips_dir, **tts_kwargs)
        from autodub.timeline import summarize
        log(f"Chống đè thoại: {summarize(placements)}", "ok")
        use_placed = pacing_config is not None or not bool(tcfg.get("fit_full_text", False))
        save_vi_srt_file(vi_srt, segments, cfg=tr, use_placed=use_placed)

        v = cfg["video"]

        # 6) Ghép audio theo timeline
        log("Ghép giọng vào đúng vị trí thời gian...", "step")
        valid_clips = [c for c in clips if c]
        valid_starts = [s for c, s in zip(clips, placed_starts) if c]
        if not valid_clips:
            log("TTS không tạo được clip giọng Việt nào. Dừng trước khi render để "
                "tránh xuất file chỉ còn tiếng gốc + phụ đề.", "err")
            log(f"Xem báo cáo lỗi TTS: {tts_fail_report}", "err")
            return 1
        t6 = time.time()
        dub_wav = video.assemble_timeline_audio(
            valid_clips, valid_starts, duration, dub_wav,
            mode=v.get("audio_mix_mode", "auto"),
            chunk_seconds=v.get("audio_mix_chunk_seconds", 120),
        )
        dub_wav = video.lock_audio_to_picture_duration(dub_wav, duration)
        if pacing_config is not None:
            from autodub.tts.pacing_adapter import validate_manifest
            validate_manifest(out_dir, stem, pacing_rows, pacing_config, duration, dub_wav,
                glossary_path=os.path.join(out_dir, f'{stem}.glossary.json'))
        log(f"Bước 6 hoàn tất trong {time.time() - t6:.1f}s.", "ok")

        from autodub.video.sync_check import check_dub_sync
        sync_report = check_dub_sync(
            video_path, dub_wav, segments,
            out_dir=out_dir, duration=duration, stem=stem, make_previews=True,
            placements_max_drift=max((p.drift for p in placements), default=0.0),
        )
        kind = "ok" if sync_report.get("verdict") == "ok" else (
            "warn" if sync_report.get("verdict") == "warn" else "err")
        log(sync_report.get("message") or "Đã kiểm tra khớp hình.", kind)
        if sync_report.get("verdict") == "fail":
            if pacing_config is not None:
                log('Kiểm tra khớp hình chưa đạt; dừng trước khi xuất phim.', 'err')
                return 1
            log("Kiểm tra khớp hình chưa đạt — vẫn xuất cả phim để có file dùng được.",
                "warn")

        # 7) Render video cuối
        hardsub = None
        if v.get("hardsub_vietnamese"):
            vw, vh = ffprobe_video_size(video_path)
            if vw <= 0 or vh <= 0:
                vw, vh = 1280, 720
            hardsub = os.path.join(tmp_dir, f"{stem}.display.ass")
            overlays.save_ass(hardsub, display_clauses(segments, tr, use_placed=use_placed), vw, vh,
                              v.get("subtitle_style"), use_placed=use_placed)
        t7 = time.time()
        from autodub.utils import resolve_keep_original_db
        keep_db = resolve_keep_original_db(v)
        if keep_db is not None and bg_job is None:
            log(f"Giữ âm gốc: {keep_db:+.1f} dB", "info")
        if pacing_config is not None:
            validate_manifest(out_dir, stem, pacing_rows, pacing_config, duration, dub_wav,
                glossary_path=os.path.join(out_dir, f'{stem}.glossary.json'))
        video.render_final(
            video_path, dub_wav, final_out,
            blur_bottom_ratio=v.get("blur_bottom_ratio", 0.0),
            blur_strength=v.get("blur_strength", 20),
            keep_original_db=keep_db,
            subtitle_srt=hardsub, delogo=v.get("delogo"),
            regions=v.get("regions"),
            use_gpu=v.get("use_gpu", True),
            subtitle_style=v.get("subtitle_style"),
            force_h264=v.get("force_h264", True),
            x264_preset=v.get("x264_preset", "superfast"),
            cpu_threads=v.get("cpu_threads", 4),
            background_audio=(bg_job.wait() if bg_job is not None and keep_db is not None else None),
            background_db=float(v.get("background_db", -6.0)),
        )
        log(f"Bước 7 hoàn tất trong {time.time() - t7:.1f}s.", "ok")

        from autodub.youtube_pack.dub_scenes import attach_dub_thumbnails
        pack = attach_dub_thumbnails(
            video_path, segments=segments, out_dir=out_dir, duration=duration,
            title=stem, cfg=cfg, logger=log, fallback_video=final_out)
        if pack.get("thumbnail_path"):
            print(f"{C.G}  Thumbnail:{C.E} {pack['thumbnail_path']}")
            if pack.get("caption_path"):
                print(f"{C.DIM}  Câu thumbnail: {pack['caption_path']}{C.E}")

    finally:
        # Existing temp folders may contain a previous run or user diagnostics.
        # Only recursively remove the directory created by this invocation.
        durable_review = any(os.path.isfile(os.path.join(tmp_dir, name)) for name in
                             ('non_speech.json', 'review_latest.json', 'review_source.json'))
        if owns_tmp_dir and not cfg["output"].get("keep_temp") and not durable_review:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    dt = time.time() - t0
    speed_x = duration / dt if dt > 0 else 0
    log(f"XONG trong {dt/60:.1f} phút  ({speed_x:.1f}x thời lượng video)", "ok")
    print(f"\n{C.G}▶ Video tiếng Việt:{C.E} {final_out}")
    print(f"{C.DIM}  Phụ đề gốc: {src_srt}\n  Phụ đề Việt: {vi_srt}{C.E}")
    if os.path.exists(tts_fail_report):
        print(f"{C.Y}  ⚠ Có dòng bị câm tiếng (TTS lỗi) — xem chi tiết: {tts_fail_report}{C.E}")
    print()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nĐã hủy.")
        sys.exit(130)
