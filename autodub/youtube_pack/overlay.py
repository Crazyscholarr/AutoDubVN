"""Tách chữ overlay và vẽ thumbnail 16:9 (2 phong cách: Kịch tính Đỏ-Vàng & Hoạt hình Sticker)."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .const import (
    CARTOON_BADGE_BG,
    CARTOON_BOT_GRADIENT,
    CARTOON_CLOCK_BG,
    CARTOON_CLOCK_FG,
    CARTOON_PILL_BG,
    CARTOON_TOP_GRADIENT,
    LINE1_COLOR,
    LINE2_COLOR,
    STROKE_COLOR,
    THUMB_H,
    THUMB_W,
    YEAR_RE,
)


def _upcase_vi(text: str) -> str:
    return str(text or "").strip().upper()


def split_thumbnail_lines(text: str, title: str = "") -> Tuple[str, str]:
    """Tách chữ overlay thành 2 dòng cực lớn, ưu tiên cụm năm."""
    raw = str(text or "").strip()
    extra = str(title or "").strip()
    if not raw:
        raw = extra
    parts = [p.strip() for p in re.split(r"[\n|/]+", raw) if p.strip()]
    if len(parts) >= 2:
        return _upcase_vi(parts[0]), _upcase_vi("\n".join(parts[1:]))

    blob = "%s %s" % (raw, extra)
    year = YEAR_RE.search(blob)
    year_line = ""
    if year:
        year_line = "%s %s" % (year.group(1), year.group(2).upper().replace("NAM", "NĂM")
                               .replace("THANG", "THÁNG").replace("NGAY", "NGÀY"))
    body = YEAR_RE.sub(" ", raw).strip(" -–—,.")
    words = [w for w in re.split(r"\s+", body) if w]
    if year_line and words:
        if len(words) <= 2:
            return _upcase_vi(" ".join(words)), year_line
        return _upcase_vi(" ".join(words[:2])), _upcase_vi(" ".join(words[2:]) + " " + year_line)
    if len(words) >= 4:
        return _upcase_vi(" ".join(words[:2])), _upcase_vi(" ".join(words[2:]))
    if len(words) == 3:
        return _upcase_vi(words[0]), _upcase_vi(" ".join(words[1:]))
    if year_line:
        return _upcase_vi(" ".join(words) or extra), year_line
    return _upcase_vi(" ".join(words) or raw), ""


def overlay_lines_from_idea(title: str, idea: Optional[Dict] = None) -> Tuple[str, str]:
    idea = idea if isinstance(idea, dict) else {}
    thumbs = idea.get("thumbnails") or []
    text = ""
    if thumbs and isinstance(thumbs[0], dict):
        text = str(thumbs[0].get("text") or "").strip()
    if not text and thumbs and isinstance(thumbs[0], str):
        text = thumbs[0].strip()
    return split_thumbnail_lines(text or title, title)


def _windows_fonts() -> List[str]:
    """Ưu tiên font đậm có đủ dấu tiếng Việt (Segoe UI Black, Tahoma Bold, Arial Bold)."""
    windir = os.environ.get("WINDIR", r"C:\Windows")
    fonts = Path(windir) / "Fonts"
    names = (
        "seguibl.ttf", "tahomabd.ttf", "arialbd.ttf", "segoeuib.ttf",
        "calibrib.ttf", "verdanab.ttf", "arial.ttf", "tahoma.ttf", "ariblk.ttf",
    )
    return [str(fonts / name) for name in names if (fonts / name).is_file()]


def _font_renders_viet(path: str, size: int = 48) -> bool:
    from PIL import ImageFont
    try:
        font = ImageFont.truetype(path, size)
    except Exception:
        return False
    if not hasattr(font, "getlength"):
        return True
    try:
        return font.getlength("ĐỔ") > font.getlength("Đ") + 2 and font.getlength("ĂÂ") > 8
    except Exception:
        return False


def _load_font(size: int):
    from PIL import ImageFont
    for path in _windows_fonts():
        if not _font_renders_viet(path, size):
            continue
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _text_size(draw, text: str, font, stroke_w: int = 0) -> Tuple[float, float]:
    if hasattr(draw, "textbbox"):
        box = draw.textbbox((0, 0), text, font=font, stroke_width=stroke_w)
        return float(box[2] - box[0]), float(box[3] - box[1])
    if hasattr(font, "getbbox"):
        box = font.getbbox(text)
        return float(box[2] - box[0]), float(box[3] - box[1])
    return float(len(text) * 18), 28.0


def _cover_16x9(img, width: int, height: int):
    """Phóng vừa khung, cắt thừa lệch trái để giữ nhân vật bên phải."""
    from PIL import Image
    src_w, src_h = img.size
    if src_w <= 0 or src_h <= 0:
        return img.resize((width, height), Image.Resampling.LANCZOS)
    scale = max(width / src_w, height / src_h)
    new_w, new_h = max(width, int(src_w * scale)), max(height, int(src_h * scale))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    left = max(0, new_w - width)  # cắt bên trái để giữ nhân vật ở nửa phải
    top = max(0, (new_h - height) // 2)
    return resized.crop((left, top, left + width, top + height))


def make_backdrop_image(dest_path: str | os.PathLike,
                        style: str = "drama",
                        width: int = THUMB_W,
                        height: int = THUMB_H) -> Path:
    """Tạo ảnh nền gradient 16:9 khi người dùng chưa chọn ảnh hay video."""
    from PIL import Image, ImageDraw
    dest = Path(dest_path)
    img = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(img)
    if str(style or "").lower() == "cartoon":
        c0, c1 = (30, 34, 52), (76, 62, 48)
    else:
        c0, c1 = (16, 12, 10), (74, 50, 30)
    for x in range(width):
        t = x / max(1, width - 1)
        col = tuple(int(c0[i] + (c1[i] - c0[i]) * t) for i in range(3))
        draw.line([(x, 0), (x, height)], fill=col)
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest, format="JPEG", quality=92)
    return dest


def _left_vignette(width: int, height: int, max_alpha: int = 175, stop_ratio: float = 0.62):
    """Lớp phủ tối mượt nửa trái → trong suốt nửa phải để chữ nổi mà mặt nhân vật vẫn sáng."""
    from PIL import Image
    grad = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    stop_x = max(1, int(width * stop_ratio))
    px = grad.load()
    for x in range(stop_x):
        ratio = 1.0 - (x / stop_x)
        alpha = int(max_alpha * (ratio ** 1.35))
        for y in range(height):
            px[x, y] = (6, 6, 8, alpha)
    return grad


def _draw_outlined(draw, xy, text, font, fill, stroke_w: int,
                   stroke_fill=STROKE_COLOR, shadow_offset=(8, 8), shadow_alpha: int = 210) -> None:
    x, y = xy
    if shadow_offset:
        sx, sy = shadow_offset
        try:
            draw.text((x + sx, y + sy), text, font=font, fill=(0, 0, 0, shadow_alpha),
                      stroke_width=stroke_w, stroke_fill=(0, 0, 0, shadow_alpha))
        except TypeError:
            draw.text((x + sx, y + sy), text, font=font, fill=(0, 0, 0, shadow_alpha))
    try:
        draw.text((x, y), text, font=font, fill=fill,
                  stroke_width=stroke_w, stroke_fill=stroke_fill)
        return
    except TypeError:
        pass
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1),
                   (-1, -1), (1, -1), (-1, 1), (1, 1)):
        draw.text((x + dx * stroke_w, y + dy * stroke_w), text,
                  font=font, fill=stroke_fill)
    draw.text((x, y), text, font=font, fill=fill)


def _wrap_drama_lines(line1: str, line2: str = "") -> List[Tuple[str, bool]]:
    """Tách tối đa 4 dòng chữ (dòng 1 đỏ rực, dòng 2–4 vàng chói) giống mẫu Gốc Mít."""
    out: List[Tuple[str, bool]] = []
    l1_parts = [p.strip() for p in _upcase_vi(line1).splitlines() if p.strip()]
    for i, part in enumerate(l1_parts[:2]):
        out.append((part, i == 0))
    l2_raw = _upcase_vi(line2)
    if l2_raw:
        explicit = [p.strip() for p in l2_raw.splitlines() if p.strip()]
        if len(explicit) >= 2:
            for part in explicit[:3]:
                out.append((part, False))
        else:
            words = explicit[0].split()
            if len(words) >= 7:
                # Chia 3 dòng đều nhau (như: KÝ GIẤY BÁN ĐẤT / NHẬN NGAY / BÀI HỌC CAY ĐẮNG)
                n = len(words)
                c1 = max(2, n // 3)
                c2 = max(c1 + 2, (2 * n) // 3)
                for chunk in (words[:c1], words[c1:c2], words[c2:]):
                    if chunk:
                        out.append((" ".join(chunk), False))
            elif len(words) >= 5:
                mid = (len(words) + 1) // 2
                out.append((" ".join(words[:mid]), False))
                out.append((" ".join(words[mid:]), False))
            else:
                out.append((explicit[0], False))
    return out[:4]


def _draw_drama_thumbnail(img, line1: str, line2: str,
                          duration_badge: str = ""):
    """Phong cách 1: Kịch tính Đỏ–Vàng (Gốc Mít / Phim gia đình)."""
    from PIL import Image, ImageDraw, ImageEnhance

    enhanced = ImageEnhance.Contrast(img.convert("RGB")).enhance(1.08)
    enhanced = ImageEnhance.Sharpness(enhanced).enhance(1.10)
    rgba = enhanced.convert("RGBA")
    width, height = rgba.size
    rgba = Image.alpha_composite(rgba, _left_vignette(width, height, max_alpha=180, stop_ratio=0.64))

    rows = _wrap_drama_lines(line1, line2)
    if rows:
        layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        box_w = int(width * 0.56)
        box_h = int(height * 0.86)
        left_margin = int(width * 0.025)

        chosen = None
        for base_size in range(138, 42, -4):
            f_red = _load_font(int(base_size * 1.14))
            f_yel = _load_font(base_size)
            measured = []
            for text, is_red in rows:
                ft = f_red if is_red else f_yel
                sw = max(10, min(18, int(getattr(ft, "size", 64) * 0.14)))
                tw, th = _text_size(draw, text, ft, stroke_w=sw)
                measured.append((text, is_red, ft, sw, tw, th))
            gap = max(12, int(base_size * 0.16))
            total_h = sum(m[5] for m in measured) + gap * max(0, len(measured) - 1)
            max_w = max(m[4] for m in measured)
            if max_w <= box_w and total_h <= box_h:
                chosen = (measured, gap, total_h)
                break
        if chosen is None:
            ft = _load_font(44)
            sw = 10
            measured = [(t, r, ft, sw, *_text_size(draw, t, ft, sw)) for t, r in rows]
            gap = 12
            total_h = sum(m[5] for m in measured) + gap * max(0, len(measured) - 1)
            chosen = (measured, gap, total_h)

        measured, gap, total_h = chosen
        y = max(24, int((height - total_h) / 2) - 8)
        col_w = min(box_w, max(int(m[4]) for m in measured) + 20)
        for text, is_red, ft, sw, tw, th in measured:
            color = LINE1_COLOR if is_red else LINE2_COLOR
            x = left_margin + max(0, int((col_w - tw) / 2))
            _draw_outlined(draw, (x, y), text, ft, color, sw,
                           stroke_fill=STROKE_COLOR, shadow_offset=(8, 8), shadow_alpha=220)
            y += int(th + gap)
        rgba = Image.alpha_composite(rgba, layer)

    if str(duration_badge or "").strip():
        badge_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        bd = ImageDraw.Draw(badge_layer)
        btxt = str(duration_badge).strip()
        bf = _load_font(30)
        bbox = bd.textbbox((0, 0), btxt, font=bf)
        bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
        pad_x, pad_y = 14, 9
        rx2, ry2 = width - 22, height - 22
        rx1, ry1 = int(rx2 - bw - pad_x * 2), int(ry2 - bh - pad_y * 2)
        bd.rounded_rectangle([rx1, ry1, rx2, ry2], radius=8, fill=(10, 10, 12, 225))
        bd.text((rx1 + pad_x - bbox[0], ry1 + pad_y - bbox[1]), btxt, font=bf, fill=(255, 255, 255, 255))
        rgba = Image.alpha_composite(rgba, badge_layer)

    return rgba.convert("RGB")


def _render_gradient_sticker_text(lines: List[str], font, stroke_w: int,
                                  top_col=CARTOON_TOP_GRADIENT,
                                  bot_col=CARTOON_BOT_GRADIENT,
                                  angle: float = 4.0):
    """Vẽ chữ sticker nghiêng gradient vàng-cam + viền kép đen dày & viền trắng ngoài."""
    from PIL import Image, ImageDraw

    probe = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    pd = ImageDraw.Draw(probe)
    outer_w = stroke_w + 8
    pad = outer_w + 24
    line_gap = max(14, int(getattr(font, "size", 80) * 0.14))
    dims = [_text_size(pd, ln, font, stroke_w=outer_w) for ln in lines]
    cw = int(max(w for w, _ in dims)) + pad * 2
    ch = int(sum(h for _, h in dims) + line_gap * max(0, len(lines) - 1)) + pad * 2

    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    # 1) Bóng đen + viền trắng ngoài (hiệu ứng sticker) + viền đen dày
    y = pad
    y_positions = []
    for ln, (tw, th) in zip(lines, dims):
        y_positions.append((ln, pad, y, th))
        draw.text((pad + 8, y + 10), ln, font=font, fill=(0, 0, 0, 150),
                  stroke_width=outer_w, stroke_fill=(0, 0, 0, 150))
        draw.text((pad, y), ln, font=font, fill=(255, 255, 255, 255),
                  stroke_width=outer_w, stroke_fill=(255, 255, 255, 255))
        draw.text((pad, y), ln, font=font, fill=(0, 0, 0, 255),
                  stroke_width=stroke_w, stroke_fill=(0, 0, 0, 255))
        y += int(th + line_gap)

    # 2) Mặt nạ ruột chữ để đổ màu gradient dọc vàng -> cam
    mask = Image.new("L", (cw, ch), 0)
    md = ImageDraw.Draw(mask)
    for ln, lx, ly, _ in y_positions:
        md.text((lx, ly), ln, font=font, fill=255)

    grad = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    gpx = grad.load()
    for gy in range(ch):
        t = gy / max(1, ch - 1)
        r = int(top_col[0] + (bot_col[0] - top_col[0]) * t)
        g = int(top_col[1] + (bot_col[1] - top_col[1]) * t)
        b = int(top_col[2] + (bot_col[2] - top_col[2]) * t)
        for gx in range(cw):
            gpx[gx, gy] = (r, g, b, 255)

    grad.putalpha(mask)
    canvas = Image.alpha_composite(canvas, grad)
    if angle:
        canvas = canvas.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    return canvas


def _render_tilted_pill(text: str, font, bg_rgba, fg_rgba, border_rgba,
                        border_w: int = 5, radius: int = 24,
                        pad_x: int = 26, pad_y: int = 14, angle: float = 3.0):
    from PIL import Image, ImageDraw
    probe = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    pd = ImageDraw.Draw(probe)
    bbox = pd.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    margin = 16
    w = int(tw + pad_x * 2 + margin * 2)
    h = int(th + pad_y * 2 + margin * 2)
    card = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(card)
    box = [margin, margin, w - margin, h - margin]
    shadow_box = [b + 5 for b in box]
    d.rounded_rectangle(shadow_box, radius=radius, fill=(0, 0, 0, 120))
    d.rounded_rectangle(box, radius=radius, fill=bg_rgba, outline=border_rgba, width=border_w)
    d.text((margin + pad_x - bbox[0], margin + pad_y - bbox[1]), text, font=font, fill=fg_rgba)
    if angle:
        card = card.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    return card


def _draw_cartoon_thumbnail(img, line1: str, line2: str = "",
                            badge_text: str = "", clock_text: str = "",
                            bottom_pill: str = "", footer_text: str = ""):
    """Phong cách 2: Hoạt hình Sticker Vàng–Cam + badge đỏ + đồng hồ + thanh pill (Tiết Thứ Sáu / Canh Ba)."""
    from PIL import Image, ImageDraw

    rgba = img.convert("RGBA")
    width, height = rgba.size
    rgba = Image.alpha_composite(rgba, _left_vignette(width, height, max_alpha=95, stop_ratio=0.52))

    # 1) Badge đỏ góc trên trái (vd: LỚP CHỈ CÓ 41 NGƯỜI)
    top_y = 34
    badge_clean = _upcase_vi(badge_text)
    if badge_clean:
        bf = _load_font(34)
        pill = _render_tilted_pill(
            badge_clean, bf,
            bg_rgba=(*CARTOON_BADGE_BG, 245),
            fg_rgba=(255, 255, 255, 255),
            border_rgba=(255, 255, 255, 255),
            border_w=5, radius=22, pad_x=24, pad_y=11, angle=3.0,
        )
        rgba.alpha_composite(pill, (36, 22))
        top_y = 22 + pill.height - 6

    # 2) Badge đồng hồ góc trên phải (vd: 11:45)
    clock_clean = str(clock_text or "").strip()
    if clock_clean:
        cf = _load_font(56)
        cpill = _render_tilted_pill(
            clock_clean, cf,
            bg_rgba=(*CARTOON_CLOCK_BG, 245),
            fg_rgba=(*CARTOON_CLOCK_FG, 255),
            border_rgba=(255, 255, 255, 255),
            border_w=6, radius=22, pad_x=28, pad_y=12, angle=4.0,
        )
        rgba.alpha_composite(cpill, (max(10, width - cpill.width - 28), 16))

    # 3) Tiêu đề cực đại gradient Vàng-Cam sticker nghiêng
    title_lines = []
    for part in (_upcase_vi(line1), _upcase_vi(line2)):
        for sub in part.splitlines():
            if sub.strip():
                title_lines.append(sub.strip())
    if not title_lines:
        title_lines = ["CHUYỆN MA ĐÊM KHUYA"]
    if len(title_lines) == 1 and len(title_lines[0].split()) >= 3:
        ws = title_lines[0].split()
        mid = (len(ws) + 1) // 2
        title_lines = [" ".join(ws[:mid]), " ".join(ws[mid:])]
    title_lines = title_lines[:3]

    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    max_title_w = int(width * 0.56)
    max_title_h = int(height * 0.56)
    chosen_font = _load_font(60)
    chosen_sw = 14
    for sz in range(156, 52, -6):
        ft = _load_font(sz)
        sw = max(12, min(20, int(sz * 0.13)))
        dims = [_text_size(probe, ln, ft, stroke_w=sw + 8) for ln in title_lines]
        mw = max(w for w, _ in dims)
        th = sum(h for _, h in dims) + int(sz * 0.14) * max(0, len(title_lines) - 1)
        if mw <= max_title_w and th <= max_title_h:
            chosen_font, chosen_sw = ft, sw
            break

    sticker = _render_gradient_sticker_text(title_lines, chosen_font, chosen_sw, angle=4.5)
    sx = 22
    sy = max(top_y - 12, int((height - sticker.height) / 2) - 24)
    rgba.alpha_composite(sticker, (sx, max(0, sy)))

    # 4) Thanh pill vàng dưới trái (vd: TIẾT THỨ SÁU · TRỌN BỘ 10 PHẦN) + footer nhỏ
    bottom_clean = _upcase_vi(bottom_pill)
    footer_clean = _upcase_vi(footer_text)
    if bottom_clean:
        pf = _load_font(30)
        bpill = _render_tilted_pill(
            bottom_clean, pf,
            bg_rgba=(*CARTOON_PILL_BG, 250),
            fg_rgba=(18, 18, 22, 255),
            border_rgba=(18, 18, 22, 255),
            border_w=5, radius=24, pad_x=24, pad_y=10, angle=0.0,
        )
        by = height - bpill.height - (42 if footer_clean else 18)
        rgba.alpha_composite(bpill, (26, max(10, by)))

    if footer_clean:
        fl = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        fd = ImageDraw.Draw(fl)
        ff = _load_font(22)
        _draw_outlined(fd, (44, height - 42), footer_clean, ff,
                       fill=(255, 255, 255, 255), stroke_w=4,
                       stroke_fill=(0, 0, 0, 255), shadow_offset=(2, 2), shadow_alpha=180)
        rgba = Image.alpha_composite(rgba, fl)

    return rgba.convert("RGB")


def draw_thumbnail_overlay(src_path: str | os.PathLike,
                           dest_path: str | os.PathLike,
                           line1: str, line2: str = "",
                           width: int = THUMB_W, height: int = THUMB_H,
                           *,
                           style: str = "drama",
                           badge_text: str = "",
                           clock_text: str = "",
                           bottom_pill: str = "",
                           footer_text: str = "",
                           duration_badge: str = "") -> Path:
    """Vẽ thumbnail 16:9 theo phong cách 'drama' (Gốc Mít Đỏ-Vàng) hoặc 'cartoon' (Sticker Vàng-Cam)."""
    from PIL import Image

    src = Path(src_path)
    dest = Path(dest_path)
    with Image.open(src) as raw:
        base_img = _cover_16x9(raw.convert("RGB"), width, height)

    if str(style or "drama").strip().lower() == "cartoon":
        canvas = _draw_cartoon_thumbnail(
            base_img, line1, line2,
            badge_text=badge_text, clock_text=clock_text,
            bottom_pill=bottom_pill, footer_text=footer_text,
        )
    else:
        canvas = _draw_drama_thumbnail(
            base_img, line1, line2, duration_badge=duration_badge,
        )

    dest.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(dest, format="JPEG", quality=93)
    return dest
