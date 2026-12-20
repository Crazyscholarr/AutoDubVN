"""Tests for cookie-free, watermark-free Douyin direct downloader."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from autodub import douyin_direct, downloader


def _fake_mp4_bytes(size: int = 60_000) -> bytes:
    header = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2mp41"
    return header + b"\xab" * max(0, size - len(header))


def test_is_douyin_url_and_id_extraction():
    assert douyin_direct.is_douyin_url("https://www.douyin.com/video/7718653507527511347")
    assert douyin_direct.is_douyin_url("https://v.douyin.com/iRNBho6u/")
    assert douyin_direct.is_douyin_url("https://www.iesdouyin.com/share/video/7718653507527511347/")
    assert not douyin_direct.is_douyin_url("https://www.bilibili.com/video/BV1xx411c7mD")

    assert douyin_direct.extract_douyin_video_id(
        "https://www.douyin.com/video/7718653507527511347", follow_redirects=False
    ) == "7718653507527511347"
    assert douyin_direct.extract_douyin_video_id(
        "https://www.douyin.com/jingxuan?modal_id=7718653507527511347", follow_redirects=False
    ) == "7718653507527511347"
    assert douyin_direct.extract_douyin_video_id(
        "https://www.iesdouyin.com/share/video/7718653507527511347/?region=CN", follow_redirects=False
    ) == "7718653507527511347"
    assert douyin_direct.extract_douyin_video_id(
        "https://www.douyin.com/note/7718653507527511347", follow_redirects=False
    ) == "7718653507527511347"


def test_parse_router_data_handles_nested_braces_and_script_text():
    payload = {
        "loaderData": {
            "video_(id)/page": {
                "videoInfoRes": {
                    "item_list": [
                        {
                            "desc": "Test {braces} </script> title",
                            "video": {
                                "play_addr": {
                                    "url_list": [
                                        "https://aweme.snssdk.com/aweme/v1/playwm/?ratio=720p&video_id=abc123"
                                    ]
                                }
                            },
                        }
                    ]
                }
            }
        }
    }
    html = f"<html><script>window._ROUTER_DATA = {json.dumps(payload)}</script></html>"
    parsed = douyin_direct.parse_router_data(html)
    item, reason = douyin_direct._extract_item_from_router(parsed)
    assert reason == ""
    assert item is not None
    assert item["desc"] == "Test {braces} </script> title"


def test_build_candidate_streams_prefers_watermark_free_and_requested_quality():
    video_obj = {
        "play_addr": {
            "url_list": [
                "https://aweme.snssdk.com/aweme/v1/playwm/?line=0&ratio=720p&video_id=v0d00fg1"
            ]
        }
    }
    best = douyin_direct.build_candidate_streams(video_obj, quality="best")
    assert best[0][2] is True  # watermark-free first
    assert "/play/" in best[0][0]
    assert "ratio=1080p" in best[0][0]
    assert best[-1][2] is False  # watermarked URL only as last resort

    q720 = douyin_direct.build_candidate_streams(video_obj, quality="720")
    assert "ratio=720p" in q720[0][0]
    assert q720[0][2] is True

    q480 = douyin_direct.build_candidate_streams(video_obj, quality="480")
    assert "ratio=540p" in q480[0][0]


def test_safe_douyin_filename_strips_illegal_windows_chars():
    name = douyin_direct.safe_douyin_filename('《测试》: "a/b\\c*d?"   ... ', "7718653507527511347")
    assert name.endswith(" [7718653507527511347].mp4")
    for ch in '<>:"/\\|?*':
        assert ch not in name


def test_download_stream_resumes_with_range_and_rejects_html(tmp_path: Path):
    payload = _fake_mp4_bytes(80_000)
    calls = []

    class _FakeResp:
        def __init__(self, status_code, headers, chunks, url="https://cdn.douyinvod.com/v.mp4"):
            self.status_code = status_code
            self.headers = headers
            self._chunks = chunks
            self.url = url

        def iter_content(self, chunk_size=65536):
            for c in self._chunks:
                yield c

        def close(self):
            pass

    def _fake_get(url, headers=None, **kwargs):
        rng = (headers or {}).get("Range", "")
        calls.append(rng)
        if not rng:
            # Truncate mid-stream at 40_000 bytes to force Range resume
            return _FakeResp(
                200,
                {"Content-Type": "video/mp4", "Content-Length": str(len(payload))},
                [payload[:40_000]],
            )
        assert rng == "bytes=40000-"
        return _FakeResp(
            206,
            {
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes 40000-{len(payload)-1}/{len(payload)}",
                "Content-Length": str(len(payload) - 40_000),
            },
            [payload[40_000:]],
        )

    out_file = str(tmp_path / "video.mp4")
    progress_events = []
    with patch("autodub.douyin_direct.requests.get", side_effect=_fake_get):
        saved, nbytes = douyin_direct._download_stream_to_file(
            "https://aweme.snssdk.com/aweme/v1/play/?video_id=x",
            out_file,
            video_id="7718653507527511347",
            quality_label="1080P",
            progress_callback=progress_events.append,
        )
    assert saved == out_file
    assert nbytes == len(payload)
    assert Path(out_file).read_bytes() == payload
    assert calls == ["", "bytes=40000-"]
    assert progress_events and progress_events[-1]["downloaded"] == len(payload)

    # HTML error payload disguised with HTTP 200 must be rejected
    html_resp = _FakeResp(200, {"Content-Type": "text/html"}, [b"<html>blocked</html>"])
    with patch("autodub.douyin_direct.requests.get", return_value=html_resp):
        with pytest.raises(RuntimeError, match="không phải video"):
            douyin_direct._download_stream_to_file(
                "https://aweme.snssdk.com/aweme/v1/play/?video_id=x",
                str(tmp_path / "bad.mp4"),
                video_id="1",
                quality_label="1080P",
            )


def test_download_video_uses_douyin_direct_without_touching_ytdlp(tmp_path: Path):
    fake_mp4 = tmp_path / "clip [7718653507527511347].mp4"
    fake_mp4.write_bytes(_fake_mp4_bytes(50_000))

    with (
        patch("autodub.douyin_direct.download_douyin", return_value=(str(fake_mp4), "1080P", "không logo")) as m_direct,
        patch.object(downloader, "run") as m_ytdlp,
        patch.object(downloader, "ffprobe_video_size", return_value=(1920, 1080)),
        patch.object(downloader, "ffprobe_has_stream", return_value=True),
        patch.object(downloader, "ffprobe_is_blank_video", return_value=False),
        patch.object(downloader, "ffprobe_video_codec", return_value=("h264", "yuv420p")),
        patch.object(downloader, "ffprobe_audio_codec", return_value="aac"),
    ):
        res = downloader.download_video(
            "https://www.douyin.com/video/7718653507527511347",
            str(tmp_path),
            quality="best",
            cookies_from_browser="edge:Default",
        )
    assert Path(res).resolve() == fake_mp4.resolve()
    assert m_direct.call_count == 1
    assert m_ytdlp.call_count == 0


def test_douyin_direct_respects_cancel_event(tmp_path: Path):
    ev = threading.Event()
    ev.set()
    with patch("autodub.douyin_direct.active_cancel_event", return_value=ev):
        with pytest.raises(InterruptedError):
            douyin_direct.fetch_douyin_video_info("https://www.douyin.com/video/7718653507527511347")
