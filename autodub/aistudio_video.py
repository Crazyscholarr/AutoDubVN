"""Google AI Studio (aistudio.google.com) Video AI generator using Gemini Omni 1.2 Flash.

Generates sequential 3–15s HD/FHD AI video clips directly inside Google AI Studio's
Video Playground (``model=gemini-omni-1.2-flash``) from either:
- ``text_to_video``: narration-synced scene prompts following 100% of the story script.
- ``image_to_video``: uploading existing illustration images into the prompt composer
  and animating each scene.

Uses the same resumable ``output/story_videos/<slug>/manifest.json`` format as
``autodub.flow_video`` so progress is checkpointed after every clip, interrupted
runs resume cleanly, and ``slideshow.py`` locks each clip to its exact narration slot.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .flow_web import FlowProfileBusy, _browser_candidates, find_login_browser, flow_settings, parse_account_label
from .utils import log

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AISTUDIO_MODEL = "gemini-omni-1.2-flash"
AISTUDIO_URL = f"https://aistudio.google.com/prompts/new_chat?model={AISTUDIO_MODEL}"
DEFAULT_AISTUDIO_PROFILE = "browser_profile_aistudio"
_STATUS_FILE = ".autodub_aistudio_account.json"

ALLOWED_DURATIONS = (5, 8, 10, 12, 15)
ALLOWED_RESOLUTIONS = ("360p", "720p", "1080p")

_TIER_RE = re.compile(r"\b(ULTRA|PRO|FREE)\b", re.IGNORECASE)
_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})")


class AistudioProfileBusy(FlowProfileBusy):
    """The AI Studio profile is open in another browser window."""


class AistudioDriveRequiredError(RuntimeError):
    """AI Studio blocked video generation because Google Drive saving is not enabled."""


class AistudioQuotaError(RuntimeError):
    """AI Studio reported a quota / rate limit / billing block."""


def normalize_clip_duration(value: Any, default: int = 10) -> int:
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(3, min(15, n))


def normalize_resolution(value: Any, default: str = "720p") -> str:
    raw = str(value or default).strip().lower()
    if raw in ("360p", "720p", "1080p"):
        return raw
    return default


def aistudio_settings(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    section = (cfg or {}).get("aistudio") if isinstance((cfg or {}).get("aistudio"), dict) else {}
    raw = str(section.get("browser_profile") or DEFAULT_AISTUDIO_PROFILE).strip()
    profile = Path(raw).expanduser()
    if not profile.is_absolute():
        profile = PROJECT_ROOT / profile
    kinds = [kind for path, kind in _browser_candidates() if path and Path(path).is_file()]
    default_channel = "msedge" if "msedge" in kinds else (kinds[0] if kinds else "msedge")
    model = str(section.get("model") or AISTUDIO_MODEL).strip() or AISTUDIO_MODEL
    default_url = f"https://aistudio.google.com/prompts/new_chat?model={model}"
    return {
        "profile_dir": str(profile.resolve()),
        "channel": str(section.get("browser_channel") or default_channel).strip(),
        "url": str(section.get("url") or default_url).strip(),
        "model": model,
    }


def _status_path(profile_dir: str) -> Path:
    return Path(profile_dir) / _STATUS_FILE


def _save_status(profile_dir: str, data: Dict[str, Any]) -> Dict[str, Any]:
    path = _status_path(profile_dir)
    payload = {
        "logged_in": bool(data.get("logged_in")),
        "email": str(data.get("email") or ""),
        "name": str(data.get("name") or ""),
        "tier": str(data.get("tier") or ""),
        "drive_warning": str(data.get("drive_warning") or ""),
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return payload


def _profile_has_files(profile: Path) -> bool:
    try:
        return profile.is_dir() and any(profile.iterdir())
    except OSError:
        return False


def resolve_active_aistudio_profile(cfg: Optional[Dict[str, Any]] = None) -> Tuple[str, str, bool]:
    """Return ``(profile_dir, channel, is_fallback_flow_profile)``.

    Prefers dedicated ``browser_profile_aistudio``; falls back to
    ``browser_profile_flow`` only when the dedicated profile does not exist yet
    and Flow already has a signed-in Google session.
    """
    ai_s = aistudio_settings(cfg)
    ai_dir = Path(ai_s["profile_dir"])
    if _profile_has_files(ai_dir):
        return ai_s["profile_dir"], ai_s["channel"], False
    fl_s = flow_settings(cfg)
    fl_dir = Path(fl_s["profile_dir"])
    if _profile_has_files(fl_dir):
        return fl_s["profile_dir"], fl_s["channel"] or ai_s["channel"], True
    return ai_s["profile_dir"], ai_s["channel"], False


def aistudio_account_status(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Cheap status for the UI: profile present + last verified account info."""
    settings = aistudio_settings(cfg)
    profile = Path(settings["profile_dir"])
    exists = _profile_has_files(profile)
    status: Dict[str, Any] = {
        "profile": str(profile),
        "profile_name": profile.name,
        "profile_exists": exists,
        "model": settings["model"],
        "url": settings["url"],
        "logged_in": None,
        "email": "",
        "name": "",
        "tier": "",
        "drive_warning": "",
        "checked_at": "",
        "using_flow_fallback": False,
    }
    try:
        saved = json.loads(_status_path(str(profile)).read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            for k in ("logged_in", "email", "name", "tier", "drive_warning", "checked_at"):
                if k in saved:
                    status[k] = saved[k]
    except (OSError, ValueError):
        pass
    if not exists:
        fl_s = flow_settings(cfg)
        if _profile_has_files(Path(fl_s["profile_dir"])):
            status["using_flow_fallback"] = True
    return status


def launch_aistudio_login(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Open Edge/Chrome on the dedicated AI Studio profile for manual sign-in."""
    settings = aistudio_settings(cfg)
    exe, kind = "", ""
    for path, cand in _browser_candidates():
        if path and Path(path).is_file() and cand == settings["channel"]:
            exe, kind = path, cand
            break
    if not exe:
        exe, kind = find_login_browser()
    if not exe:
        return {"error": "Không thấy Microsoft Edge hoặc Google Chrome trên máy."}
    profile = Path(settings["profile_dir"])
    profile.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.Popen(
            [
                exe,
                "--user-data-dir=" + str(profile),
                "--start-maximized",
                "--new-window",
                settings["url"],
            ],
            close_fds=True,
        )
    except Exception as exc:
        return {"error": "Không mở được %s: %s" % (kind or "trình duyệt", str(exc)[:160])}
    return {"ok": True, "browser": kind, "profile": str(profile), "url": settings["url"]}


def reset_aistudio_profile(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Sign out of AI Studio inside AutoDubVN by deleting its dedicated profile."""
    profile = Path(aistudio_settings(cfg)["profile_dir"])
    if not profile.exists():
        return {"ok": True}
    try:
        shutil.rmtree(profile)
    except OSError as exc:
        raise AistudioProfileBusy(
            "Không xoá được hồ sơ AI Studio vì cửa sổ trình duyệt vẫn đang mở. "
            "Hãy đóng hết cửa sổ AI Studio rồi thử lại."
        ) from exc
    return {"ok": True}


def parse_aistudio_account(aria_label: str, button_text: str = "") -> Dict[str, str]:
    """Extract name, email, and tier (ULTRA/PRO) from AI Studio's account button."""
    info = parse_account_label(aria_label)
    email = info.get("email", "")
    name = info.get("name", "")
    if not email:
        m = _EMAIL_RE.search(f"{aria_label or ''} {button_text or ''}")
        if m:
            email = m.group(1)
    tier_m = _TIER_RE.search(f"{button_text or ''} {aria_label or ''}")
    tier = tier_m.group(1).upper() if tier_m else ""
    if not email:
        return {}
    return {"name": name, "email": email, "tier": tier}


def _dismiss_informational_onboarding(page, target_url: str, *, max_ticks: int = 8) -> None:
    """Pass AI Studio's welcome splash ('Get started' / 'Skip') without granting new OAuth scopes."""
    for _ in range(max_ticks):
        cur = page.url or ""
        if "accounts.google.com" in cur:
            return
        if "/onboarding" not in cur:
            break
        clicked = page.evaluate(
            """() => {
                const btns = Array.from(document.querySelectorAll('button'));
                for (const b of btns) {
                    if (b.offsetParent === null || b.disabled) continue;
                    const t = (b.innerText || '').trim().replace(/\\s+/g, ' ');
                    if (t === 'Skip' || t === 'Get started arrow_forward' || t === 'Get started') {
                        b.click();
                        return t;
                    }
                }
                return '';
            }"""
        )
        if not clicked:
            # Stop if the page requires Terms acknowledgement checkbox (let user accept manually)
            break
        time.sleep(2.0)

    if "accounts.google.com" not in (page.url or "") and "/onboarding" not in (page.url or ""):
        if AISTUDIO_MODEL not in (page.url or "") and "prompts/new_chat" not in (page.url or ""):
            page.goto(target_url, wait_until="domcontentloaded", timeout=35_000)
            time.sleep(3.0)


def check_aistudio_account(
    cfg: Optional[Dict[str, Any]] = None,
    timeout: float = 45.0,
    logger: Optional[Callable] = None,
) -> Dict[str, Any]:
    """Inspect Google AI Studio headless on the dedicated profile and save status."""
    logger = logger or (lambda *_a: None)
    settings = aistudio_settings(cfg)
    profile = Path(settings["profile_dir"])
    if not _profile_has_files(profile):
        return _save_status(
            str(profile),
            {"logged_in": False, "email": "", "name": "", "tier": "", "drive_warning": ""},
        )
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise RuntimeError("Chưa cài Playwright; hãy chạy install.bat.") from exc

    result: Dict[str, Any] = {
        "logged_in": False,
        "email": "",
        "name": "",
        "tier": "",
        "drive_warning": "",
    }
    with sync_playwright() as pw:
        try:
            context = pw.chromium.launch_persistent_context(
                str(profile),
                channel=settings["channel"] or None,
                headless=True,
                locale="en-US",
                viewport={"width": 1440, "height": 900},
            )
        except Exception as exc:
            txt = str(exc).lower()
            if "user data directory is already in use" in txt or "exitcode=21" in txt:
                raise AistudioProfileBusy(
                    "Hồ sơ Google AI Studio đang mở ở cửa sổ trình duyệt khác. "
                    "Đóng hết cửa sổ đó rồi kiểm tra lại."
                ) from exc
            raise
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(settings["url"], wait_until="domcontentloaded", timeout=timeout * 1000)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                cur = page.url or ""
                if "accounts.google.com" in cur:
                    break
                if "/onboarding" in cur:
                    _dismiss_informational_onboarding(page, settings["url"], max_ticks=3)
                    if "/onboarding" in (page.url or ""):
                        result["drive_warning"] = (
                            "Cần hoàn tất màn hình chào mừng lần đầu trên Google AI Studio (bấm Mở cửa sổ đăng nhập AI Studio)."
                        )
                        break
                acct_data = page.evaluate(
                    """() => {
                        const b = document.querySelector('button[aria-label*="Google Account"], button[aria-label*="@"]');
                        return {
                            aria: b ? (b.getAttribute('aria-label') || '') : '',
                            txt: b ? (b.innerText || '').trim().replace(/\\s+/g, ' ') : '',
                            hasPromptBox: !!document.querySelector('textarea[aria-label="Enter a prompt"], textarea')
                        };
                    }"""
                )
                parsed = parse_aistudio_account(acct_data.get("aria", ""), acct_data.get("txt", ""))
                if parsed:
                    result.update(parsed, logged_in=True)
                    break
                time.sleep(1.5)
        finally:
            context.close()
    saved = _save_status(str(profile), result)
    logger(
        "AI Studio: %s"
        % (
            f"đã đăng nhập {saved['email']}" + (f" ({saved['tier']})" if saved["tier"] else "")
            if saved["logged_in"]
            else "chưa đăng nhập"
        ),
        "ok" if saved["logged_in"] else "warn",
    )
    return saved


def detect_aistudio_blocker(dialogs: List[str], alerts: List[str], body_tail: str = "") -> Tuple[str, str]:
    """Classify blocking dialogs/alerts on Google AI Studio.

    Returns ``(kind, Vietnamese message)`` where ``kind`` is ``""``, ``"drive"``,
    ``"quota"``, or ``"error"``.
    """
    joined_dialogs = " ".join(str(x or "") for x in (dialogs or [])).strip()
    joined_alerts = " ".join(str(x or "") for x in (alerts or [])).strip()
    low_d = joined_dialogs.lower()
    low_a = joined_alerts.lower()
    low_all = f"{low_d} {low_a} {str(body_tail or '').lower()}"

    if "temporary chat is not supported" in low_d or "enable google drive" in low_d:
        return (
            "drive",
            "Google AI Studio yêu cầu bật lưu Google Drive để tạo Video. "
            "Hãy vào Cài đặt → Video AI → bấm 'Mở cửa sổ đăng nhập AI Studio', "
            "bấm 'Enable Google Drive' (hoặc đăng nhập tài khoản Google AI Ultra của bạn), "
            "rồi đóng trình duyệt và bấm Tiếp tục.",
        )

    quota_tokens = (
        "quota",
        "rate limit",
        "resource_exhausted",
        "too many requests",
        "daily limit",
        "exceeded your current",
        "billing",
        "insufficient",
    )
    for tok in quota_tokens:
        if tok in low_d or tok in low_a:
            snippet = (joined_dialogs or joined_alerts)[:180]
            return (
                "quota",
                f"Google AI Studio báo hết hạn mức / giới hạn tốc độ ({snippet}). "
                "Các clip đã tạo xong vẫn được giữ nguyên để tiếp tục sau.",
            )

    if any(tok in low_a for tok in ("safety", "blocked", "violat", "cannot generate", "failed to generate")):
        return ("error", f"AI Studio từ chối cảnh này: {joined_alerts[:180]}")

    if any(tok in low_all for tok in ("something went wrong", "an internal error has occurred", "failed to run")):
        return ("error", f"AI Studio báo lỗi tạm thời: {(joined_alerts or joined_dialogs)[:160]}")

    return ("", "")


def _apply_run_settings(
    page,
    *,
    aspect: str = "16:9",
    duration: int = 10,
    resolution: str = "720p",
    logger: Optional[Callable] = None,
) -> None:
    """Set Aspect ratio, Video duration (3–15s), and Resolution in AI Studio Run settings."""
    logger = logger or (lambda *_a: None)
    want_aspect = "9:16" if str(aspect or "") == "9:16" else "16:9"
    want_dur = normalize_clip_duration(duration, default=10)
    want_res = normalize_resolution(resolution, default="720p")

    # Open Run settings drawer if collapsed on narrow screens
    try:
        open_btn = page.locator("button[aria-label*='Open run settings' i]")
        if open_btn.count() > 0 and open_btn.first.is_visible():
            open_btn.first.click(timeout=2500)
            time.sleep(0.5)
    except Exception:
        pass

    def _pick_mat_select(aria_label: str, target_text: str) -> bool:
        try:
            sel = page.locator(f"mat-select[aria-label='{aria_label}']")
            if sel.count() == 0 or not sel.first.is_visible():
                return False
            cur_txt = " ".join((sel.first.inner_text() or "").split()).lower()
            if cur_txt == target_text.lower():
                return True
            sel.first.click(timeout=3000)
            time.sleep(0.45)
            opts = page.locator("mat-option")
            for i in range(opts.count()):
                opt = opts.nth(i)
                txt = " ".join((opt.inner_text() or "").split()).strip()
                if txt.lower() == target_text.lower():
                    opt.click(timeout=3000)
                    time.sleep(0.35)
                    return True
            page.keyboard.press("Escape")
        except Exception:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
        return False

    _pick_mat_select("Aspect ratio", want_aspect)
    _pick_mat_select("Video Resolution", want_res)

    # Set duration via the numeric text box (more reliable than range drag)
    try:
        dur_box = page.locator("input[type='text'][aria-label='Video duration in seconds'], input[type='number'][aria-label='Video duration in seconds']")
        if dur_box.count() > 0 and dur_box.first.is_visible():
            cur_val = str(dur_box.first.input_value() or "").strip()
            if cur_val != str(want_dur):
                dur_box.first.click(timeout=2500)
                dur_box.first.fill(str(want_dur), timeout=2500)
                dur_box.first.press("Enter")
                time.sleep(0.3)
        else:
            page.evaluate(
                """(val) => {
                    const el = document.querySelector('input[type="range"][aria-label*="duration" i]');
                    if (!el) return;
                    el.value = String(val);
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                }""",
                want_dur,
            )
    except Exception:
        pass


def _snapshot_video_srcs(page) -> Set[str]:
    try:
        urls = page.evaluate(
            """() => {
                const out = [];
                document.querySelectorAll('video').forEach(v => {
                    const s = v.src || v.currentSrc || '';
                    if (s) out.push(s);
                    v.querySelectorAll('source').forEach(src => {
                        if (src.src) out.push(src.src);
                    });
                });
                return out;
            }"""
        )
        return {str(u) for u in (urls or []) if str(u or "").strip()}
    except Exception:
        return set()


def _upload_reference_image(page, image_path: str) -> None:
    """Attach a local illustration image via AI Studio's hidden file input."""
    abs_img = os.path.abspath(str(image_path or "").strip())
    if not abs_img or not os.path.isfile(abs_img):
        raise FileNotFoundError(f"Không tìm thấy ảnh nguồn: {image_path}")
    file_inp = page.locator("input[type='file']")
    if file_inp.count() == 0:
        # Click the '+' attach button to mount the file input if lazy-loaded
        add_btn = page.locator("button[aria-label*='Insert images' i], button[aria-label*='Add' i]")
        if add_btn.count() > 0 and add_btn.first.is_visible():
            add_btn.first.click(timeout=3000)
            time.sleep(0.6)
    if file_inp.count() == 0:
        raise RuntimeError("Không tìm thấy ô tải ảnh lên trên Google AI Studio.")
    file_inp.first.set_input_files(abs_img)
    # Wait briefly for preview thumbnail / upload processing
    time.sleep(2.5)


def _save_video_from_page(
    page,
    target_path: Path,
    video_src: str,
    captured_buffers: List[bytes],
    is_valid_fn: Callable[[str], bool],
) -> bool:
    """3-layer MP4 download: Download button -> in-page fetch(videoSrc) -> intercepted response."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_suffix(".mp4.part")

    # Layer 1: Click visible Download button on the generated video card
    dl_selectors = (
        "button[aria-label*='Download' i]",
        "button[mattooltip*='Download' i]",
        "a[download]",
        "button:has(mat-icon:text-is('download'))",
    )
    for sel in dl_selectors:
        loc = page.locator(sel)
        cnt = loc.count()
        if cnt <= 0:
            continue
        for idx in range(cnt - 1, -1, -1):
            btn = loc.nth(idx)
            try:
                if not btn.is_visible() or btn.is_disabled():
                    continue
                with page.expect_download(timeout=25_000) as dl_info:
                    btn.click(timeout=5_000)
                dl_info.value.save_as(str(tmp_path))
                if is_valid_fn(str(tmp_path)):
                    os.replace(tmp_path, target_path)
                    return True
            except Exception:
                continue

    # Layer 2: Fetch blob:/https: video src directly inside browser context
    if video_src:
        try:
            b64 = page.evaluate(
                """async (url) => {
                    const r = await fetch(url);
                    if (!r.ok) return '';
                    const buf = await r.arrayBuffer();
                    const bytes = new Uint8Array(buf);
                    if (bytes.length < 40000) return '';
                    let bin = '';
                    const chunk = 0x8000;
                    for (let i = 0; i < bytes.length; i += chunk) {
                        bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
                    }
                    return btoa(bin);
                }""",
                video_src,
            )
            if b64:
                tmp_path.write_bytes(base64.b64decode(b64))
                if is_valid_fn(str(tmp_path)):
                    os.replace(tmp_path, target_path)
                    return True
        except Exception:
            pass

    # Layer 3: Network-intercepted video/mp4 or video/webm bytes
    for buf in reversed(captured_buffers):
        if len(buf) >= 40_000:
            try:
                tmp_path.write_bytes(buf)
                if is_valid_fn(str(tmp_path)):
                    os.replace(tmp_path, target_path)
                    return True
            except Exception:
                continue

    try:
        if tmp_path.exists():
            tmp_path.unlink()
    except OSError:
        pass
    return False


def generate_videos_aistudio(
    manifest_path: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    timeout: float = 210.0,
    request_gap: float = 2.0,
    logger: Optional[Callable] = None,
    progress: Optional[Callable[[int, int, str], None]] = None,
    cancel_event: Any = None,
) -> Dict[str, Any]:
    """Run all pending scenes in ``manifest_path`` through Google AI Studio (gemini-omni-1.2-flash)."""
    from . import flow_video

    logger = logger or log
    manifest = flow_video.load_flow_pack(manifest_path)
    scenes = list(manifest.get("scenes") or [])
    total = len(scenes)
    if total == 0:
        raise RuntimeError("Gói Video AI không có cảnh nào để tạo.")

    pending = [s for s in scenes if s.get("status") != "done"]
    if not pending:
        logger(f"Google AI Studio: đã đủ {total}/{total} clip Video AI.", "ok")
        return manifest

    settings = aistudio_settings(cfg)
    profile_dir, channel, used_fallback = resolve_active_aistudio_profile(cfg)
    if not _profile_has_files(Path(profile_dir)):
        raise RuntimeError(
            "Chưa đăng nhập tài khoản Google AI Studio. Hãy mở Cài đặt → Video AI → "
            "bấm 'Mở cửa sổ đăng nhập AI Studio' để đăng nhập tài khoản Google AI Ultra/Pro."
        )

    mode = str(manifest.get("mode") or "text_to_video")
    aspect = "9:16" if str(manifest.get("aspect") or "") == "9:16" else "16:9"
    resolution = normalize_resolution(manifest.get("resolution") or "720p")
    clip_duration = normalize_clip_duration(manifest.get("clip_duration") or 10)
    ai_cfg = (cfg or {}).get("aistudio") if isinstance((cfg or {}).get("aistudio"), dict) else {}
    headless = bool(ai_cfg.get("headless", True))

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise RuntimeError("Chưa cài Playwright; hãy chạy install.bat.") from exc

    folder = Path(str(manifest["folder"]))
    target_url = settings["url"]
    mode_label = "Ảnh → Video" if mode == "image_to_video" else "Kịch bản → Video"
    logger(
        f"Google AI Studio ({settings['model']} · {mode_label}): tạo {len(pending)}/{total} cảnh "
        f"({clip_duration}s/clip, {aspect}, {resolution})"
        + (" [chưa có hồ sơ AI Studio riêng — đang mượn tạm hồ sơ Flow]" if used_fallback else "")
        + "…",
        "step",
    )

    with sync_playwright() as pw:
        try:
            context = pw.chromium.launch_persistent_context(
                str(profile_dir),
                channel=channel or None,
                headless=headless,
                locale="en-US",
                viewport={"width": 1440, "height": 900},
                accept_downloads=True,
            )
        except Exception as exc:
            txt = str(exc).lower()
            if "user data directory is already in use" in txt or "exitcode=21" in txt:
                raise AistudioProfileBusy(
                    "Hồ sơ Google AI Studio đang mở ở cửa sổ trình duyệt khác. "
                    "Hãy đóng hết cửa sổ đó rồi chạy lại."
                ) from exc
            raise

        consecutive_failures = 0
        logged_active_account = False
        active_account_label = ""
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(12_000)
            captured_buffers: List[bytes] = []

            def _on_response(resp):
                try:
                    ct = str(resp.headers.get("content-type") or "").lower()
                    if resp.status == 200 and ("video/mp4" in ct or "video/webm" in ct):
                        body = resp.body()
                        if body and len(body) >= 40_000:
                            captured_buffers.append(body)
                except Exception:
                    pass

            page.on("response", _on_response)

            for scene in scenes:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("Đã huỷ tạo Video AI Google AI Studio.")
                if scene.get("status") == "done":
                    continue

                idx = int(scene.get("index") or 1)
                if progress:
                    progress(
                        int(manifest.get("ready_count") or 0),
                        total,
                        f"AI Studio ({settings['model']}): đang tạo cảnh {idx}/{total} ({clip_duration}s, {resolution})…",
                    )
                logger(f"Đang tạo Video AI cảnh {idx}/{total} trên Google AI Studio ({settings['model']})…", "step")

                captured_buffers.clear()
                try:
                    # Fresh chat per scene avoids context buildup & guarantees clean output
                    page.goto(target_url, wait_until="domcontentloaded", timeout=40_000)
                    time.sleep(3.5)

                    if "accounts.google.com" in (page.url or ""):
                        raise RuntimeError(
                            "Phiên đăng nhập Google AI Studio đã hết hạn. "
                            "Mở Cài đặt → Video AI → đăng nhập lại Google AI Studio."
                        )

                    if "/onboarding" in (page.url or ""):
                        _dismiss_informational_onboarding(page, target_url)
                        if "/onboarding" in (page.url or ""):
                            raise RuntimeError(
                                "Google AI Studio đang chờ hoàn tất màn hình chào mừng lần đầu. "
                                "Hãy mở Cài đặt → Video AI → bấm 'Mở cửa sổ đăng nhập AI Studio', "
                                "hoàn tất bước chào mừng, rồi đóng cửa sổ và chạy lại."
                            )

                    # Wait for prompt textarea
                    ta = page.locator("textarea[aria-label='Enter a prompt'], textarea[placeholder*='prompt' i], textarea").first
                    ta.wait_for(state="visible", timeout=25_000)

                    if not logged_active_account:
                        logged_active_account = True
                        try:
                            acct_raw = page.evaluate(
                                """() => {
                                    const b = document.querySelector('button[aria-label*="Google Account"], button[aria-label*="@"]');
                                    return {
                                        aria: b ? (b.getAttribute('aria-label') || '') : '',
                                        txt: b ? (b.innerText || '').trim().replace(/\\s+/g, ' ') : ''
                                    };
                                }"""
                            )
                            acct_info = parse_aistudio_account(
                                (acct_raw or {}).get("aria", ""),
                                (acct_raw or {}).get("txt", ""),
                            )
                            if acct_info.get("email"):
                                tier_s = f" [{acct_info['tier']}]" if acct_info.get("tier") else ""
                                active_account_label = f"{acct_info['email']}{tier_s}"
                                logger(
                                    f"Google AI Studio đang dùng tài khoản: {active_account_label}"
                                    + (" (mượn từ hồ sơ Flow)" if used_fallback else ""),
                                    "info",
                                )
                        except Exception:
                            pass

                    # Apply Run settings (aspect, duration, resolution)
                    _apply_run_settings(
                        page,
                        aspect=aspect,
                        duration=clip_duration,
                        resolution=resolution,
                        logger=logger,
                    )

                    # Upload start frame if image_to_video
                    if mode == "image_to_video" and scene.get("image_path"):
                        _upload_reference_image(page, str(scene["image_path"]))

                    # Snapshot existing video srcs before submitting (ignores empty starter cards)
                    before_srcs = _snapshot_video_srcs(page)

                    # Fill prompt & click Run
                    prompt_text = str(scene.get("prompt") or "").strip()
                    ta.click(timeout=5_000)
                    ta.fill(prompt_text, timeout=6_000)
                    time.sleep(0.5)

                    clicked_run = page.evaluate(
                        """() => {
                            const btns = Array.from(document.querySelectorAll('button'));
                            for (const b of btns) {
                                if (b.offsetParent === null || b.disabled) continue;
                                const t = (b.innerText || '').trim().replace(/\\s+/g, ' ');
                                const a = b.getAttribute('aria-label') || '';
                                if (/^Run\\b/i.test(t) || /^Run$/i.test(a)) {
                                    b.click();
                                    return true;
                                }
                            }
                            return false;
                        }"""
                    )
                    if not clicked_run:
                        ta.press("Control+Enter")

                    # Poll for completion
                    t0 = time.monotonic()
                    new_video_src = ""
                    while time.monotonic() - t0 < float(timeout):
                        if cancel_event is not None and cancel_event.is_set():
                            raise InterruptedError("Đã huỷ tạo Video AI Google AI Studio.")
                        time.sleep(2.5)

                        st = page.evaluate(
                            """() => {
                                const vids = Array.from(document.querySelectorAll('video')).map(v => ({
                                    src: v.src || v.currentSrc || '',
                                    sources: Array.from(v.querySelectorAll('source')).map(s => s.src).filter(Boolean),
                                    vw: v.videoWidth || 0,
                                    vh: v.videoHeight || 0,
                                    readyState: v.readyState || 0
                                })).filter(v => v.src || v.sources.length > 0);
                                const dialogs = Array.from(document.querySelectorAll('mat-dialog-container, [role="dialog"]'))
                                    .filter(d => d.offsetParent !== null)
                                    .map(d => (d.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 260));
                                const alerts = Array.from(document.querySelectorAll('[role="alert"], .mat-mdc-snack-bar-label, .error-message'))
                                    .filter(e => e.offsetParent !== null)
                                    .map(e => (e.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 220))
                                    .filter(Boolean);
                                const running = Array.from(document.querySelectorAll('button')).some(b => {
                                    if (b.offsetParent === null) return false;
                                    if (b.closest('mat-dialog-container, [role="dialog"]')) return false;
                                    const t = ((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || '')).toLowerCase();
                                    return /\\bstop\\b/.test(t);
                                });
                                return { vids, dialogs, alerts, running };
                            }"""
                        )

                        kind, msg = detect_aistudio_blocker(st.get("dialogs") or [], st.get("alerts") or [])
                        if kind == "drive":
                            if active_account_label or used_fallback:
                                who = active_account_label or "tài khoản trong hồ sơ Flow"
                                extra = (
                                    f" (hiện đang mở bằng {who}"
                                    + (" vì bạn chưa đăng nhập hồ sơ AI Studio riêng" if used_fallback else "")
                                    + ")"
                                )
                                msg = msg.replace(
                                    "để tạo Video.",
                                    f"để tạo Video{extra}.",
                                    1,
                                )
                            raise AistudioDriveRequiredError(msg)
                        if kind == "quota":
                            raise AistudioQuotaError(msg)
                        if kind == "error":
                            raise RuntimeError(msg)

                        # Check for a NEW rendered <video>
                        for v in st.get("vids") or []:
                            cand = str(v.get("src") or (v.get("sources") or [""])[0] or "").strip()
                            if cand and cand not in before_srcs:
                                new_video_src = cand
                                break
                        if (new_video_src or captured_buffers) and not st.get("running"):
                            # Small grace pause so download button finishes rendering
                            time.sleep(1.5)
                            break

                    if not new_video_src and not captured_buffers:
                        raise TimeoutError(
                            f"Quá {int(timeout)}s chưa thấy video hoàn tất cho cảnh {idx}/{total}."
                        )

                    target_mp4 = folder / f"scene_{idx:03d}.mp4"
                    saved_ok = _save_video_from_page(
                        page,
                        target_mp4,
                        new_video_src,
                        captured_buffers,
                        flow_video.is_valid_video_file,
                    )
                    if not saved_ok:
                        raise RuntimeError(f"Video cảnh {idx}/{total} đã tạo xong nhưng không tải được file MP4 hợp lệ.")

                    scene["video_path"] = str(target_mp4.resolve())
                    scene["video_url"] = new_video_src[:400]
                    scene["status"] = "done"
                    scene["error"] = ""
                    manifest["engine"] = "aistudio"
                    manifest["model"] = settings["model"]
                    manifest["project_url"] = str(page.url or target_url)
                    manifest = flow_video.save_flow_pack(manifest)
                    consecutive_failures = 0

                    size_mb = target_mp4.stat().st_size / (1024.0 * 1024.0)
                    logger(
                        f"Google AI Studio: xong cảnh {idx}/{total} ({target_mp4.name}, {size_mb:.2f} MB).",
                        "ok",
                    )
                    if progress:
                        progress(
                            int(manifest.get("ready_count") or 0),
                            total,
                            f"Đã xong {manifest['ready_count']}/{total} Video AI (Google AI Studio)",
                        )
                    if request_gap > 0 and idx < total:
                        time.sleep(float(request_gap))

                except (InterruptedError, AistudioDriveRequiredError, AistudioQuotaError):
                    manifest = flow_video.save_flow_pack(manifest)
                    raise
                except Exception as exc:
                    consecutive_failures += 1
                    scene["error"] = str(exc)[:260]
                    scene["status"] = "failed"
                    manifest = flow_video.save_flow_pack(manifest)
                    logger(f"Google AI Studio cảnh {idx}/{total} lỗi: {str(exc)[:180]}", "warn")
                    if consecutive_failures >= 3:
                        logger(
                            "Google AI Studio lỗi liên tiếp 3 cảnh; tạm dừng để giữ các clip đã hoàn thành.",
                            "warn",
                        )
                        break
        finally:
            context.close()

    manifest = flow_video.save_flow_pack(manifest)
    ready = int(manifest.get("ready_count") or 0)
    if ready >= total:
        logger(f"Google AI Studio: hoàn tất đủ {ready}/{total} Video AI!", "ok")
    else:
        logger(
            f"Google AI Studio tạm dừng ở {ready}/{total}. Các clip đã xong vẫn được giữ để bấm Tiếp tục.",
            "warn",
        )
    return manifest
