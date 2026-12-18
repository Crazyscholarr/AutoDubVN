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


class AistudioPermissionError(RuntimeError):
    """AI Studio rejected the request with 403 Permission denied (e.g. web automation block or API key permission)."""


GEMINI_INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"


def resolve_aistudio_api_key(cfg: Optional[Dict[str, Any]] = None) -> str:
    """Resolve official Gemini API key: aistudio.api_key -> translation.gemini_api_key -> env."""
    c = cfg if isinstance(cfg, dict) else {}
    ai_sec = c.get("aistudio") if isinstance(c.get("aistudio"), dict) else {}
    tr_sec = c.get("translation") if isinstance(c.get("translation"), dict) else {}
    for cand in (
        ai_sec.get("api_key"),
        tr_sec.get("gemini_api_key"),
        os.environ.get("GEMINI_API_KEY"),
    ):
        val = str(cand or "").strip()
        if val:
            return val
    return ""


def mask_api_key(key: str) -> str:
    k = str(key or "").strip()
    if len(k) <= 10:
        return ("*" * len(k)) if k else ""
    return f"{k[:6]}…{k[-4:]}"


def test_aistudio_api_key(
    api_key: str,
    *,
    model: str = AISTUDIO_MODEL,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    """Verify a Gemini API key against official Google AI Studio REST endpoint."""
    import requests

    key = str(api_key or "").strip()
    if not key:
        raise ValueError("Chưa nhập Gemini API Key.")
    clean_model = str(model or AISTUDIO_MODEL).strip()
    if clean_model.startswith("models/"):
        clean_model = clean_model[len("models/"):]
    resp = requests.get(
        f"{GEMINI_MODELS_URL}/{clean_model}",
        params={"key": key},
        timeout=timeout,
    )
    if resp.status_code == 200:
        data = resp.json() if resp.content else {}
        return {
            "ok": True,
            "model": clean_model,
            "display_name": str(data.get("displayName") or clean_model),
            "message": f"API Key hợp lệ — đã sẵn sàng tạo Video AI bằng {data.get('displayName') or clean_model}.",
        }
    # If specific model metadata returned 404, verify the key itself via /models
    if resp.status_code == 404:
        r2 = requests.get(GEMINI_MODELS_URL, params={"key": key, "pageSize": 5}, timeout=timeout)
        if r2.status_code == 200:
            return {
                "ok": True,
                "model": clean_model,
                "display_name": clean_model,
                "message": f"API Key hợp lệ (model {clean_model} sẽ được gọi trực tiếp qua Interactions API).",
            }
        resp = r2
    detail = ""
    try:
        err_obj = resp.json().get("error") or {}
        detail = str(err_obj.get("message") or resp.text[:180])
    except Exception:
        detail = resp.text[:180]
    raise RuntimeError(f"Gemini API Key lỗi (HTTP {resp.status_code}): {detail}")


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
    api_key = resolve_aistudio_api_key(cfg)
    status: Dict[str, Any] = {
        "profile": str(profile),
        "profile_name": profile.name,
        "profile_exists": exists,
        "model": settings["model"],
        "url": settings["url"],
        "api_key_configured": bool(api_key),
        "api_key_masked": mask_api_key(api_key),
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

    perm_tokens = (
        "failed to create interaction stream: permission denied",
        "permission denied. please check your account permissions",
        "the caller does not have permission",
        "permission denied",
    )
    if any(tok in low_all for tok in perm_tokens):
        return (
            "permission",
            "Google AI Studio Web chặn trình duyệt tự động (403 Permission denied). "
            "Cách chạy ổn định chính thức: vào Cài đặt → Video AI → dán Gemini API Key chính chủ "
            "(lấy tại aistudio.google.com/api-keys, dùng được gói $100/tháng Google Developer Program) "
            "để app tạo Video AI trực tiếp qua Gemini Interactions API — hoặc chuyển sang Google Flow / Ảnh Gemini Pro.",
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


def _extract_video_from_interaction(data: Dict[str, Any]) -> Tuple[Optional[bytes], str]:
    """Extract inline MP4 bytes or hosted URI from a Gemini Interactions API JSON response."""
    parts: List[Dict[str, Any]] = []
    if isinstance(data.get("output_video"), dict):
        parts.append(data["output_video"])
    for out in data.get("outputs") or []:
        if isinstance(out, dict):
            parts.append(out)
    for step in data.get("steps") or []:
        if not isinstance(step, dict):
            continue
        content = step.get("content")
        if isinstance(content, list):
            for p in content:
                if isinstance(p, dict):
                    parts.append(p)
        elif isinstance(content, dict):
            parts.append(content)
    for part in parts:
        ptype = str(part.get("type") or "").lower()
        mime = str(part.get("mime_type") or part.get("mimeType") or "").lower()
        if ptype == "video" or mime.startswith("video/"):
            raw_b64 = part.get("data")
            if isinstance(raw_b64, str) and len(raw_b64) > 1000:
                try:
                    return base64.b64decode(raw_b64), ""
                except Exception:
                    pass
            uri = str(part.get("uri") or part.get("file_uri") or part.get("fileUri") or "").strip()
            if uri:
                return None, uri
    return None, ""


def _download_interaction_uri(
    uri: str,
    api_key: str,
    target_path: Path,
    is_valid_fn: Callable[[str], bool],
    *,
    timeout: float = 120.0,
) -> bool:
    """Download a video file returned by URI from the Gemini Files/Interactions API."""
    import requests

    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_suffix(".mp4.part")
    headers = {"x-goog-api-key": api_key}

    # If the URI points to a Gemini File resource, wait briefly if still PROCESSING
    dl_url = uri
    if "/files/" in uri and "alt=media" not in uri:
        meta_url = uri.split("?")[0]
        deadline = time.monotonic() + min(90.0, timeout)
        while time.monotonic() < deadline:
            r_meta = requests.get(meta_url, headers=headers, timeout=20)
            if r_meta.status_code != 200:
                break
            st = str((r_meta.json() or {}).get("state") or "").upper()
            if st == "ACTIVE" or not st:
                break
            if st == "FAILED":
                raise RuntimeError("Google Files API báo xử lý video thất bại.")
            time.sleep(3.0)
        sep = "&" if "?" in uri else "?"
        dl_url = f"{uri}{sep}alt=media"

    resp = requests.get(dl_url, headers=headers, timeout=max(30.0, timeout), stream=True)
    if resp.status_code != 200:
        return False
    with open(tmp_path, "wb") as fh:
        for chunk in resp.iter_content(chunk_size=131_072):
            if chunk:
                fh.write(chunk)
    if is_valid_fn(str(tmp_path)):
        os.replace(tmp_path, target_path)
        return True
    try:
        tmp_path.unlink(missing_ok=True)
    except OSError:
        pass
    return False


def generate_videos_aistudio_api(
    manifest_path: str,
    api_key: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    timeout: float = 240.0,
    request_gap: float = 1.0,
    logger: Optional[Callable] = None,
    progress: Optional[Callable[[int, int, str], None]] = None,
    cancel_event: Any = None,
) -> Dict[str, Any]:
    """Generate pending scenes via the official Gemini Interactions REST API (no browser needed)."""
    import mimetypes
    import requests
    from . import flow_video

    logger = logger or log
    manifest = flow_video.load_flow_pack(manifest_path)
    scenes = list(manifest.get("scenes") or [])
    total = len(scenes)
    if total == 0:
        raise RuntimeError("Gói Video AI không có cảnh nào để tạo.")

    pending = [s for s in scenes if s.get("status") != "done"]
    if not pending:
        logger(f"Google AI Studio API: đã đủ {total}/{total} clip Video AI.", "ok")
        return manifest

    settings = aistudio_settings(cfg)
    model_id = settings["model"]
    full_model = model_id if model_id.startswith("models/") else f"models/{model_id}"
    mode = str(manifest.get("mode") or "text_to_video")
    aspect = "9:16" if str(manifest.get("aspect") or "") == "9:16" else "16:9"
    resolution = normalize_resolution(manifest.get("resolution") or "720p")
    clip_duration = normalize_clip_duration(manifest.get("clip_duration") or 10)
    folder = Path(str(manifest["folder"]))
    mode_label = "Ảnh → Video" if mode == "image_to_video" else "Kịch bản → Video"

    logger(
        f"Google AI Studio API ({model_id} · {mode_label}): tạo {len(pending)}/{total} cảnh "
        f"({clip_duration}s/clip, {aspect}, {resolution}) [chính thức, không mở trình duyệt]…",
        "step",
    )

    consecutive_failures = 0
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }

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
                f"AI Studio API ({model_id}): đang tạo cảnh {idx}/{total} ({clip_duration}s, {resolution})…",
            )
        logger(f"Đang tạo Video AI cảnh {idx}/{total} qua Gemini Interactions API ({model_id})…", "step")

        try:
            prompt_text = str(scene.get("prompt") or "").strip()
            input_payload: Any = prompt_text
            if mode == "image_to_video" and scene.get("image_path"):
                img_path = os.path.abspath(str(scene["image_path"]))
                if os.path.isfile(img_path):
                    mime, _ = mimetypes.guess_type(img_path)
                    img_b64 = base64.b64encode(Path(img_path).read_bytes()).decode("ascii")
                    input_payload = [
                        {"type": "image", "data": img_b64, "mime_type": mime or "image/png"},
                        {"type": "text", "text": prompt_text},
                    ]

            resp_fmt: Dict[str, Any] = {
                "type": "video",
                "aspect_ratio": aspect,
                "duration": f"{clip_duration}s",
            }
            if resolution in ("360p", "1080p"):
                resp_fmt["resolution"] = resolution

            body = {
                "model": full_model,
                "input": input_payload,
                "generation_config": {"max_output_tokens": 65536},
                "response_modalities": ["video"],
                "response_format": resp_fmt,
            }

            r = requests.post(
                GEMINI_INTERACTIONS_URL,
                headers=headers,
                json=body,
                timeout=max(60.0, float(timeout)),
            )

            if r.status_code in (401, 403):
                err_txt = r.text[:240]
                try:
                    err_txt = str((r.json().get("error") or {}).get("message") or err_txt)
                except Exception:
                    pass
                raise AistudioPermissionError(
                    f"Gemini API Key không đủ quyền hoặc chưa bật thanh toán cho {model_id} (HTTP {r.status_code}): {err_txt}"
                )
            if r.status_code == 429:
                err_txt = r.text[:200]
                try:
                    err_txt = str((r.json().get("error") or {}).get("message") or err_txt)
                except Exception:
                    pass
                raise AistudioQuotaError(
                    f"Gemini API báo hết hạn mức / giới hạn tốc độ (429): {err_txt}. "
                    "Các clip đã tạo xong vẫn được giữ nguyên để tiếp tục sau."
                )
            if r.status_code >= 400:
                err_txt = r.text[:260]
                try:
                    err_txt = str((r.json().get("error") or {}).get("message") or err_txt)
                except Exception:
                    pass
                low_e = err_txt.lower()
                if any(tok in low_e for tok in ("quota", "billing", "resource_exhausted", "rate limit")):
                    raise AistudioQuotaError(f"Gemini API báo hạn mức/billing (HTTP {r.status_code}): {err_txt}")
                raise RuntimeError(f"Gemini API lỗi HTTP {r.status_code}: {err_txt}")

            data = r.json() if r.content else {}

            # Poll if interaction returned asynchronously in_progress
            inter_id = str(data.get("id") or data.get("name") or "").strip()
            status_val = str(data.get("status") or "").lower()
            t0 = time.monotonic()
            while status_val in ("in_progress", "pending", "running") and inter_id and (time.monotonic() - t0 < float(timeout)):
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("Đã huỷ tạo Video AI Google AI Studio.")
                time.sleep(3.0)
                poll_url = (
                    f"https://generativelanguage.googleapis.com/v1beta/{inter_id}"
                    if inter_id.startswith("interactions/")
                    else f"{GEMINI_INTERACTIONS_URL}/{inter_id}"
                )
                pr = requests.get(poll_url, headers=headers, timeout=30)
                if pr.status_code == 200 and pr.content:
                    data = pr.json()
                    status_val = str(data.get("status") or "").lower()
                    if status_val in ("failed", "cancelled", "canceled"):
                        raise RuntimeError(f"Gemini Interactions API báo thất bại: {str(data.get('error') or data.get('errors') or status_val)[:200]}")

            video_bytes, video_uri = _extract_video_from_interaction(data)
            target_mp4 = folder / f"scene_{idx:03d}.mp4"
            saved_ok = False
            if video_bytes:
                tmp_path = target_mp4.with_suffix(".mp4.part")
                tmp_path.write_bytes(video_bytes)
                if flow_video.is_valid_video_file(str(tmp_path)):
                    os.replace(tmp_path, target_mp4)
                    saved_ok = True
                else:
                    tmp_path.unlink(missing_ok=True)
            elif video_uri:
                saved_ok = _download_interaction_uri(
                    video_uri, api_key, target_mp4, flow_video.is_valid_video_file, timeout=timeout
                )

            if not saved_ok:
                raise RuntimeError(
                    f"Gemini Interactions API không trả file MP4 hợp lệ cho cảnh {idx}/{total}."
                )

            scene["video_path"] = str(target_mp4.resolve())
            scene["video_url"] = video_uri[:400] if video_uri else "gemini-interactions-api"
            scene["status"] = "done"
            scene["error"] = ""
            manifest["engine"] = "aistudio"
            manifest["model"] = model_id
            manifest["project_url"] = GEMINI_INTERACTIONS_URL
            manifest = flow_video.save_flow_pack(manifest)
            consecutive_failures = 0

            size_mb = target_mp4.stat().st_size / (1024.0 * 1024.0)
            logger(
                f"Google AI Studio API: xong cảnh {idx}/{total} ({target_mp4.name}, {size_mb:.2f} MB).",
                "ok",
            )
            if progress:
                progress(
                    int(manifest.get("ready_count") or 0),
                    total,
                    f"Đã xong {manifest['ready_count']}/{total} Video AI (AI Studio API)",
                )
            if request_gap > 0 and idx < total:
                time.sleep(float(request_gap))

        except (InterruptedError, AistudioPermissionError, AistudioQuotaError):
            manifest = flow_video.save_flow_pack(manifest)
            raise
        except Exception as exc:
            consecutive_failures += 1
            scene["error"] = str(exc)[:260]
            scene["status"] = "failed"
            manifest = flow_video.save_flow_pack(manifest)
            logger(f"Google AI Studio API cảnh {idx}/{total} lỗi: {str(exc)[:180]}", "warn")
            if consecutive_failures >= 3:
                logger(
                    "Google AI Studio API lỗi liên tiếp 3 cảnh; tạm dừng để giữ các clip đã hoàn thành.",
                    "warn",
                )
                break

    manifest = flow_video.save_flow_pack(manifest)
    ready = int(manifest.get("ready_count") or 0)
    if ready >= total:
        logger(f"Google AI Studio API: hoàn tất đủ {ready}/{total} Video AI!", "ok")
    else:
        logger(
            f"Google AI Studio API tạm dừng ở {ready}/{total}. Các clip đã xong vẫn được giữ để bấm Tiếp tục.",
            "warn",
        )
    return manifest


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
    """Run all pending scenes in ``manifest_path`` through Google AI Studio (API-first, browser fallback)."""
    from . import flow_video

    logger = logger or log
    ai_cfg = (cfg or {}).get("aistudio") if isinstance((cfg or {}).get("aistudio"), dict) else {}
    api_key = resolve_aistudio_api_key(cfg)
    if api_key and not bool(ai_cfg.get("prefer_web", False)):
        return generate_videos_aistudio_api(
            manifest_path,
            api_key,
            cfg,
            timeout=max(timeout, 240.0),
            request_gap=min(request_gap, 1.5),
            logger=logger,
            progress=progress,
            cancel_event=cancel_event,
        )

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
            "Chưa cấu hình Gemini API Key cho Google AI Studio. Hãy mở Cài đặt → Video AI → "
            "dán Gemini API Key chính chủ (lấy tại aistudio.google.com/api-keys) rồi bấm Lưu & Kiểm tra."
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
                                const turns = Array.from(document.querySelectorAll('ms-chat-turn'))
                                    .map(el => (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 260))
                                    .filter(Boolean);
                                return { vids, dialogs, alerts, running, turns };
                            }"""
                        )

                        turn_tail = " ".join(st.get("turns") or [])
                        kind, msg = detect_aistudio_blocker(
                            st.get("dialogs") or [],
                            st.get("alerts") or [],
                            body_tail=turn_tail,
                        )
                        if kind == "permission":
                            raise AistudioPermissionError(msg)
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

                except (InterruptedError, AistudioDriveRequiredError, AistudioQuotaError, AistudioPermissionError):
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
