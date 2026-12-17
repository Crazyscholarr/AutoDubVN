"""Google Flow (flow.google.com) AI Video generator for AutoDubVN.

Supports two direct-prompting workflows on the user's dedicated signed-in Flow
profile (``browser_profile_flow``):
1. ``text_to_video`` (``/video``): turns a story script / title into sequential
   8-second HD AI video clips (e.g. 2D dark-horror *Canh Ba* animation).
2. ``image_to_video`` (``/animate``): uploads existing story illustration images
   as start frames and animates each illustration into an 8-second HD AI video.

Progress is checkpointed to ``output/story_videos/<slug>/manifest.json`` after
every completed clip so interrupted or low-credit runs resume cleanly without
re-generating finished scenes, and output count is forced to ``x1`` to save
Flow credits.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from .flow_web import FLOW_URL, FlowProfileBusy, flow_settings
from .utils import log

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FLOW_PACK_ROOT = PROJECT_ROOT / "output" / "story_videos"
MIN_VIDEO_BYTES = 40_000
_PREVIEW_VIDEO_IGNORE = "gstatic.com/aitestkitchen"

FLOW_VIDEO_STYLES: Dict[str, Dict[str, str]] = {
    "canh_ba_2d": {
        "id": "canh_ba_2d",
        "name": "👻 Hoạt hình 2D Truyện Ma · Canh Ba",
        "short": "Hoạt hình 2D ma (Canh Ba)",
        "description": "Nét vẽ 2D phẳng viền đen đậm, nhân vật đầu tròn mắt đen rỗng, gam màu tối u ám kiểu Canh Ba Kể Chuyện Ma.",
        "directive": (
            "2D flat vector dark horror cartoon animation style, thick dark ink outlines, "
            "minimalist round-head characters with hollow black oval eyes, moody muted dark brown, "
            "charcoal and slate grey palette, traditional Vietnamese countryside night atmosphere, "
            "slow eerie cinematic camera movement, subtle atmospheric motion, no text, no subtitles, no watermark."
        ),
    },
    "cinematic_vn": {
        "id": "cinematic_vn",
        "name": "🎬 Phim Làng Quê Việt chân thực",
        "short": "Phim làng quê Việt",
        "description": "Phong cách phim truyền hình làng quê Việt Nam chân thực, ánh sáng ấm đến u buồn, chuyển động máy quay chậm.",
        "directive": (
            "Cinematic live-action Vietnamese countryside film look, authentic rural Vietnamese village house "
            "and yard, moody natural lighting, expressive realistic characters, slow smooth cinematic camera "
            "push-in, shallow depth of field, subtle wind and light motion, no text, no subtitles, no watermark."
        ),
    },
    "anime_dark": {
        "id": "anime_dark",
        "name": "🌙 Anime 2D Tâm Linh / Kinh Dị",
        "short": "Anime 2D kinh dị",
        "description": "Anime 2D vẽ tay u ám, ánh đèn dầu và trăng đêm, sương mù chuyển động mượt.",
        "directive": (
            "Atmospheric 2D dark horror anime animation style, hand-drawn cel shading, dramatic oil lamp "
            "and cold moonlight shadows, drifting mist and rustling leaves, traditional Asian folk horror mood, "
            "smooth fluid camera motion, no text, no subtitles, no watermark."
        ),
    },
    "cartoon_story": {
        "id": "cartoon_story",
        "name": "🎨 Hoạt hình 2D Kể Chuyện Đời Thường",
        "short": "Hoạt hình 2D đời thường",
        "description": "Hoạt hình 2D nét rõ, màu truyện tranh sinh động cho chuyện gia đình, đời sống.",
        "directive": (
            "Clean expressive 2D storytelling cartoon animation, crisp dark outlines, warm storybook colors, "
            "expressive character emotions and natural gestures, smooth gentle camera pan, "
            "YouTube story animation look, no text, no subtitles, no watermark."
        ),
    },
}

DEFAULT_FLOW_STYLE = "canh_ba_2d"


def flow_style_catalog() -> List[Dict[str, str]]:
    return [dict(v) for v in FLOW_VIDEO_STYLES.values()]


def get_flow_style(style_id: str) -> Dict[str, str]:
    key = str(style_id or DEFAULT_FLOW_STYLE).strip().lower()
    return dict(FLOW_VIDEO_STYLES.get(key) or FLOW_VIDEO_STYLES[DEFAULT_FLOW_STYLE])


def _slugify(text: str, limit: int = 48) -> str:
    raw = re.sub(r"[^\w\s-]", "", str(text or "").strip(), flags=re.UNICODE)
    raw = re.sub(r"[\s_-]+", "_", raw).strip("_")
    return (raw or "flow_story")[:limit]


def is_valid_video_file(path: str) -> bool:
    """Return True if *path* is a non-empty MP4/MOV/WebM video file on disk."""
    p = Path(str(path or "").strip().strip('"'))
    try:
        if not p.is_file() or p.stat().st_size < MIN_VIDEO_BYTES:
            return False
        head = p.read_bytes()[:32]
    except OSError:
        return False
    return (b"ftyp" in head) or head.startswith(b"\x1a\x45\xdf\xa3")


def parse_numbered_video_prompts(text: str, expected_count: int = 6) -> List[str]:
    """Extract clean scene prompts from numbered LLM output."""
    raw = str(text or "").strip()
    if not raw:
        return []
    raw = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw).strip()

    # Try JSON list first if model returned JSON
    if raw.startswith("["):
        try:
            arr = json.loads(raw)
            if isinstance(arr, list):
                cleaned = [str(x).strip() for x in arr if str(x).strip()]
                if cleaned:
                    return cleaned[:expected_count]
        except Exception:
            pass

    blocks: List[str] = []
    pattern = re.compile(
        r"(?:^|\n)\s*(?:(?:#+\s*)?(?:Scene|Cảnh|Clip|Prompt)?\s*\d+\s*[\.\):\-–—])\s*",
        re.IGNORECASE,
    )
    parts = pattern.split("\n" + raw)
    if len(parts) > 2:
        for chunk in parts[1:]:
            line = " ".join(x.strip() for x in chunk.splitlines() if x.strip())
            line = re.sub(r"^\*\*[^*]+\*\*\s*[:\-–]?\s*", "", line).strip()
            if len(line) >= 18:
                blocks.append(line)
    if not blocks:
        for line in raw.splitlines():
            clean = re.sub(r"^\s*[-*•\d\.\)\:]+\s*", "", line).strip()
            if len(clean) >= 24:
                blocks.append(clean)
    return blocks[: max(1, expected_count)]


def _ensure_style_suffix(prompt: str, style_directive: str) -> str:
    clean = " ".join(str(prompt or "").split()).strip()
    if not clean:
        return style_directive
    low = clean.lower()
    if "no watermark" not in low and "no text" not in low:
        clean = clean.rstrip(".") + ". " + style_directive
    return clean[:950]


def _fallback_flow_prompts(
    title: str,
    script_text: str,
    *,
    count: int,
    style: str,
    mode: str = "text_to_video",
) -> List[str]:
    """Deterministic fallback prompts when API is unavailable."""
    directive = get_flow_style(style)["directive"]
    topic = str(title or "Vietnamese night story").strip()
    if mode == "image_to_video":
        motions = [
            "Slow atmospheric camera push-in on the exact scene from the start frame, flickering lamp light, subtle drifting dust and night mist, eerie stillness",
            "Gentle slow camera pan across the start frame composition, soft swaying shadows, subtle cloth and hair movement in night breeze, quiet suspense",
            "Subtle cinematic zoom-out revealing eerie depth around the start frame, faint flickering candlelight and floating incense smoke, haunting calm",
            "Slow moody dolly-in toward the central subject from the start frame, subtle blinking and breathing motion, shifting moonlight shadows",
            "Atmospheric slow horizontal drift across the start frame, rustling leaves and drifting night fog, tense storytelling pace",
            "Gentle camera tilt and slow push-in on the start frame, glowing dim warm highlights against deep dark shadows, mysterious climax mood",
        ]
        return [
            _ensure_style_suffix(f"{motions[i % len(motions)]}. Story context: {topic}", directive)
            for i in range(max(1, count))
        ]

    # Text-to-video fallback following story beats
    beats = [
        f"Opening wide establishing shot of a quiet traditional Vietnamese village house at twilight for the story '{topic}', mist drifting over banana leaves, slow camera glide forward",
        f"Dimly lit wooden interior of an old Vietnamese house at night, flickering oil lamp casting long shadows across a wooden table and ancestral altar, slow eerie push-in",
        f"Two characters in traditional rural attire standing near an old courtyard doorway at dusk, tense body language, wind gently moving trees outside, slow tracking shot",
        f"Close-up moody shot of a weathered wooden door slowly creaking slightly in the night breeze, pale moonlight spilling onto the tiled floor, suspenseful slow zoom",
        f"Dramatic midnight village alleyway under pale moonlight and drifting fog, a solitary silhouette walking slowly past old brick walls, steady cinematic follow shot",
        f"Quiet emotional dawn scene over the misty Vietnamese countryside roof and quiet courtyard as morning light softens the shadows, gentle slow pull-back",
        f"Candlelit wooden altar table with rising white incense smoke curling gracefully upward in the dark room, soft flickering glow, hypnotic slow camera push-in",
        f"Rainy night outside an old wooden window with raindrops sliding down the glass and warm amber lamp light glowing faintly inside, slow atmospheric pan",
    ]
    return [
        _ensure_style_suffix(beats[i % len(beats)], directive)
        for i in range(max(1, count))
    ]


def generate_flow_video_prompts(
    script_or_design: str,
    title: str,
    *,
    count: int = 6,
    style: str = DEFAULT_FLOW_STYLE,
    aspect: str = "16:9",
    mode: str = "text_to_video",
    cfg: Optional[Dict[str, Any]] = None,
    logger: Optional[Callable] = None,
) -> List[str]:
    """Generate *count* sequential English Google Flow video prompts via active API."""
    logger = logger or log
    count = max(1, min(20, int(count or 6)))
    style_info = get_flow_style(style)
    directive = style_info["directive"]
    excerpt = str(script_or_design or "").strip()
    if len(excerpt) > 6000:
        # Sample beginning, middle, and climax so prompts span the entire story arc
        excerpt = (
            excerpt[:2200]
            + "\n...\n"
            + excerpt[len(excerpt) // 2 - 900 : len(excerpt) // 2 + 900]
            + "\n...\n"
            + excerpt[-1800:]
        )

    if mode == "image_to_video":
        llm_prompt = (
            f"You are an AI Video director animating {count} existing sequential illustration frames "
            f"on Google Flow (/animate) for a Vietnamese story titled: \"{title}\".\n"
            f"Aspect ratio: {aspect}. Target visual style: {directive}\n\n"
            f"STORY EXCERPT:\n{excerpt or title}\n\n"
            f"Write EXACTLY {count} concise English animation prompts numbered 1. to {count}.\n"
            "Rules for each prompt:\n"
            "- Describe subtle, natural 8-second motion that brings the uploaded start frame to life "
            "(camera movement: slow push-in, pan, tilt; ambient motion: flickering lamp, rising incense smoke, "
            "drifting fog, swaying shadows, wind, subtle facial expression/breathing).\n"
            "- Keep the start frame's exact composition and art style intact — do NOT invent sudden scene cuts.\n"
            "- One paragraph per line, 35-65 English words each.\n"
            "- End each prompt with 'no text, no subtitles, no watermark'.\n"
            "- Return ONLY the numbered list 1. to N, no intro or explanation."
        )
    else:
        llm_prompt = (
            f"You are an AI Video director creating {count} sequential 8-second video clips on Google Flow "
            f"for a Vietnamese storytelling video titled: \"{title}\".\n"
            f"Aspect ratio: {aspect}.\n"
            f"Mandatory visual style for EVERY clip: {directive}\n\n"
            f"STORY EXCERPT:\n{excerpt or title}\n\n"
            f"Write EXACTLY {count} chronological English video prompts numbered 1. to {count}.\n"
            "Rules for EVERY prompt:\n"
            "- Follow the story arc from opening atmosphere -> rising mystery/conflict -> climax -> haunting ending.\n"
            "- Keep character appearance and visual style 100% consistent across all scenes.\n"
            "- Describe concrete visual subjects, Vietnamese setting details, lighting, AND clear camera/object motion "
            "(slow push-in, gentle pan, flickering candle, drifting fog, silhouette walking).\n"
            "- 45-75 English words per scene, single line per numbered item.\n"
            "- Include the visual style keywords and end with 'no text, no subtitles, no watermark'.\n"
            "- Return ONLY the numbered list 1. to N, no intro or explanation."
        )

    prompts: List[str] = []
    try:
        from .viral_studio import _ask_studio_api

        raw, provider_label = _ask_studio_api(llm_prompt, cfg or {})
        parsed = parse_numbered_video_prompts(raw, expected_count=count)
        if parsed:
            prompts = [_ensure_style_suffix(p, directive) for p in parsed]
            logger(
                f"Flow AI Video: đã tạo {len(prompts)} prompt cảnh qua {provider_label}.",
                "ok",
            )
    except Exception as exc:
        logger(
            f"Flow AI Video: không gọi được API tạo prompt ({str(exc)[:120]}); dùng prompt dự phòng.",
            "warn",
        )

    if len(prompts) < count:
        fallback = _fallback_flow_prompts(
            title, excerpt, count=count, style=style, mode=mode
        )
        while len(prompts) < count:
            prompts.append(fallback[len(prompts) % len(fallback)])

    return prompts[:count]


def create_flow_pack(
    title: str,
    prompts: Sequence[str],
    *,
    style: str = DEFAULT_FLOW_STYLE,
    aspect: str = "16:9",
    resolution: str = "720p",
    mode: str = "text_to_video",
    image_paths: Optional[Sequence[str]] = None,
    script_path: str = "",
    design_path: str = "",
    project_url: str = "",
    root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Create a persistent, resumable Flow AI Video pack on disk."""
    base_root = Path(root) if root else DEFAULT_FLOW_PACK_ROOT
    stamp = time.strftime("%Y%m%d_%H%M%S")
    folder = base_root / f"{_slugify(title)}_{stamp}"
    folder.mkdir(parents=True, exist_ok=True)

    imgs = [str(p or "").strip().strip('"') for p in (image_paths or []) if str(p or "").strip()]
    prompt_list = [str(p or "").strip() for p in (prompts or []) if str(p or "").strip()]
    if mode == "image_to_video" and imgs:
        total = len(imgs)
        if not prompt_list:
            prompt_list = _fallback_flow_prompts(
                title, "", count=total, style=style, mode="image_to_video"
            )
    else:
        total = max(1, len(prompt_list))

    scenes: List[Dict[str, Any]] = []
    for idx in range(total):
        pr = prompt_list[idx % len(prompt_list)] if prompt_list else ""
        img = imgs[idx] if idx < len(imgs) else ""
        scenes.append(
            {
                "index": idx + 1,
                "prompt": pr,
                "image_path": os.path.abspath(img) if img and os.path.isfile(img) else img,
                "video_path": "",
                "video_url": "",
                "status": "pending",
                "error": "",
            }
        )

    prompt_file = folder / "flow_prompts.txt"
    prompt_file.write_text(
        "\n\n".join(
            f"[Scene {s['index']}]"
            + (f" (Image: {os.path.basename(s['image_path'])})" if s["image_path"] else "")
            + f"\n{s['prompt']}"
            for s in scenes
        ),
        encoding="utf-8",
    )

    manifest_path = folder / "manifest.json"
    manifest: Dict[str, Any] = {
        "version": 1,
        "title": str(title or "Truyện AI").strip(),
        "mode": "image_to_video" if mode == "image_to_video" else "text_to_video",
        "style": get_flow_style(style)["id"],
        "aspect": "9:16" if str(aspect or "") == "9:16" else "16:9",
        "resolution": "360p" if str(resolution or "") == "360p" else "720p",
        "project_url": str(project_url or "").strip(),
        "script_path": str(script_path or "").strip(),
        "design_path": str(design_path or "").strip(),
        "manifest_path": str(manifest_path.resolve()),
        "folder": str(folder.resolve()),
        "prompt_file": str(prompt_file.resolve()),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scene_count": len(scenes),
        "ready_count": 0,
        "scenes": scenes,
    }
    return save_flow_pack(manifest)


