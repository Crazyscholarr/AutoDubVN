"""Corroborate Chinese ASR with repeated bottom-of-frame OCR observations.

OCR is never a source of new speech. Only a close textual match to an existing
timed utterance can change its spelling. Qwen must realign the corrected text.
"""
from __future__ import annotations

from collections import defaultdict, OrderedDict
from difflib import SequenceMatcher
from io import BytesIO
from queue import Queue, Empty, Full
import re
import subprocess
import time
from functools import lru_cache
from threading import Lock, Event, Thread

from ..utils import (raise_if_cancelled, active_cancel_event,
                     register_running_process, unregister_running_process,
                     _creationflags_for)
from .common import _MODEL_CACHE


_OCR_SETUP_LOCK = Lock()
_CV2_THREADS_CONFIGURED = False
# Mean absolute difference (0-255) of a 240x48 grey thumbnail of the caption
# band; JPEG noise on a static caption stays well below this, a changed line
# of text is far above it.
_NEAR_DUPLICATE_MAD = 2.0
_MAX_REUSE_RUN = 2


def _read_jpegs(stream, max_frame_bytes=32 * 1024 * 1024):
    """Read complete JPEGs without confusing metadata with entropy markers."""
    buffer = bytearray()

    def need(count):
        if count > max_frame_bytes:
            raise RuntimeError('OCR JPEG frame exceeds its 32 MiB limit')
        while len(buffer) < count:
            chunk = stream.read1(65536)
            if not chunk:
                return False
            buffer.extend(chunk)
        return True

    def require(count):
        if not need(count):
            raise RuntimeError('Truncated OCR JPEG stream')

    while need(2):
        if buffer[:2] != b'\xff\xd8':
            raise RuntimeError('Invalid OCR JPEG stream')
        position, entropy = 2, False
        while True:
            if entropy:
                marker_at = buffer.find(b'\xff', position)
                if marker_at < 0:
                    position = len(buffer)
                    require(position+1)
                    continue
                require(marker_at+2)
                marker = buffer[marker_at+1]
                if marker == 0 or 0xd0 <= marker <= 0xd7:
                    position = marker_at+2  # stuffed FF or restart marker
                    continue
                if marker == 0xff:
                    position = marker_at+1  # marker padding
                    continue
                position, entropy = marker_at, False
            require(position+2)
            if buffer[position] != 0xff:
                raise RuntimeError('Invalid OCR JPEG marker')
            marker_at = position+1
            while buffer[marker_at] == 0xff:
                marker_at += 1
                require(marker_at+1)
            marker = buffer[marker_at]
            if marker == 0xd9:
                end = marker_at+1
                require(end)
                frame = bytes(buffer[:end])
                del buffer[:end]
                yield frame
                break
            if marker in (0, 0xd8) or 0xd0 <= marker <= 0xd7:
                raise RuntimeError('Invalid OCR JPEG marker')
            if marker == 1:  # standalone TEM marker
                position = marker_at+1
                continue
            require(marker_at+3)
            length = int.from_bytes(buffer[marker_at+1:marker_at+3], 'big')
            if length < 2:
                raise RuntimeError('Invalid OCR JPEG segment length')
            position = marker_at+1+length
            require(position)
            entropy = marker == 0xda
    if buffer:
        raise RuntimeError('Truncated OCR JPEG stream')


