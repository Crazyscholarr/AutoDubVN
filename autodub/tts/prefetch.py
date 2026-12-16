"""Tạo giọng CapCut ngay trong lúc đang dịch (chạy song song).

Dịch dùng API dịch, CapCut dùng máy chủ khác — hai việc này không tranh tài
nguyên. Bộ này theo dõi file checkpoint của bước dịch; cụm câu nào đã dịch xong
toàn bộ thì gửi CapCut tạo clip luôn, lưu vào đúng thư mục cache clip. Khi bước
TTS chính chạy, các clip đã có sẵn được nạp từ cache ngay lập tức.

An toàn: chỉ là bộ làm nóng cache. Nếu chữ hoặc nhóm câu cuối cùng khác với lúc
tạo trước (ví dụ có bước sửa lời), bước TTS chính chỉ đơn giản là tạo lại cụm
đó — không có clip sai nào được dùng vì khóa cache gồm cả chữ, giọng và tốc độ.
"""
from __future__ import annotations

import copy
import threading
import time
from typing import Dict, List, Optional

from ..utils import log


class TTSPrefetcher:
    def __init__(self, source_cues, cfg: Dict, cache_path: str, clips_dir: str, *,
                 base_rate: str, capcut_options: Optional[dict], narrator: dict,
                 voice_mode: str = "narrator", concurrency: int = 6, poll_s: float = 4.0):
        self.cues = copy.deepcopy(list(source_cues))
        self.cfg = dict(cfg or {})
        self.cache_path = cache_path
        self.clips_dir = clips_dir
        self.base_rate = base_rate
        self.capcut_options = dict(capcut_options or {})
        self.narrator = dict(narrator or {})
        self.voice_mode = voice_mode
        self.concurrency = max(1, int(concurrency))
        self.poll_s = poll_s
        self._stop = threading.Event()
        self._done_inputs = threading.Event()
        self.submitted = 0
        self.errors = 0
        self._thread = threading.Thread(target=self._run, daemon=True, name="tts-prefetch")

    def start(self) -> "TTSPrefetcher":
        import os
        # Unit tests drive main() with fake providers; never call CapCut from a
        # background thread there.
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            self._thread.start()
        return self

    def finish(self, timeout: float = 120.0) -> None:
        """Translation finished: flush remaining ready units, then stop."""
        self._done_inputs.set()
        if self._thread.is_alive():
            self._thread.join(timeout)
        self._stop.set()

    def cancel(self) -> None:
        self._stop.set()
        self._done_inputs.set()

    # -- internals ---------------------------------------------------------
    def _spans(self):
        from .pacing import speech_units
        spans, units = speech_units(copy.deepcopy(self.cues), self.cfg)
        return spans, units

    def _voices(self, units) -> List[Optional[str]]:
        from .timeline import assign_voices
        probe = copy.deepcopy(units)
        assign_voices(probe, self.voice_mode, self.narrator, engine="capcut")
        return [u.voice for u in probe]

    def _ready_texts(self, spans) -> Dict[int, str]:
        from .. translate.content_cache import CueCheckpoint
        from ..translate.resume import artifact_paths
        checkpoint = CueCheckpoint(artifact_paths(self.cache_path)["cues"], {})
        texts: Dict[int, str] = {}
        for n, (lo, hi) in enumerate(spans):
            parts = []
            for cue in self.cues[lo:hi]:
                record = checkpoint.get(cue) or {}
                if record.get("status") != "ok" or not str(record.get("text_vi") or "").strip():
                    parts = None
                    break
                parts.append(str(record["text_vi"]).strip())
            if parts:
                texts[n] = " ".join(parts)
        return texts

    def _run(self):
        from .capcut import _synth_all_capcut
        try:
            spans, units = self._spans()
            voices = self._voices(units)
        except Exception as exc:  # noqa: BLE001 - optional accelerator
            log(f"Bỏ qua tạo giọng song song: {str(exc)[:160]}", "warn")
            return
        sent: Dict[int, str] = {}
        started = time.monotonic()
        while not self._stop.is_set():
            final_pass = self._done_inputs.is_set()
            try:
                ready = self._ready_texts(spans)
            except Exception:
                ready = {}
            batch = []
            for n, text in ready.items():
                if sent.get(n) == text:
                    continue
                unit = copy.deepcopy(units[n])
                unit.text = text
                unit.voice = voices[n]
                batch.append((n, unit))
            if batch and (len(batch) >= 8 or final_pass):
                try:
                    _synth_all_capcut([u for _, u in batch], self.clips_dir, self.base_rate,
                                      self.concurrency, capcut_options=self.capcut_options)
                    for n, u in batch:
                        sent[n] = u.text
                    self.submitted += len(batch)
                except InterruptedError:
                    return
                except Exception as exc:  # noqa: BLE001
                    self.errors += 1
                    log(f"Tạo giọng song song gặp lỗi, để bước TTS chính làm tiếp: {str(exc)[:120]}", "warn")
                    if self.errors >= 3:
                        return
            if final_pass:
                break
            self._done_inputs.wait(self.poll_s)
        if self.submitted:
            log(f"Đã tạo sẵn {self.submitted} cụm giọng trong lúc dịch "
                f"({time.monotonic() - started:.0f}s chạy song song).", "ok")
