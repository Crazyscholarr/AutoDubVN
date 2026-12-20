"""Bộ tải Douyin trực tiếp (không watermark, không cần cookie trình duyệt).

Trên Windows, Edge/Chrome khóa file cookie SQLite khi đang mở và dùng App-Bound
Encryption khiến ``yt-dlp --cookies-from-browser`` thường xuyên báo lỗi khóa DB
hoặc ``Fresh cookies are needed`` với Douyin.

Module này đọc trang chia sẻ công khai ``iesdouyin.com/share/video/<id>/`` với
User-Agent di động chuẩn, lấy siêu dữ liệu ``window._ROUTER_DATA`` và tải luồng
MP4 H.264 + AAC không logo (hỗ trợ chọn 1080p/720p/540p, nối tiếp ``.part`` qua
HTTP Range và proxy). Nếu một video riêng tư hoặc không có trên trang chia sẻ,
``autodub.downloader`` vẫn tự động lùi về ``yt-dlp``.
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

import requests

from .utils import active_cancel_event

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 "
    "Mobile/15E148 Safari/604.1"
)

_ROUTER_DATA_RE = re.compile(r"window\._ROUTER_DATA\s*=\s*")
_RENDER_DATA_RE = re.compile(
    r'<script[^>]+id=["\']RENDER_DATA["\'][^>]*>(.*?)</script>',
    re.I | re.S,
)
_VIDEO_ID_PATH_RE = re.compile(
    r"/(?:share/)?(?:video|note|slides)/(\d{10,})", re.I
)
_ILLEGAL_WIN_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_RATIO_PARAM_RE = re.compile(r"([?&])ratio=[^&]+", re.I)

_CHUNK_SIZE = 256 * 1024
_MIN_VIDEO_BYTES = 40 * 1024
_MAX_RESUME_RETRIES = 5


def is_douyin_url(url: str) -> bool:
    host = (urlparse(str(url or "")).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return (
        host in {"douyin.com", "iesdouyin.com", "v.douyin.com"}
        or host.endswith(".douyin.com")
        or host.endswith(".iesdouyin.com")
    )


def _check_cancelled() -> None:
    ev = active_cancel_event()
    if ev is not None and ev.is_set():
        raise InterruptedError("Đã huỷ tải video Douyin.")


def _requests_proxies(proxy: Optional[str]) -> Optional[Dict[str, str]]:
    p = str(proxy or "").strip()
    if not p:
        return None
    return {"http": p, "https": p}


def _extract_id_from_url_only(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    query = parse_qs(parsed.query or "")
    for key in ("modal_id", "vid", "item_ids", "aweme_id"):
        val = (query.get(key) or [""])[0].strip()
        if val.isdigit() and len(val) >= 10:
            return val
    m = _VIDEO_ID_PATH_RE.search(parsed.path or "")
    if m:
        return m.group(1)
    # Fallback: trailing long numeric segment on a Douyin URL
    tail = re.search(r"/(\d{15,})(?:/|$)", parsed.path or "")
    if tail:
        return tail.group(1)
    return ""


def extract_douyin_video_id(
    url: str,
    *,
    proxy: Optional[str] = None,
    follow_redirects: bool = True,
    timeout: float = 15.0,
) -> str:
    """Tách ID video Douyin từ link dài, link share hoặc link rút gọn v.douyin.com."""
    vid = _extract_id_from_url_only(url)
    if vid:
        return vid
    if not follow_redirects:
        return ""
    _check_cancelled()
    headers = {
        "User-Agent": MOBILE_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    resp = requests.get(
        str(url).strip(),
        headers=headers,
        proxies=_requests_proxies(proxy),
        allow_redirects=True,
        stream=True,
        timeout=timeout,
    )
    try:
        final_url = str(resp.url or "")
    finally:
        resp.close()
    return _extract_id_from_url_only(final_url)


def parse_router_data(html_text: str) -> Dict[str, Any]:
    """Tách JSON ``window._ROUTER_DATA`` (hoặc ``RENDER_DATA``) từ HTML trang share."""
    text = str(html_text or "")
    m = _ROUTER_DATA_RE.search(text)
    if m:
        pos = m.end()
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos < len(text) and text[pos] == "{":
            data, _ = json.JSONDecoder().raw_decode(text, pos)
            if isinstance(data, dict):
                return data
    m2 = _RENDER_DATA_RE.search(text)
    if m2:
        try:
            decoded = json.loads(unquote(m2.group(1).strip()))
            if isinstance(decoded, dict):
                return decoded
        except Exception:
            pass
    return {}


def _extract_item_from_router(data: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
    """Trả về ``(item_dict, filter_reason)`` từ JSON trang share Douyin."""
    loader = data.get("loaderData")
    if isinstance(loader, dict):
        for val in loader.values():
            if not isinstance(val, dict):
                continue
            vres = val.get("videoInfoRes")
            if isinstance(vres, dict):
                items = vres.get("item_list") or []
                if isinstance(items, list) and items and isinstance(items[0], dict):
                    return items[0], ""
                flist = vres.get("filter_list") or []
                if isinstance(flist, list) and flist and isinstance(flist[0], dict):
                    reason = str(
                        flist[0].get("notice")
                        or flist[0].get("detail_msg")
                        or flist[0].get("filter_reason")
                        or ""
                    ).strip()
                    return None, reason
    # Alternate RENDER_DATA shape
    for val in data.values():
        if isinstance(val, dict):
            detail = val.get("aweme") or val.get("aweme_detail")
            if isinstance(detail, dict):
                inner = detail.get("detail") if isinstance(detail.get("detail"), dict) else detail
                if isinstance(inner, dict) and inner.get("video"):
                    return inner, ""
    return None, ""


def _with_ratio(url: str, ratio: str) -> str:
    if _RATIO_PARAM_RE.search(url):
        return _RATIO_PARAM_RE.sub(lambda m: f"{m.group(1)}ratio={ratio}", url, count=1)
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}ratio={ratio}"


def _strip_watermark_url(url: str) -> str:
    return url.replace("/playwm/", "/play/").replace("playwm", "play")


def _quality_ratios(quality: str) -> Tuple[str, ...]:
    q = str(quality or "best").strip().lower()
    if q in ("360", "480", "540"):
        return ("540p", "720p")
    if q == "720":
        return ("720p", "540p", "1080p")
    return ("1080p", "720p", "540p")


def build_candidate_streams(
    video_obj: Dict[str, Any],
    quality: str = "best",
) -> List[Tuple[str, str, bool]]:
    """Tạo danh sách ứng viên ``(url, label, is_no_watermark)`` theo độ ưu tiên chất lượng."""
    raw_urls: List[str] = []
    ratios = _quality_ratios(quality)

    # 1. If bit_rate list is populated, inspect H.264 entries sorted by height/bitrate
    bit_rates = video_obj.get("bit_rate") or []
    if isinstance(bit_rates, list) and bit_rates:
        q = str(quality or "best").strip().lower()
        max_h = {"360": 540, "480": 576, "720": 720, "1080": 1080}.get(q, 99999)
        scored = []
        for entry in bit_rates:
            if not isinstance(entry, dict):
                continue
            pa = entry.get("play_addr") or {}
            urls = [str(u).strip() for u in (pa.get("url_list") or []) if str(u or "").strip()]
            if not urls:
                continue
            h = int(pa.get("height") or entry.get("height") or 0)
            br = int(entry.get("bit_rate") or 0)
            is_h264 = 1 if int(entry.get("is_h265") or 0) == 0 else 0
            fits = 1 if (h == 0 or h <= max_h) else 0
            scored.append((fits, is_h264, h, br, urls))
        scored.sort(reverse=True)
        for _fits, _h264, h, _br, urls in scored:
            for u in urls:
                raw_urls.append(u)

    # 2. Primary play_addr / play_addr_h264 / download_addr
    for key in ("play_addr", "play_addr_h264", "download_addr"):
        obj = video_obj.get(key)
        if isinstance(obj, dict):
            for u in obj.get("url_list") or []:
                s = str(u or "").strip()
                if s and s not in raw_urls:
                    raw_urls.append(s)

    candidates: List[Tuple[str, str, bool]] = []
    seen = set()

    def _add(url: str, label: str, no_wm: bool) -> None:
        if url and url not in seen:
            seen.add(url)
            candidates.append((url, label, no_wm))

    # Watermark-free variants across requested ratios first
    for base in raw_urls:
        clean = _strip_watermark_url(base)
        for r_label in ratios:
            _add(_with_ratio(clean, r_label), r_label.upper(), True)
        _add(clean, "AUTO", True)

    # Last resort: original URL (with watermark if no-wm endpoint fails)
    for base in raw_urls:
        _add(base, "GỐC", "playwm" not in base)

    return candidates


def safe_douyin_filename(title: str, video_id: str) -> str:
    cleaned = _ILLEGAL_WIN_RE.sub(" ", str(title or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if len(cleaned) > 80:
        cleaned = cleaned[:80].rstrip(" .")
    if not cleaned:
        cleaned = f"douyin_{video_id}"
    return f"{cleaned} [{video_id}].mp4"


def _human_bytes(value: float) -> str:
    amount = max(0.0, float(value))
    for unit in ("B", "KiB", "MiB", "GiB"):
        if amount < 1024 or unit == "GiB":
            digits = 0 if unit == "B" else 1
            return f"{amount:.{digits}f} {unit}"
        amount /= 1024.0
    return f"{amount:.1f} GiB"


def _human_eta(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "?"
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _looks_like_mp4_header(buf: bytes) -> bool:
    if len(buf) < 12:
        return False
    # ISO BMFF box header: size (4 bytes) + 'ftyp' (bytes 4..8) or 'moov'/'mdat'
    return buf[4:8] in (b"ftyp", b"moov", b"mdat", b"free", b"wide")


def _download_stream_to_file(
    stream_url: str,
    out_path: str,
    *,
    video_id: str,
    quality_label: str,
    proxy: Optional[str] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    timeout: float = 30.0,
) -> Tuple[str, int]:
    """Tải luồng MP4 với hỗ trợ nối tiếp ``.part`` qua HTTP Range."""
    proxies = _requests_proxies(proxy)
    part_path = out_path + ".part"
    if os.path.isfile(part_path):
        try:
            os.remove(part_path)
        except OSError:
            pass

    downloaded = 0
    expected_total: Optional[int] = None
    resolved_cdn_url = stream_url
    started_at = time.monotonic()
    last_emit = 0.0

    for attempt in range(1, _MAX_RESUME_RETRIES + 1):
        _check_cancelled()
        req_headers = {
            "User-Agent": MOBILE_UA,
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        if downloaded > 0:
            req_headers["Range"] = f"bytes={downloaded}-"

        try:
            resp = requests.get(
                resolved_cdn_url,
                headers=req_headers,
                proxies=proxies,
                allow_redirects=True,
                stream=True,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            if attempt >= _MAX_RESUME_RETRIES:
                raise RuntimeError(f"Lỗi kết nối CDN Douyin: {exc}") from exc
            time.sleep(min(3.0, 0.8 * attempt))
            continue

        try:
            if resp.status_code == 416 and expected_total and downloaded >= expected_total:
                break
            if resp.status_code not in (200, 206):
                raise RuntimeError(f"CDN Douyin trả HTTP {resp.status_code}")

            ct = str(resp.headers.get("Content-Type") or "").lower()
            if any(bad in ct for bad in ("text/html", "application/json", "text/plain")):
                raise RuntimeError(f"CDN Douyin trả nội dung không phải video ({ct})")

            # Keep resolved CDN URL for fast Range resumes
            if resp.url:
                resolved_cdn_url = str(resp.url)

            # Determine total length
            if resp.status_code == 206:
                cr = str(resp.headers.get("Content-Range") or "")
                m_cr = re.search(r"/(\d+)$", cr)
                if m_cr:
                    expected_total = int(m_cr.group(1))
                mode = "ab"
            else:
                # Server ignored Range and sent full file from byte 0
                downloaded = 0
                cl = resp.headers.get("Content-Length")
                if cl and str(cl).isdigit():
                    expected_total = int(cl)
                mode = "wb"

            if expected_total is not None and expected_total < _MIN_VIDEO_BYTES:
                raise RuntimeError(f"File video Douyin quá nhỏ ({expected_total} bytes)")

            with open(part_path, mode) as fh:
                first_chunk = (downloaded == 0)
                for chunk in resp.iter_content(chunk_size=_CHUNK_SIZE):
                    _check_cancelled()
                    if not chunk:
                        continue
                    if first_chunk:
                        if not _looks_like_mp4_header(chunk):
                            raise RuntimeError("Dữ liệu trả về từ CDN Douyin không phải định dạng MP4 hợp lệ.")
                        first_chunk = False
                    fh.write(chunk)
                    downloaded += len(chunk)

                    now = time.monotonic()
                    if progress_callback and (now - last_emit >= 0.4 or (expected_total and downloaded >= expected_total)):
                        last_emit = now
                        elapsed = max(0.05, now - started_at)
                        speed = downloaded / elapsed
                        pct = (min(99.0, downloaded * 100.0 / expected_total)
                               if expected_total else None)
                        eta = ((expected_total - downloaded) / speed
                               if (expected_total and speed > 0) else None)
                        amt = (_human_bytes(downloaded) + "/" + _human_bytes(expected_total)
                               if expected_total else _human_bytes(downloaded))
                        pct_txt = f"{pct:.1f}%" if pct is not None else "…"
                        progress_callback({
                            "id": video_id,
                            "format_id": quality_label,
                            "status": "downloading",
                            "percent": pct,
                            "downloaded": downloaded,
                            "total": expected_total,
                            "speed": speed,
                            "eta": eta,
                            "text": (
                                f"Tải Douyin {video_id} · {quality_label}: {pct_txt} · "
                                f"{amt} · {_human_bytes(speed)}/s · còn {_human_eta(eta)}"
                            ),
                        })

            if expected_total is None or downloaded >= expected_total:
                break
            # Short read -> retry Range from current offset
            if attempt >= _MAX_RESUME_RETRIES:
                raise RuntimeError(
                    f"Tải Douyin chưa đủ dung lượng ({downloaded}/{expected_total} bytes)."
                )
            time.sleep(min(2.5, 0.7 * attempt))
        except InterruptedError:
            raise
        except requests.RequestException as exc:
            if attempt >= _MAX_RESUME_RETRIES:
                raise RuntimeError(f"Đứt kết nối khi tải Douyin: {exc}") from exc
            time.sleep(min(3.0, 0.8 * attempt))
        finally:
            resp.close()

    if not os.path.isfile(part_path) or os.path.getsize(part_path) < _MIN_VIDEO_BYTES:
        if os.path.isfile(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
        raise RuntimeError("File Douyin tải về không hợp lệ hoặc quá nhỏ.")

    os.replace(part_path, out_path)
    return out_path, os.path.getsize(out_path)


def fetch_douyin_video_info(
    url: str,
    *,
    proxy: Optional[str] = None,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    """Lấy thông tin video Douyin công khai từ trang chia sẻ di động."""
    video_id = extract_douyin_video_id(url, proxy=proxy, follow_redirects=True, timeout=timeout)
    if not video_id:
        raise RuntimeError("Không nhận diện được ID video từ link Douyin.")

    _check_cancelled()
    share_url = f"https://www.iesdouyin.com/share/video/{video_id}/"
    headers = {
        "User-Agent": MOBILE_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    resp = requests.get(
        share_url,
        headers=headers,
        proxies=_requests_proxies(proxy),
        allow_redirects=True,
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Trang chia sẻ Douyin trả HTTP {resp.status_code}.")

    router_data = parse_router_data(resp.text)
    if not router_data:
        raise RuntimeError("Không đọc được dữ liệu video trên trang chia sẻ Douyin.")

    item, filter_reason = _extract_item_from_router(router_data)
    if not item:
        msg = f"Douyin không trả thông tin video ({filter_reason})" if filter_reason else (
            "Video Douyin có thể ở chế độ riêng tư, đã xoá hoặc yêu cầu đăng nhập."
        )
        raise RuntimeError(msg)

    video_obj = item.get("video") if isinstance(item.get("video"), dict) else {}
    has_play = bool(
        (video_obj.get("play_addr") or {}).get("url_list")
        or (video_obj.get("bit_rate") or [])
    )
    if not has_play:
        if item.get("images"):
            raise RuntimeError("Link Douyin này là bài đăng ảnh (photo/slides), không phải video MP4.")
        raise RuntimeError("Không tìm thấy luồng phát video MP4 trong dữ liệu Douyin.")

    title = str(item.get("desc") or "").strip()
    return {
        "id": video_id,
        "title": title,
        "video": video_obj,
        "share_url": share_url,
    }


def download_douyin(
    url: str,
    out_dir: str,
    *,
    quality: str = "best",
    concurrent_fragments: int = 8,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    proxy: Optional[str] = None,
) -> Tuple[str, str, str]:
    """Tải 1 video Douyin công khai không logo, trả về ``(path, quality_label, kind)``."""
    _ = concurrent_fragments  # single-stream Range is already ~6 MiB/s with zero CDN throttle
    os.makedirs(out_dir, exist_ok=True)
    info = fetch_douyin_video_info(url, proxy=proxy)
    video_id = info["id"]
    candidates = build_candidate_streams(info["video"], quality=quality)
    if not candidates:
        raise RuntimeError("Không có URL phát nào cho video Douyin này.")

    out_path = os.path.join(out_dir, safe_douyin_filename(info["title"], video_id))
    last_error: Optional[Exception] = None
    for stream_url, q_label, no_wm in candidates:
        _check_cancelled()
        try:
            saved_path, _nbytes = _download_stream_to_file(
                stream_url,
                out_path,
                video_id=video_id,
                quality_label=q_label,
                proxy=proxy,
                progress_callback=progress_callback,
            )
            kind = "không logo" if no_wm else "bản gốc"
            return saved_path, q_label, kind
        except InterruptedError:
            raise
        except Exception as exc:
            last_error = exc
            continue

    raise RuntimeError(f"Không tải được luồng video Douyin nào: {last_error}")