def _iter_jpeg_frames(command, timeout=90, stats=None):
    """Stream bounded JPEG evidence from an owned, cancellable ffmpeg."""
    raise_if_cancelled()
    owner = active_cancel_event('ffmpeg')
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=_creationflags_for(command))
    register_running_process(proc, cancel_event=owner, resource='ffmpeg')
    frames, stopped, done = Queue(maxsize=2), Event(), object()
    stderr_tail = bytearray()
    started = time.monotonic()
    decode_wait = consumer_s = 0.

    def enqueue(item):
        while not stopped.is_set():
            try:
                frames.put(item, timeout=.1)
                return
            except Full:
                pass

    def read_stdout():
        try:
            for frame in _read_jpegs(proc.stdout):
                if stopped.is_set():
                    break
                enqueue(frame)
        except Exception as exc:
            enqueue(exc)
        finally:
            enqueue(done)

    def read_stderr():
        try:
            while not stopped.is_set():
                chunk = proc.stderr.read1(4096)
                if not chunk:
                    break
                stderr_tail.extend(chunk)
                del stderr_tail[:-4096]
        except (OSError, ValueError):
            pass  # the owner's cleanup may close a pipe

    readers = [Thread(target=read_stdout, name='ocr-jpeg-reader', daemon=True),
               Thread(target=read_stderr, name='ocr-stderr-reader', daemon=True)]

    def check():
        raise_if_cancelled()
        if owner is not None and owner.is_set():
            raise InterruptedError('Đã hủy OCR đang chạy')
        if timeout is not None and time.monotonic()-started-consumer_s > timeout:
            raise RuntimeError(f'OCR ffmpeg exceeded its {timeout:g}s timeout')

    try:
        for reader in readers:
            reader.start()
        while True:
            check()
            tick = time.monotonic()
            try:
                item = frames.get(timeout=.1)
            except Empty:
                continue
            finally:
                decode_wait += time.monotonic()-tick
            check()
            if item is done:
                break
            if isinstance(item, Exception):
                raise item
            tick = time.monotonic()
            try:
                yield item
            finally:
                # The previous timeout covered decoding only. OCR/PIL work in
                # the caller must not consume a healthy decoder's deadline.
                consumer_s += time.monotonic()-tick
        while proc.poll() is None:
            check()
            tick = time.monotonic()
            try:
                proc.wait(timeout=.1)
            except subprocess.TimeoutExpired:
                pass
            decode_wait += time.monotonic()-tick
        check()
        if proc.returncode:
            readers[1].join(timeout=2)
            error = bytes(stderr_tail).decode('utf-8', errors='replace')
            raise RuntimeError(f'OCR ffmpeg failed ({proc.returncode}): {error}')
    finally:
        stopped.set()
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
        finally:
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
            for reader in readers:
                if reader.ident is not None:
                    reader.join(timeout=2)
            unregister_running_process(proc)
            if stats is not None:
                stats['decode_s'] = decode_wait
                stats['decode_wall_s'] = time.monotonic()-started


def lexical(text):
    return ''.join(c for c in text if c.isalnum())


@lru_cache(maxsize=4096)
def pronunciations(character):
    from pypinyin import pinyin, Style
    return frozenset(pinyin(character, style=Style.NORMAL, heteronym=True)[0])


def compatible_edits(before, after, edits):
    for kind,a,b,c,d in edits:
        if kind == 'replace':
            if b-a != d-c:
                return False
            if any(not (pronunciations(x) & pronunciations(y))
                   for x,y in zip(before[a:b],after[c:d])):
                return False
        elif kind == 'insert':
            # Only a short internal grammatical particle can be restored.
            if a in (0,len(before)) or d-c != 1 or after[c:d] not in '的地得了着过':
                return False
        elif kind == 'delete':
            return False
    return True


def corroborated_text(segments, observations):
    """Return a revised transcript and an audit of conservative replacements."""
    replacements, used = [], set()
    for row in observations:
        target = lexical(row['text'])
        if row.get('frames', 0) < 2 or row.get('confidence', 0) < .96 or len(target) < 5:
            continue
        if not all('\u3400' <= c <= '\u9fff' for c in target):
            continue
        nearby = [i for i,s in enumerate(segments)
                  if s.end > row['start']-1 and s.start < row['end']+1]
        candidates = []
        for i in nearby:
            body = ''
            for j in range(i, min(len(segments), nearby[-1]+1)):
                body += lexical(segments[j].text)
                if len(body) > len(target)+2:
                    break
                if abs(len(body)-len(target)) > 2 or len(body) < 4:
                    continue
                match = SequenceMatcher(None, body, target, autojunk=False)
                edits = [op for op in match.get_opcodes() if op[0] != 'equal']
                # A subtitle may omit interjections or lag the speaker. Never
                # let a match consume words from the neighboring subtitle.
                if not compatible_edits(body, target, edits):
                    continue
                same = sum(m.size for m in match.get_matching_blocks())
                changes = max(len(body), len(target))-same
                if same < 4 or changes > 2 or match.ratio() < .75:
                    continue
                if segments[i].start > row['end'] or segments[j].end < row['start']:
                    continue
                distance = abs((segments[i].start+segments[j].end-row['start']-row['end'])/2)
                candidates.append((match.ratio(), -distance, i, j, body))
        if not candidates:
            continue
        _, _, i, j, before = max(candidates)
        if before == target or any(k in used for k in range(i,j+1)):
            continue
        used.update(range(i,j+1))
        replacements.append(dict(first=i, last=j, start=segments[i].start,
                                 end=segments[j].end, before=before, after=target,
                                 confidence=row['confidence'], frames=row['frames']))
    words = [s.text for s in segments]
    for row in sorted(replacements, key=lambda r:r['first'], reverse=True):
        i,j = row['first'],row['last']
        prefix = re.match(r'^\W*', words[i]).group()
        suffix = re.search(r'\W*$', words[j]).group()
        words[i:j+1] = [prefix+row['after']+suffix]
    return ''.join(words), replacements


