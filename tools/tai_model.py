#!/usr/bin/env python3
"""Tải TRƯỚC toàn bộ model về máy, để lúc làm việc khỏi phải chờ.

Chạy:  python tools\\tai_model.py            (tải model giọng nói VieNeu-TTS)
       python tools\\tai_model.py --all      (tải cả model nhận dạng Paraformer)

Vì sao nên chạy: nếu để chương trình tự tải giữa chừng lúc đang lồng tiếng thì
vừa chậm vừa dễ hỏng cả mẻ. Tải trước một lần rồi các lần sau chạy hẳn offline.
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from autodub.utils import log, C  # noqa: E402


def tai_vieneu() -> bool:
    from autodub import tts
    log("=== Model GIỌNG NÓI (VieNeu-TTS) ===", "step")
    try:
        r = tts.prefetch_models()
    except Exception as e:
        log(f"Lỗi: {e}", "err")
        return False
    if r["loi"]:
        for x in r["loi"]:
            log(f"  hỏng: {x['repo']} — {x['loi'][:200]}", "err")
        return False
    return True


def tai_paraformer() -> bool:
    log("=== Model NHẬN DẠNG (Paraformer + VAD + chấm câu) ===", "step")
    try:
        from autodub import compat
        compat.patch_modelscope_hubconfig(verbose=False)
    except Exception:
        pass
    try:
        from funasr import AutoModel
    except ImportError:
        log("Chưa cài funasr — bỏ qua. Cài: python -m pip install \"funasr!=1.3.9\"",
            "warn")
        print("[CẢNH BÁO] Chưa cài funasr — model chưa được tải.")
        return False
    try:
        AutoModel(model="paraformer-zh", vad_model="fsmn-vad",
                  punc_model="ct-punc", device="cpu", disable_update=True)
        log("Model nhận dạng đã sẵn sàng.", "ok")
        return True
    except Exception as e:
        log(f"Tải model nhận dạng lỗi: {str(e)[:300]}", "err")
        return False


def main() -> int:
    t0 = time.time()
    lay_ca = "--all" in sys.argv or "-a" in sys.argv

    print()
    log("Tải model về máy — chỉ cần làm MỘT LẦN.", "info")
    print(f"{C.DIM}   Model lưu tại: {os.path.join(os.path.expanduser('~'), '.cache')}{C.E}\n")

    ok = tai_vieneu()
    if lay_ca:
        print()
        ok = tai_paraformer() and ok

    dt = time.time() - t0
    print()
    if ok:
        log(f"XONG sau {dt/60:.1f} phút. Giờ chạy run_gui.bat là không phải "
            "chờ tải nữa.", "ok")
    else:
        log("Có phần tải chưa xong — xem dòng lỗi phía trên. Mạng chập chờn thì "
            "cứ chạy lại lệnh này, phần đã tải sẽ được giữ nguyên.", "warn")
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nĐã dừng. Chạy lại lệnh này sẽ tải tiếp từ chỗ dở.")
        sys.exit(130)
