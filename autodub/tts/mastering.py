"""Clock-preserving voice normalization, background ducking and AAC mastering."""
from __future__ import annotations
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time

from ..utils import run, ffprobe_duration
from ..video.common import audio_duration_lock_chain, media_temp_path


def file_identity(path):
    path=Path(path).resolve();stat=path.stat()
    return dict(path=str(path),size=stat.st_size,mtime_ns=stat.st_mtime_ns)


def _summary_value(block, label, unit):
    match=re.search(rf'{label}:\s*(-?(?:inf|[\d.]+))\s*{unit}',block)
    if not match:
        raise RuntimeError('Không đo được LUFS/true peak của audio.')
    return float(match.group(1))


def analyse_loudness(path):
    """Integrated loudness, true peak, LRA and gate threshold (EBU R128).

    ``ebur128=peak=true`` gives the same measurements as a loudnorm analysis
    pass (verified on real dubbed tracks: -15.8 vs -15.78 LUFS, -3.0 vs -2.95
    dBTP) while running ~8x faster, which matters because mastering measures
    the full-length track three times. Keys keep the loudnorm names.
    """
    result=run(['ffmpeg','-nostdin','-hide_banner','-i',str(path),'-map','0:a:0','-vn',
        '-af','ebur128=peak=true:framelog=quiet','-f','null','-'],timeout=3600)
    text=result.stderr or ''
    if 'Summary:' not in text:
        raise RuntimeError('Không đo được LUFS/true peak của audio.')
    summary=text.rsplit('Summary:',1)[1]
    integrated=summary.split('Loudness range:',1)[0]
    loudness_range=summary.split('Loudness range:',1)[1] if 'Loudness range:' in summary else ''
    true_peak=summary.split('True peak:',1)[1] if 'True peak:' in summary else ''
    data=dict(input_i=_summary_value(integrated,'I','LUFS'),
              input_thresh=_summary_value(integrated,'Threshold','LUFS'),
              input_lra=_summary_value(loudness_range,'LRA','LU'),
              input_tp=_summary_value(true_peak,'Peak','dBFS'),
              target_offset=0.)
    for key in ('input_i','input_tp','input_lra','input_thresh','target_offset'):
        if not math.isfinite(data[key]) or (key=='input_i' and data[key]<=-69.9):
            raise RuntimeError('Audio không có lời đo được hoặc số đo âm lượng không hữu hạn.')
    return data


def loudnorm_filter(stats, target=-16., peak=-2.):
    return (f'loudnorm=I={target}:TP={peak}:LRA=50:measured_I={stats["input_i"]}:'
        f'measured_TP={stats["input_tp"]}:measured_LRA={stats["input_lra"]}:'
        f'measured_thresh={stats["input_thresh"]}:offset={stats["target_offset"]}:'
        'linear=true:print_format=json')


def voice_gain_filter(stats, target=-16., peak=-2.5):
    """Exact gain to the target loudness plus a latency-compensated peak guard.

    Two-pass loudnorm falls back to dynamic mode (192 kHz, ~1.5 min per
    10 min of audio) whenever the gain would push true peak above the ceiling.
    A fixed gain keeps the voice untouched; the limiter only catches the rare
    peaks and adds no delay (latency=1), so the voice clock stays sample exact.
    """
    gain = float(target) - float(stats["input_i"])
    limit = 10 ** (float(peak) / 20)
    return (f"volume={gain:.3f}dB,"
            f"alimiter=limit={limit:.5f}:level=disabled:latency=1:attack=5:release=50")


def _write_json(path,data):
    temporary=Path(str(path)+'.tmp')
    temporary.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    os.replace(temporary,path)