def _speech_frame(index, speech_ranges):
    return speech_ranges is None or any(a-.5 <= index <= b+.5 for a,b in speech_ranges)


def observations_from_frames(records, speech_ranges=None):
    """Filter individual frame evidence before forming subtitle consensus.

    CPU OCR may finish before GPU word clocks. Keeping frame indices allows
    the same speech selection as a sequential scan, including gaps in speech.
    """
    observations = defaultdict(list)
    for record in records:
        index = record['index']
        if not _speech_frame(index, speech_ranges):
            continue
        for item in record['items']:
            text, score = item['text'], item['score']
            if score >= .96 and len(lexical(text)) >= 5:
                observations[text].append((float(index), float(score)))
    rows = []
    for text, values in observations.items():
        groups = []
        for value in values:
            if not groups or value[0]-groups[-1][-1][0] > 1.1:
                groups.append([])
            groups[-1].append(value)
        for group in groups:
            if len(group) >= 2 and group[-1][0]-group[0][0] <= 8:
                rows.append(dict(text=text, start=group[0][0], end=group[-1][0]+1,
                                 frames=len(group), confidence=min(v for _,v in group)))
    return sorted(rows, key=lambda r:r['start'])


class ExactFrameCache:
    """Bounded immutable OCR evidence shared by independent worker engines.

    The lock only protects cache bookkeeping. An OCR miss must be recognized
    outside it so cancellation and unrelated frames never wait for inference.
    Concurrent misses for the same pixels may safely recognize twice.
    """
    def __init__(self, max_entries=128, max_bytes=32 * 1024 * 1024):
        if max_entries < 0 or max_bytes < 0:
            raise ValueError('OCR cache limits must be non-negative')
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self._items = OrderedDict()
        self._bytes = 0
        self._lock = Lock()

    def get(self, key):
        with self._lock:
            items = self._items.get(key)
            if items is not None:
                self._items.move_to_end(key)
            return items

    def put(self, key, items):
        size = len(key[-1])
        if not self.max_entries or size > self.max_bytes:
            return
        snapshot = tuple((text, float(score)) for text, score in items)
        with self._lock:
            # Another worker may have stored this key while OCR ran. Replacing
            # that entry must not charge the same pixels to the budget twice.
            if key in self._items:
                self._items.pop(key)
                self._bytes -= size
            self._items[key] = snapshot
            self._bytes += size
            while (len(self._items) > self.max_entries or
                   self._bytes > self.max_bytes):
                old_key, _ = self._items.popitem(last=False)
                self._bytes -= len(old_key[-1])

    def __len__(self):
        with self._lock:
            return len(self._items)

    @property
    def byte_size(self):
        with self._lock:
            return self._bytes


