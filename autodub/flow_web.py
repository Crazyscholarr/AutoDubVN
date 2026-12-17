"""Google Flow (flow.google.com) account helper for AutoDubVN.

Flow currently has no public API, and Google blocks sign-in inside automated
browser sessions. This module opens Flow in the user's normal Edge/Chrome with
a dedicated profile folder (``browser_profile_flow``) separate from Gemini,
so the user can create/download Flow clips normally and import them into
AutoDubVN's Video kể chuyện workflow.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


def _browser_candidates() -> List[Tuple[str, str]]:
    """Chrome trước, vì nhiều máy không cài Edge (msedge không có trong PATH)."""
    roots = [
        os.environ.get("ProgramFiles") or r"C:\Program Files",
        os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)",
        os.environ.get("LocalAppData") or "",
    ]
    names = (
        ("Google\\Chrome\\Application\\chrome.exe", "chrome"),
        ("Microsoft\\Edge\\Application\\msedge.exe", "msedge"),
    )
    out: List[Tuple[str, str]] = []
    seen = set()
    for root in roots:
        root = str(root or "").rstrip("\\/")
        if not root:
            continue
        for rel, kind in names:
            path = os.path.join(root, rel)
            key = os.path.normcase(path)
            if key not in seen:
                seen.add(key)
                out.append((path, kind))
    return out


def find_login_browser() -> Tuple[str, str]:
    """Trả về (đường dẫn exe, kênh Playwright) của Chrome hoặc Edge đang có."""
    for path, kind in _browser_candidates():
        if path and os.path.isfile(path):
            return path, kind
    return "", ""

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FLOW_URL = "https://flow.google.com/"
DEFAULT_PROFILE = "browser_profile_flow"
_STATUS_FILE = ".autodub_flow_account.json"
_ACCOUNT_LABEL = re.compile(
    r"(?:Tài khoản Google|Google Account)\s*:\s*(?P<name>.*?)\s*\((?P<email>[^()\s]+@[^()\s]+)\)",
    re.IGNORECASE | re.DOTALL)
_CREDITS = re.compile(r"(?P<n>\d[\d.,]*)\s*(?:tín dụng|credits?)", re.IGNORECASE)


class FlowProfileBusy(RuntimeError):
    """The Flow profile is open in another browser window."""


def flow_settings(cfg: Optional[Dict] = None) -> Dict[str, str]:
    section = (cfg or {}).get("flow") if isinstance((cfg or {}).get("flow"), dict) else {}
    raw = str(section.get("browser_profile") or DEFAULT_PROFILE).strip()
    profile = Path(raw).expanduser()
    if not profile.is_absolute():
        profile = PROJECT_ROOT / profile
    kinds = [kind for path, kind in _browser_candidates() if path and Path(path).is_file()]
    default_channel = "msedge" if "msedge" in kinds else (kinds[0] if kinds else "msedge")
    return {
        "profile_dir": str(profile.resolve()),
        "channel": str(section.get("browser_channel") or default_channel).strip(),
        "url": str(section.get("url") or FLOW_URL).strip(),
    }


def _status_path(profile_dir: str) -> Path:
    return Path(profile_dir) / _STATUS_FILE


def flow_account_status(cfg: Optional[Dict] = None) -> Dict[str, Any]:
    """Cheap status for the UI: profile present + result of the last check."""
    settings = flow_settings(cfg)
    profile = Path(settings["profile_dir"])
    status: Dict[str, Any] = {
        "profile": str(profile),
        "profile_name": profile.name,
        "profile_exists": profile.is_dir() and any(profile.iterdir()) if profile.is_dir() else False,
        "logged_in": None, "email": "", "name": "", "credits": "", "checked_at": "",
    }
    try:
        saved = json.loads(_status_path(str(profile)).read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            status.update({k: saved.get(k, status[k]) for k in
                           ("logged_in", "email", "name", "credits", "checked_at")})
    except (OSError, ValueError):
        pass
    return status


def launch_flow_login(cfg: Optional[Dict] = None) -> Dict[str, Any]:
    """Open a normal Edge/Chrome window on the Flow profile for manual use."""
    settings = flow_settings(cfg)
    # Prefer the exact browser matching settings["channel"] so one profile is
    # not split between Edge and Chrome cookie stores.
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
        subprocess.Popen([exe, "--user-data-dir=" + str(profile), "--start-maximized",
                          "--new-window", settings["url"]], close_fds=True)
    except Exception as exc:
        return {"error": "Không mở được %s: %s" % (kind or "trình duyệt", str(exc)[:160])}
    return {"ok": True, "browser": kind, "profile": str(profile)}


def parse_account_label(label: str) -> Dict[str, str]:
    match = _ACCOUNT_LABEL.search(str(label or ""))
    if not match:
        return {}
    return {"name": " ".join(match.group("name").split()), "email": match.group("email")}


def parse_credits(text: str) -> str:
    match = _CREDITS.search(str(text or ""))
    return match.group("n") if match else ""


def check_flow_account(cfg: Optional[Dict] = None, timeout: float = 45.0,
                       logger: Optional[Callable] = None) -> Dict[str, Any]:
    """Inspect Flow headless on the profile and report any accessible session."""
    logger = logger or (lambda *_a: None)
    settings = flow_settings(cfg)
    profile = Path(settings["profile_dir"])
    if not profile.is_dir():
        result = {"logged_in": False, "email": "", "name": "", "credits": ""}
        return _save_status(str(profile), result)
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # pragma: no cover - install problem
        raise RuntimeError("Chưa cài Playwright; hãy chạy install.bat.") from exc

    result = {"logged_in": False, "email": "", "name": "", "credits": ""}
    with sync_playwright() as pw:
        try:
            context = pw.chromium.launch_persistent_context(
                str(profile), channel=settings["channel"] or None, headless=True,
                locale="vi-VN", viewport={"width": 1440, "height": 900})
        except Exception as exc:
            text = str(exc)
            if "user data directory is already in use" in text.lower() or "exitcode=21" in text.lower():
                raise FlowProfileBusy("Hồ sơ Flow đang mở ở cửa sổ trình duyệt khác. "
                                      "Đóng hết cửa sổ đó rồi kiểm tra lại.") from exc
            raise
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(settings["url"], wait_until="domcontentloaded", timeout=timeout * 1000)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if "accounts.google.com" in page.url:
                    break
                account = page.locator("[aria-label*='@']")
                if account.count():
                    info = parse_account_label(account.first.get_attribute("aria-label") or "")
                    if info:
                        result.update(info, logged_in=True)
                        try:
                            account.first.click(timeout=3000)
                            page.wait_for_timeout(1500)
                            credit_link = page.get_by_role("link", name=_CREDITS)
                            if credit_link.count():
                                result["credits"] = parse_credits(credit_link.first.inner_text())
                            else:
                                body_text = page.locator("body").inner_text(timeout=2000)
                                result["credits"] = parse_credits(body_text)
                        except Exception:
                            pass
                        break
                page.wait_for_timeout(700)
            logger(f"Flow: {'đã đăng nhập ' + result['email'] if result['logged_in'] else 'chưa đăng nhập'}")
        finally:
            context.close()
    return _save_status(str(profile), result)


def _save_status(profile_dir: str, result: Dict[str, Any]) -> Dict[str, Any]:
    result = dict(result, checked_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    try:
        path = _status_path(profile_dir)
        if path.parent.is_dir():
            path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return result


def reset_flow_profile(cfg: Optional[Dict] = None) -> Dict[str, Any]:
    """Forget the Flow account by deleting only the dedicated Flow profile."""
    settings = flow_settings(cfg)
    profile = Path(settings["profile_dir"])
    root = PROJECT_ROOT.resolve()
    if root not in profile.resolve().parents or not profile.name.startswith("browser_profile"):
        raise ValueError("Chỉ xoá được hồ sơ Flow nằm trong thư mục AutoDubVN.")
    if profile.is_dir():
        try:
            shutil.rmtree(profile)
        except OSError as exc:
            raise FlowProfileBusy("Không xoá được hồ sơ Flow (trình duyệt có thể đang mở): "
                                  f"{exc}") from exc
    return {"ok": True, "profile": str(profile)}