def prepare_mastered_audio(video,dub,out_path,duration,keep_db,source_start=0.,dub_start=0.,log=None):
    """Create lossless references before encoding; never resample mixed clocks.

    The original background clock is repaired separately. The measured voice
    clock stays the master throughout normalization, ducking and final encoding.
    No speech is trimmed; all filters are compensated back to sample zero.
    """
    if not math.isfinite(duration) or duration<=0:
        raise ValueError('Thời lượng mastering không hợp lệ.')
    work=Path(out_path).resolve().parent/'_tmp';work.mkdir(parents=True,exist_ok=True)
    identity=dict(version=1,video=file_identity(video),dub=file_identity(dub),duration=duration,
        keep_db=keep_db,source_start=source_start,dub_start=dub_start,
        voice_lufs=-16.,voice_tp=-2.,ducking='threshold=.02:ratio=8:attack=10:release=250',
        limiter='-2dB,latency_compensated',rate=48000,channels=2,normalizer='gain+alimiter-v1')
    key=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:24]
    audio=work/f'mastered_audio_{key}.m4a';sidecar=Path(str(out_path)+'.audio_mix.json')
    cache=work/f'mastered_audio_{key}.json'
    try:
        saved=json.loads(cache.read_text(encoding='utf-8'))
        if (saved['identity']==identity and saved['audio_identity']==file_identity(audio)
                and saved['voice_identity']==file_identity(saved['voice_reference'])
                and (not saved.get('background_reference') or
                     saved['background_identity']==file_identity(saved['background_reference']))
                and saved['final_loudness']['input_tp']<=-1.5
                and abs(ffprobe_duration(str(audio))-duration)<.025):
            _write_json(sidecar,saved)
            return str(audio)
    except (OSError,ValueError,KeyError,TypeError):
        pass
    def emit(message):
        if log:log(message,'info')
    started=time.monotonic()
    emit('Mastering: đo LUFS giọng Việt, chuẩn hóa về -16 LUFS và hạ nền theo thoại...')
    voice=work/f'mastered_voice_{key}.flac'
    background=work/f'mastered_background_{key}.flac' if keep_db is not None else None
    lock=audio_duration_lock_chain(duration,async_resample=False)
    def input_args(path,start):
        return (['-ss',f'{start:.6f}'] if start>0 else [])+['-i',str(path)]
    stages={}
    stats=analyse_loudness(dub)
    mark=time.monotonic()
    temporary=media_temp_path(str(voice))
    try:
        run(['ffmpeg','-nostdin','-hide_banner','-y',*input_args(dub,dub_start),
             '-map','0:a:0','-vn','-af',f'{lock},{voice_gain_filter(stats)},{lock}',
             '-ar','48000','-ac','2','-c:a','flac','-sample_fmt','s32',temporary],timeout=3600)
        if abs(ffprobe_duration(temporary)-duration)>=.005:
            raise RuntimeError('Chuẩn âm lượng làm thay đổi đồng hồ giọng.')
        os.replace(temporary,voice)
    finally:
        if os.path.exists(temporary):os.remove(temporary)
    stages['normalize_sec']=time.monotonic()-mark
    voice_stats=analyse_loudness(voice)
    if abs(voice_stats['input_i']+16)>1.:
        raise RuntimeError(f'Giọng chưa đạt -16 LUFS: {voice_stats["input_i"]:.2f}.')
    emit(f'Đã cân âm lượng giọng ({voice_stats["input_i"]:.2f} LUFS); đang chuẩn bị nền theo lời thoại...')
    if background:
        mark=time.monotonic();temporary=media_temp_path(str(background))
        graph=(f'[0:a]{audio_duration_lock_chain(duration)},volume={float(keep_db)}dB[bg];'
            f'[bg][1:a]sidechaincompress=threshold=0.02:ratio=8:attack=10:release=250:'
            f'detection=rms:link=average,{lock}[duck]')
        try:
            run(['ffmpeg','-nostdin','-hide_banner','-y',*input_args(video,source_start),
                '-i',str(voice),'-filter_complex',graph,'-map','[duck]','-vn',
                '-ar','48000','-ac','2','-c:a','flac','-sample_fmt','s32',temporary],timeout=3600)
            if abs(ffprobe_duration(temporary)-duration)>=.005:
                raise RuntimeError('Ducking làm thay đổi đồng hồ nền.')
            os.replace(temporary,background)
        finally:
            if os.path.exists(temporary):os.remove(temporary)
        stages['ducking_sec']=time.monotonic()-mark
    emit('Giọng và nền đã khớp thời lượng; đang mã hóa audio và kiểm tra đỉnh âm lượng...')
    final_gain=1.;final_stats=None
    for attempt in range(3):
        mark=time.monotonic();temporary=media_temp_path(str(audio))
        inputs=['-i',str(voice)]
        if background:
            inputs+=['-i',str(background)]
            graph='[0:a][1:a]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[mix];'
            source='[mix]'
        else:
            graph='';source='[0:a]'
        # level=false avoids alimiter's automatic makeup gain. latency=true
        # removes its look-ahead delay, preserving the measured cue clock.
        graph+=f'{source}volume={final_gain},alimiter=limit=0.794328:level=false:latency=true,{lock}[aout]'
        try:
            run(['ffmpeg','-nostdin','-hide_banner','-y',*inputs,'-filter_complex',graph,
                '-map','[aout]','-vn','-ar','48000','-ac','2','-c:a','aac','-aac_coder','fast','-b:a','192k',temporary],timeout=3600)
            if abs(ffprobe_duration(temporary)-duration)>=.025:
                raise RuntimeError('AAC mastering chưa khớp đồng hồ hình.')
            final_stats=analyse_loudness(temporary)
            if final_stats['input_tp']<=-1.5:
                os.replace(temporary,audio)
                stages['encode_sec']=stages.get('encode_sec',0.)+time.monotonic()-mark
                break
            final_gain*=10**((-1.7-final_stats['input_tp'])/20)
        finally:
            if os.path.exists(temporary):os.remove(temporary)
    else:
        raise RuntimeError('AAC vẫn vượt -1.5 dBTP sau ba lượt đo lại.')
    report=dict(identity=identity,audio=str(audio),audio_identity=file_identity(audio),
        voice_reference=str(voice),voice_identity=file_identity(voice),
        background_reference=str(background) if background else None,
        background_identity=file_identity(background) if background else None,
        voice_gain=final_gain,background_gain=final_gain,raw_voice_loudness=stats,
        voice_loudness=voice_stats,final_loudness=final_stats,stages=stages,
        elapsed_sec=time.monotonic()-started,clock_preserved=True,ducking=background is not None)
    _write_json(cache,report);_write_json(sidecar,report)
    emit(f'Mastering đạt: giọng {voice_stats["input_i"]:.2f} LUFS, AAC {final_stats["input_tp"]:.2f} dBTP; giữ đủ {duration:.6f}s.')
    return str(audio)