class VisualText:
    # Keep context shared by adjacent windows without retaining a movie's
    # frames. Exact-pixel keys share readings across windows. Within one scan a
    # near-identical consecutive frame may reuse the previous reading, bounded
    # so every long caption still gets repeated real inferences.
    _CACHE_ENTRIES = 128
    _CACHE_BYTES = 32 * 1024 * 1024
    # Production dialogue ASR enables bounded near-duplicate reuse; the bare
    # engine keeps exact-pixel semantics.
    reuse_near_duplicates = False

    def __init__(self, worker_index=0, frame_cache=None, reuse_near_duplicates=False):
        global _CV2_THREADS_CONFIGURED
        from .ocr_runtime import create_ocr_engine
        import cv2
        # RapidOCR wrappers mutate their preprocessing/parameter state. Each
        # parallel worker needs its own wrapper and ONNX sessions.
        key = ('dialogue-ocr', 'cpu', worker_index)
        # OpenCV's thread setting is process-global. Configure it before the
        # first worker runs, then leave it alone when more workers initialize.
        # Serial model setup also protects ONNX model downloads/cache inserts.
        with _OCR_SETUP_LOCK:
            if not _CV2_THREADS_CONFIGURED:
                cv2.setNumThreads(2)
                _CV2_THREADS_CONFIGURED = True
            if key not in _MODEL_CACHE:
                _MODEL_CACHE[key] = create_ocr_engine({
                    'Global.use_cls': False, 'Global.log_level': 'error',
                    'Det.limit_side_len': 960, 'Det.limit_type': 'max',
                    'EngineConfig.onnxruntime.intra_op_num_threads': 2,
                    'EngineConfig.onnxruntime.inter_op_num_threads': 2,
                })
            self.engine = _MODEL_CACHE[key]
        self._frame_cache = frame_cache
        self.reuse_near_duplicates = bool(reuse_near_duplicates)
    @property
    def _frame_cache_bytes(self):
        cache = getattr(self, '_frame_cache', None)
        return cache.byte_size if cache is not None else 0

    def _recognize_frame(self, frame):
        if getattr(self, '_frame_cache', None) is None:
            self._frame_cache = ExactFrameCache(self._CACHE_ENTRIES, self._CACHE_BYTES)
        key = (frame.shape, frame.dtype.str, frame.tobytes())
        items = self._frame_cache.get(key)
        if items is not None:
            self.stats['cache_hits'] += 1
            return items

        result = self.engine(frame)
        items = tuple((text, float(score)) for text, score
                      in zip(result.txts or (), result.scores or ()))
        self.stats['inferences'] += 1
        self._frame_cache.put(key, items)
        return items

    def scan(self, video_path, start, end, scratch, speech_ranges=None):
        records = self.scan_frames(video_path, start, end, scratch, speech_ranges)
        return observations_from_frames(records, speech_ranges)

    def scan_frames(self, video_path, start, end, scratch, speech_ranges=None):
        """Return per-frame text evidence with relative one-second indices."""
        # 1 fps supplies consensus for sustained captions. Shorter captions
        # keep their ASR spelling. Only the lower 35% is inspected, at a
        # bounded width; it never creates OCR-derived timestamps for speech.
        import numpy as np
        from PIL import Image
        records = []
        self.stats = dict(decode_s=0., recognize_s=0., frames=0,
                          cache_hits=0, inferences=0)
        raise_if_cancelled()
        # Four decoders otherwise each claim all CPU cores and starve the GPU
        # generation loop. JPEG/filter settings stay the same; cap CPU workers.
        command = ['ffmpeg','-nostdin','-v','error','-threads','2','-filter_threads','1','-ss',f'{start:.3f}',
                   '-i',str(video_path),'-t',f'{end-start:.3f}','-an',
                   '-vf','fps=1,scale=960:-2,crop=iw:ih*0.35:0:ih*0.65',
                   '-q:v','2','-threads:v','2','-f','image2pipe','-vcodec','mjpeg','pipe:1']
        stream = _iter_jpeg_frames(command, timeout=90, stats=self.stats)
        self.stats['near_duplicate_reuse'] = 0
        previous_thumb, previous_items, reused_run = None, None, 0
        try:
            for index, payload in enumerate(stream):
                raise_if_cancelled()
                if not _speech_frame(index, speech_ranges):
                    previous_thumb = None
                    continue
                with Image.open(BytesIO(payload)) as image:
                    rgb = image.convert('RGB')
                    thumb = np.asarray(rgb.convert('L').resize((240, 48)), dtype=np.int16)
                    frame = np.asarray(rgb)[:,:,::-1]
                tick = time.monotonic()
                # A static caption spans 2-4 one-second frames that differ only by
                # JPEG noise. Reuse the previous reading for such a frame, but run
                # a real inference at least every _MAX_REUSE_RUN+1 frames so long
                # captions still receive several independent OCR readings.
                if (self.reuse_near_duplicates and previous_thumb is not None
                        and reused_run < _MAX_REUSE_RUN
                        and float(np.abs(thumb - previous_thumb).mean()) <= _NEAR_DUPLICATE_MAD):
                    items = previous_items
                    reused_run += 1
                    self.stats['near_duplicate_reuse'] += 1
                else:
                    items = self._recognize_frame(frame)
                    reused_run = 0
                previous_thumb, previous_items = thumb, items
                self.stats['recognize_s'] += time.monotonic()-tick
                self.stats['frames'] += 1
                records.append(dict(index=index, items=[dict(text=text, score=float(score))
                    for text, score in items]))
        finally:
            stream.close()
        raise_if_cancelled()
        return records
