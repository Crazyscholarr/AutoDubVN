"""Bộ lọc màu phim & hiệu ứng VHS / Phim nhựa 1978 cho FFmpeg (Dub + AI Story).

Mọi bộ lọc chạy 100% nội bộ bằng FFmpeg, tự điều chỉnh cỡ chữ theo độ phân giải
(16:9 ngang, 9:16 dọc, 1:1 vuông) và đặt TRƯỚC lớp phụ đề để chữ Việt luôn sắc nét.
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional

VIDEO_LOOK_PROFILES: Dict[str, Dict[str, str]] = {
    "none": {
        "id": "none",
        "name": "Giữ nguyên hình gốc",
        "short": "Nguyên bản",
        "description": "Không áp bộ lọc màu hay hạt phim.",
    },
    "vhs_1978": {
        "id": "vhs_1978",
        "name": "📼 Băng VHS / Phim Nhựa 1978 · Hồ Sơ Mật (Màu lạnh + Hạt + REC ● 1978)",
        "short": "VHS 1978 + REC",
        "description": "Màu phim Kodak 1978 lạnh tối, hạt nhiễu băng từ, tối 4 góc và đóng dấu REC ● ARCHIVE 1978.",
    },
    "vhs_1978_clean": {
        "id": "vhs_1978_clean",
        "name": "🎞️ Phim Nhựa Cổ 1978 (Màu lạnh + Hạt nhiễu · không chữ REC)",
        "short": "Phim Cổ 1978",
        "description": "Giống màu phim nhựa / VHS 1978 nhưng không in dòng REC (hợp video đã có sẵn ngày giờ).",
    },
    "noir_archive": {
        "id": "noir_archive",
        "name": "🖤 Phim Đen Trắng Giải Mật 1960s (Tương phản cao + Hạt 16mm)",
        "short": "Đen Trắng 1960s",
        "description": "Đen trắng tương phản cao, hạt 16mm và tối góc kiểu băng tài liệu cổ thập niên 1960.",
    },
}

_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\consolab.ttf",
    r"C:\Windows\Fonts\consola.ttf",
    r"C:\Windows\Fonts\lucon.ttf",
    r"C:\Windows\Fonts\courbd.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)


def _find_mono_font() -> Optional[str]:
    for path in _FONT_CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


def _escape_ffmpeg_path(path: str) -> str:
    return path.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def video_look_catalog() -> List[Dict[str, str]]:
    return [dict(item) for item in VIDEO_LOOK_PROFILES.values()]


def normalize_film_look(look_id: Optional[str]) -> str:
    key = str(look_id or "none").strip().lower()
    return key if key in VIDEO_LOOK_PROFILES else "none"


def build_video_look_filter(
    look_id: Optional[str],
    width: int = 1280,
    height: int = 720,
) -> str:
    """Trả chuỗi FFmpeg filter cho bộ lọc hình ảnh (rỗng nếu 'none')."""
    key = normalize_film_look(look_id)
    if key == "none":
        return ""

    w = max(160, int(width or 1280))
    h = max(160, int(height or 720))
    short_side = min(w, h)

    if key == "noir_archive":
        return (
            "hue=s=0,"
            "eq=contrast=1.18:brightness=-0.04:gamma=0.95,"
            "noise=alls=14:allf=t+u,"
            "vignette=PI/4.0"
        )

    # Shared Kodak Ektachrome / 1978 VHS archival base
    base = (
        "eq=contrast=1.08:brightness=-0.03:saturation=0.56:gamma=0.96,"
        "colorbalance=rs=-0.04:gs=0.02:bs=0.08:rh=-0.02:gh=0.01:bh=0.04,"
        "noise=alls=11:allf=t+u,"
        "vignette=PI/4.6"
    )
    if key == "vhs_1978_clean":
        return base

    # vhs_1978: add subtle archival REC ● indicator + ARCH-1978 stamp at top-left
    pad_x = max(18, int(round(w * 0.035)))
    pad_y = max(18, int(round(h * 0.035)))
    dot_sz = max(10, int(round(short_side * 0.018)))
    font_sz = max(16, int(round(short_side * 0.028)))
    small_sz = max(13, int(round(short_side * 0.020)))

    hud_parts = [
        base,
        # Blinking red REC indicator box (1s on / 0.5s off)
        f"drawbox=x={pad_x}:y={pad_y + max(2, (font_sz - dot_sz) // 2)}:"
        f"w={dot_sz}:h={dot_sz}:color=red@0.85:t=fill:enable='lt(mod(t,1.5),1.0)'",
    ]
    font_path = _find_mono_font()
    if font_path:
        f_esc = _escape_ffmpeg_path(font_path)
        text_x = pad_x + dot_sz + max(8, dot_sz // 2)
        hud_parts.append(
            f"drawtext=fontfile='{f_esc}':text='REC  ARCHIVE 1978':"
            f"x={text_x}:y={pad_y}:fontsize={font_sz}:"
            "fontcolor=white@0.82:shadowcolor=black@0.75:shadowx=1:shadowy=1"
        )
        hud_parts.append(
            f"drawtext=fontfile='{f_esc}':text='CLASSIFIED // DECLASSIFIED FILE':"
            f"x={pad_x}:y={pad_y + font_sz + 8}:fontsize={small_sz}:"
            "fontcolor=0xD7E6DF@0.68:shadowcolor=black@0.70:shadowx=1:shadowy=1"
        )
    return ",".join(hud_parts)