def save_flow_pack(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Atomically persist manifest and recompute ready_count from real MP4 files."""
    scenes = list(manifest.get("scenes") or [])
    ready = 0
    for s in scenes:
        vp = str(s.get("video_path") or "").strip()
        if vp and is_valid_video_file(vp):
            s["status"] = "done"
            s["error"] = ""
            ready += 1
        elif s.get("status") == "done":
            s["status"] = "pending"
            s["video_path"] = ""
    manifest["scene_count"] = len(scenes)
    manifest["ready_count"] = ready
    manifest["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    mp = Path(str(manifest["manifest_path"]))
    mp.parent.mkdir(parents=True, exist_ok=True)
    tmp = mp.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, mp)
    return manifest


def load_flow_pack(manifest_path: str) -> Dict[str, Any]:
    mp = Path(str(manifest_path or "").strip().strip('"'))
    data = json.loads(mp.read_text(encoding="utf-8"))
    data["manifest_path"] = str(mp.resolve())
    data["folder"] = str(mp.parent.resolve())
    return save_flow_pack(data)


def resolve_flow_videos(manifest_path: str) -> List[str]:
    manifest = load_flow_pack(manifest_path)
    out: List[str] = []
    for s in manifest.get("scenes") or []:
        vp = str(s.get("video_path") or "").strip()
        if vp and is_valid_video_file(vp):
            out.append(os.path.abspath(vp))
    return out


def latest_flow_pack(root: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    base = Path(root) if root else DEFAULT_FLOW_PACK_ROOT
    if not base.is_dir():
        return None
    files = sorted(
        base.glob("*/manifest.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for f in files:
        try:
            return load_flow_pack(str(f))
        except (OSError, ValueError, TypeError):
            continue
    return None


def public_flow_summary(manifest: Dict[str, Any]) -> Dict[str, Any]:
    videos = [
        os.path.abspath(str(s["video_path"]))
        for s in (manifest.get("scenes") or [])
        if str(s.get("video_path") or "").strip() and is_valid_video_file(str(s["video_path"]))
    ]
    return {
        "ok": True,
        "manifest_path": str(manifest.get("manifest_path") or ""),
        "folder": str(manifest.get("folder") or ""),
        "title": str(manifest.get("title") or ""),
        "mode": str(manifest.get("mode") or "text_to_video"),
        "style": str(manifest.get("style") or DEFAULT_FLOW_STYLE),
        "aspect": str(manifest.get("aspect") or "16:9"),
        "resolution": str(manifest.get("resolution") or "720p"),
        "project_url": str(manifest.get("project_url") or ""),
        "script_path": str(manifest.get("script_path") or ""),
        "scene_count": int(manifest.get("scene_count") or 0),
        "ready_count": len(videos),
        "videos": videos,
        "scenes": [
            {
                "index": int(s.get("index") or 0),
                "status": str(s.get("status") or "pending"),
                "video_path": str(s.get("video_path") or ""),
                "image_path": str(s.get("image_path") or ""),
                "error": str(s.get("error") or ""),
                "prompt": str(s.get("prompt") or "")[:240],
            }
            for s in (manifest.get("scenes") or [])
        ],
    }


# ---------------------------------------------------------------------------
# Playwright live automation for Google Flow Ultra (flow.google.com)
# ---------------------------------------------------------------------------


def _dismiss_flow_overlays(page) -> None:
    """Close first-run onboarding modals, walkthrough shields, or banners."""
    for label in ("Get started", "Skip", "Got it", "Done"):
        try:
            btn = page.locator(".cdk-overlay-container button", has_text=label)
            if btn.count() and btn.first.is_visible():
                btn.first.click(timeout=2000)
                page.wait_for_timeout(400)
        except Exception:
            pass
    try:
        shield = page.locator(".walkthrough-click-shield, .cdk-overlay-backdrop-showing")
        if shield.count():
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
    except Exception:
        pass


def _ensure_flow_project(
    page,
    manifest: Dict[str, Any],
    base_url: str,
    logger: Callable,
) -> str:
    """Open saved project URL or create a new project on flow.google.com."""
    project_url = str(manifest.get("project_url") or "").strip()
    target = project_url if "/project/" in project_url else (base_url or FLOW_URL)
    page.goto(target, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(3500)

    if "accounts.google.com" in str(page.url):
        raise RuntimeError(
            "Chưa đăng nhập Google Flow hoặc phiên đã hết hạn. "
            "Mở Cài đặt → 🎬 Flow → bấm 'Mở cửa sổ đăng nhập Flow' trước."
        )

    _dismiss_flow_overlays(page)

    if "/project/" not in str(page.url):
        # Create a fresh project via "New project" button
        new_btn = page.locator("button", has_text=re.compile(r"New project|Dự án mới", re.I))
        if new_btn.count():
            new_btn.first.click(timeout=8000)
            deadline = time.monotonic() + 25.0
            while time.monotonic() < deadline and "/project/" not in str(page.url):
                page.wait_for_timeout(500)
                _dismiss_flow_overlays(page)
        if "/project/" not in str(page.url):
            # Fallback: open Quick Flow "Create Video" button if dashboard shows first-run home
            cv_btn = page.locator("button", has_text=re.compile(r"Create Video", re.I))
            if cv_btn.count():
                cv_btn.first.click(timeout=5000)
                page.wait_for_timeout(1200)
        _dismiss_flow_overlays(page)

    # Wait for prompt textbox to be ready
    tb = page.locator("[role='textbox']").first
    tb.wait_for(state="visible", timeout=25000)

    if "/project/" in str(page.url):
        manifest["project_url"] = str(page.url)
        save_flow_pack(manifest)
        logger(f"Google Flow: đang dùng dự án {manifest['project_url']}", "info")
    return str(page.url)


def _select_slash_command(page, command: str) -> None:
    """Select direct-prompting slash command (/video or /animate) in Flow composer."""
    # Close any open modal/viewer and remove previous command chip if present
    try:
        rm = page.locator("button[aria-label='Remove command']:visible")
        if rm.count():
            rm.first.click(timeout=2500)
            page.wait_for_timeout(350)
    except Exception:
        pass

    tb = page.locator("[role='textbox']").first
    tb.click(timeout=6000)
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    page.wait_for_timeout(200)
    page.keyboard.type(command, delay=25)
    page.wait_for_timeout(900)

    opt = page.locator(".cdk-overlay-container [role='option']", has_text=command)
    if not opt.count():
        opt = page.locator(".cdk-overlay-container button", has_text=command)
    if opt.count():
        opt.first.click(timeout=4000)
        page.wait_for_timeout(700)
    else:
        raise RuntimeError(
            f"Không thấy lệnh {command} trên Google Flow. "
            "Hãy kiểm tra tài khoản Flow Ultra/Pro đã sẵn sàng chưa."
        )


def _configure_flow_settings(
    page, aspect: str = "16:9", resolution: str = "720p"
) -> None:
    """Configure Flow generation settings and ALWAYS force x1 to save credits."""
    trigger = page.locator("button[aria-label='Settings trigger']:visible")
    if not trigger.count():
        return
    trigger.first.click(timeout=4000)
    page.wait_for_timeout(600)
    wanted_aspect = "9:16" if str(aspect or "") == "9:16" else "16:9"
    wanted_res = "360p" if str(resolution or "") == "360p" else "720p"

    for pattern in (
        re.compile(re.escape(wanted_aspect), re.I),
        re.compile(re.escape(wanted_res), re.I),
        re.compile(r"^x1$", re.I),
    ):
        try:
            rad = page.locator(".cdk-overlay-container button[role='radio']").filter(
                has_text=pattern
            )
            if rad.count():
                rad.first.click(timeout=3000)
                page.wait_for_timeout(200)
        except Exception:
            pass
    page.keyboard.press("Escape")
    page.wait_for_timeout(350)


def _attach_start_frame(page, image_path: str) -> None:
    """Upload a local illustration image as the Start frame for Flow /animate."""
    img = Path(str(image_path or "").strip())
    if not img.is_file():
        raise FileNotFoundError(f"Không tìm thấy ảnh minh hoạ để chuyển thành video AI: {img}")

    start_btn = page.locator("button:visible").filter(
        has_text=re.compile(r"^Start$", re.I)
    )
    if not start_btn.count():
        # Fallback: "Add ingredients to the prompt box"
        start_btn = page.locator(
            "button[aria-label*='Add ingredients']:visible, button[aria-label='Upload']:visible"
        )
    if not start_btn.count():
        raise RuntimeError("Không thấy nút tải ảnh Start frame trên Google Flow (/animate).")

    start_btn.first.click(timeout=5000)
    page.wait_for_timeout(900)

    upload_btn = page.locator(".cdk-overlay-container button").filter(
        has_text=re.compile(r"Upload media|Upload", re.I)
    )
    if not upload_btn.count():
        raise RuntimeError("Không thấy nút 'Upload media' trong menu Start frame của Google Flow.")

    with page.expect_file_chooser(timeout=12000) as fc_info:
        upload_btn.first.click(timeout=5000)
    fc_info.value.set_files(str(img.resolve()))

    # Wait for image upload & preview attachment inside composer
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        page.wait_for_timeout(700)
        try:
            if not page.locator(".cdk-overlay-container button", has_text=re.compile(r"Upload media", re.I)).count():
                # Overlay closed; give Flow 1.5s to finish binding thumbnail
                page.wait_for_timeout(1500)
                break
        except Exception:
            break


def _detect_flow_error(page) -> str:
    """Detect fatal Flow errors (out of credits, policy block) early."""
    try:
        snippet = page.evaluate("() => (document.body.innerText || '').slice(-900)")
    except Exception:
        return ""
    low = str(snippet or "").lower()
    if any(
        tok in low
        for tok in (
            "out of credits",
            "no credits remaining",
            "not enough credits",
            "insufficient credits",
            "0 credits",
        )
    ):
        return "Tài khoản Google Flow đã hết tín dụng (credits). Nạp thêm hoặc đổi tài khoản ở Cài đặt → 🎬 Flow."
    if "violates our" in low or "against our policies" in low or "safety policies" in low:
        return "Google Flow từ chối prompt cảnh này do chính sách nội dung."
    return ""


def _download_video_url(page, video_url: str, out_path: Path) -> bool:
    """Download video bytes from an authenticated Flow URL or blob: URL."""
    tmp = out_path.with_suffix(".mp4.tmp")
    try:
        if video_url.startswith("http"):
            resp = page.request.get(video_url, timeout=90000)
            if resp.ok:
                raw = resp.body()
                if len(raw) >= MIN_VIDEO_BYTES:
                    tmp.write_bytes(raw)
                    if is_valid_video_file(str(tmp)):
                        os.replace(tmp, out_path)
                        return True
        elif video_url.startswith("blob:"):
            b64 = page.evaluate(
                """async (u) => {
                    const r = await fetch(u);
                    const buf = await r.arrayBuffer();
                    const arr = new Uint8Array(buf);
                    let bin = '';
                    for (let i = 0; i < arr.length; i += 8192) {
                        bin += String.fromCharCode(...arr.subarray(i, i + 8192));
                    }
                    return btoa(bin);
                }""",
                video_url,
            )
            raw = base64.b64decode(b64)
            if len(raw) >= MIN_VIDEO_BYTES:
                tmp.write_bytes(raw)
                if is_valid_video_file(str(tmp)):
                    os.replace(tmp, out_path)
                    return True
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return False


def _extract_and_download_newest_clip(
    page,
    out_path: Path,
    seen_urls: Set[str],
) -> str:
    """Open the newest Flow media tile, locate its <video> URL, and download MP4."""
    play_nodes = page.locator("text=play_circle")
    total = play_nodes.count()
    # All media shows newest tiles first; inspect top few to avoid re-downloading a seen clip.
    for idx in range(min(4, total)):
        try:
            play_nodes.nth(idx).click(force=True, timeout=5000)
            page.wait_for_timeout(2000)
            # Wait briefly for <video> to populate src & dimensions
            vid_url = ""
            wait_end = time.monotonic() + 12.0
            while time.monotonic() < wait_end:
                vids = page.evaluate(
                    """(ignore) => Array.from(document.querySelectorAll('video')).map(v => ({
                        src: v.src || v.currentSrc || '',
                        sources: Array.from(v.querySelectorAll('source')).map(s => s.src),
                        w: v.videoWidth || 0,
                        h: v.videoHeight || 0,
                    })).filter(v => (v.src || v.sources.length) && !v.src.includes(ignore))""",
                    _PREVIEW_VIDEO_IGNORE,
                )
                if vids:
                    cand = vids[0]["src"] or (vids[0]["sources"][0] if vids[0]["sources"] else "")
                    if cand:
                        vid_url = cand
                        break
                page.wait_for_timeout(500)

            if vid_url and vid_url not in seen_urls:
                if _download_video_url(page, vid_url, out_path):
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(500)
                    return vid_url
                # Fallback: click Download button inside modal
                dl_btn = page.locator("button[aria-label='Download']:visible")
                if dl_btn.count():
                    try:
                        with page.expect_download(timeout=45000) as dl_info:
                            dl_btn.first.click(timeout=4000)
                        dl_info.value.save_as(str(out_path))
                        if is_valid_video_file(str(out_path)):
                            page.keyboard.press("Escape")
                            page.wait_for_timeout(500)
                            return vid_url
                    except Exception:
                        pass

            page.keyboard.press("Escape")
            page.wait_for_timeout(500)
        except Exception:
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(300)
            except Exception:
                pass
    return ""


def _generate_one_scene(
    page,
    scene: Dict[str, Any],
    *,
    mode: str,
    aspect: str,
    resolution: str,
    out_path: Path,
    seen_urls: Set[str],
    timeout: float,
    cancel_event: Any,
    logger: Callable,
) -> str:
    """Submit a single scene (/video or /animate) and download the resulting MP4."""
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Đã dừng tạo Video AI theo yêu cầu.")

    use_animate = mode == "image_to_video" and bool(str(scene.get("image_path") or "").strip())
    command = "/animate" if use_animate else "/video"

    _dismiss_flow_overlays(page)
    before_play = page.locator("text=play_circle").count()

    _select_slash_command(page, command)
    if use_animate:
        _attach_start_frame(page, str(scene["image_path"]))
    _configure_flow_settings(page, aspect=aspect, resolution=resolution)

    prompt = str(scene.get("prompt") or "").strip()
    tb = page.locator("[role='textbox']").first
    tb.click(timeout=5000)
    page.keyboard.insert_text(prompt)
    page.wait_for_timeout(400)

    submit_btn = page.locator("button[aria-label='Start generation']").first
    submit_btn.click(timeout=6000)

    start_ts = time.monotonic()
    deadline = start_ts + max(30.0, float(timeout or 210.0))
    stop_seen = False

    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Đã dừng tạo Video AI theo yêu cầu.")

        # Auto-approve credit confirmation dialog if Flow shows one
        try:
            approve = page.locator("button", has_text="Always approve").or_(
                page.locator("button", has_text=re.compile(r"^Approve$", re.I))
            )
            if approve.count() and approve.first.is_visible():
                approve.first.click(timeout=2000)
                logger("Google Flow: đã tự xác nhận tạo video trong dự án.", "info")
                page.wait_for_timeout(500)
        except Exception:
            pass

        err_msg = _detect_flow_error(page)
        if err_msg:
            raise RuntimeError(err_msg)

        stop_visible = False
        try:
            stop_btn = page.locator("button[aria-label='Stop']:visible")
            stop_visible = stop_btn.count() > 0
            if stop_visible:
                stop_seen = True
        except Exception:
            pass

        now_play = 0
        try:
            now_play = page.locator("text=play_circle").count()
        except Exception:
            pass

        elapsed = time.monotonic() - start_ts
        if now_play > before_play or (stop_seen and not stop_visible and elapsed >= 8.0 and now_play > 0):
            page.wait_for_timeout(1500)
            url = _extract_and_download_newest_clip(page, out_path, seen_urls)
            if url:
                return url

        page.wait_for_timeout(2000)

    # Final attempt before timing out
    url = _extract_and_download_newest_clip(page, out_path, seen_urls)
    if url:
        return url
    raise TimeoutError(
        f"Quá thời gian chờ Google Flow ({int(timeout)}s) cho cảnh {scene.get('index')}."
    )


def generate_videos_google_flow(
    manifest_path: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    headless: Optional[bool] = None,
    timeout: float = 210.0,
    request_gap: float = 2.0,
    logger: Optional[Callable] = None,
    progress: Optional[Callable[[int, int, str], None]] = None,
    cancel_event: Any = None,
) -> Dict[str, Any]:
    """Run Playwright on ``browser_profile_flow`` to generate all missing scenes."""
    logger = logger or log
    manifest = load_flow_pack(manifest_path)
    scenes = list(manifest.get("scenes") or [])
    total = len(scenes)
    pending = [s for s in scenes if s.get("status") != "done"]
    if not pending:
        if progress:
            progress(total, total, f"Đã có đủ {total}/{total} Video AI")
        return manifest

    settings = flow_settings(cfg)
    profile = Path(settings["profile_dir"])
    if not profile.is_dir() or not any(profile.iterdir()):
        raise RuntimeError(
            "Chưa đăng nhập tài khoản Google Flow. "
            "Mở Cài đặt → 🎬 Flow → bấm 'Mở cửa sổ đăng nhập Flow' trước."
        )

    flow_cfg = (cfg or {}).get("flow") if isinstance((cfg or {}).get("flow"), dict) else {}
    run_headless = bool(flow_cfg.get("headless", True)) if headless is None else bool(headless)
    mode = str(manifest.get("mode") or "text_to_video")
    aspect = str(manifest.get("aspect") or "16:9")
    resolution = str(manifest.get("resolution") or "720p")
    folder = Path(manifest["folder"])
    seen_urls: Set[str] = {
        str(s.get("video_url") or "") for s in scenes if str(s.get("video_url") or "")
    }

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # pragma: no cover
        raise RuntimeError("Chưa cài Playwright; hãy chạy install.bat.") from exc

    logger(
        f"Google Flow AI Video ({'Ảnh → Video /animate' if mode == 'image_to_video' else 'Kịch bản → Video /video'}): "
        f"tạo {len(pending)}/{total} cảnh (x1, {aspect}, {resolution})…",
        "step",
    )

    with sync_playwright() as pw:
        try:
            context = pw.chromium.launch_persistent_context(
                str(profile),
                channel=settings["channel"] or None,
                headless=run_headless,
                locale="en-US",
                viewport={"width": 1440, "height": 900},
                accept_downloads=True,
            )
        except Exception as exc:
            text = str(exc)
            if "user data directory is already in use" in text.lower() or "exitcode=21" in text.lower():
                raise FlowProfileBusy(
                    "Hồ sơ Flow đang mở ở cửa sổ trình duyệt khác. "
                    "Hãy đóng hết cửa sổ Flow đang mở rồi bấm chạy lại."
                ) from exc
            raise

        try:
            page = context.pages[0] if context.pages else context.new_page()
            _ensure_flow_project(page, manifest, settings["url"], logger)

            done_now = int(manifest.get("ready_count") or 0)
            for scene in scenes:
                if scene.get("status") == "done":
                    continue
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("Đã dừng tạo Video AI; các clip đã xong vẫn được giữ lại.")

                idx = int(scene.get("index") or 0)
                out_path = folder / f"scene_{idx:03d}.mp4"
                label = f"Đang tạo Video AI cảnh {idx}/{total} trên Google Flow…"
                if progress:
                    progress(done_now, total, label)
                logger(label, "step")

                try:
                    vid_url = _generate_one_scene(
                        page,
                        scene,
                        mode=mode,
                        aspect=aspect,
                        resolution=resolution,
                        out_path=out_path,
                        seen_urls=seen_urls,
                        timeout=timeout,
                        cancel_event=cancel_event,
                        logger=logger,
                    )
                    seen_urls.add(vid_url)
                    scene["video_path"] = str(out_path.resolve())
                    scene["video_url"] = vid_url
                    scene["status"] = "done"
                    scene["error"] = ""
                    manifest = save_flow_pack(manifest)
                    done_now = int(manifest.get("ready_count") or 0)
                    logger(
                        f"Google Flow: xong cảnh {idx}/{total} ({out_path.name}, "
                        f"{out_path.stat().st_size / 1024 / 1024:.2f} MB).",
                        "ok",
                    )
                    if progress:
                        progress(done_now, total, f"Đã xong {done_now}/{total} Video AI (Flow)")
                    if request_gap > 0 and done_now < total:
                        page.wait_for_timeout(int(request_gap * 1000))
                except InterruptedError:
                    manifest = save_flow_pack(manifest)
                    raise
                except Exception as exc:
                    scene["status"] = "error"
                    scene["error"] = str(exc)[:260]
                    manifest = save_flow_pack(manifest)
                    logger(f"Google Flow cảnh {idx}/{total} lỗi: {str(exc)[:200]}", "warn")
                    # Stop immediately on account/credit errors instead of retrying remaining scenes
                    low_err = str(exc).lower()
                    if any(
                        tok in low_err
                        for tok in ("hết tín dụng", "credits", "chưa đăng nhập", "hồ sơ flow")
                    ):
                        raise
        finally:
            context.close()

    return load_flow_pack(manifest_path)
