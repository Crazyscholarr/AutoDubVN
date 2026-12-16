"""Transfer invariants and a real local HTTP Range/keep-alive integration."""
import hashlib
import contextvars
import json
import re
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from autodub import bilibili_direct as bili
from autodub.download_site import site_ytdlp_args


class FastDownloadTests(unittest.TestCase):
    def test_real_backup_precedes_speculative_mirrors(self):
        primary = "https://upos-sz-mirrorali.bilivideo.com/video.m4s?token=one"
        backup = "https://upos-sz-mirrorcos.bilivideo.com/backup.m4s?token=two"
        candidates = bili._candidate_urls([primary, backup])
        self.assertEqual(candidates[:2], [primary, backup])
        self.assertEqual(len(candidates), len(set(candidates)))

    def test_youtube_uses_current_default_clients_without_random_download_sleep(self):
        with patch("autodub.download_site.js_runtime_args", return_value=[]):
            args = site_ytdlp_args("https://www.youtube.com/watch?v=example")
        self.assertFalse(any("player_client" in arg for arg in args))
        self.assertNotIn("--sleep-interval", args)
        self.assertIn("--sleep-requests", args)
        self.assertIn("--remote-components", args)

    def test_dash_streams_overlap_with_one_connection_budget(self):
        stream = bili.StreamChoice("dash", 80, ("video",), ("audio",))
        barrier = threading.Barrier(2)
        calls, events = [], []

        def transfer(urls, path, headers, label, callback, start, span, **kwargs):
            calls.append((urls[0], kwargs["connection_limit"]))
            barrier.wait(timeout=3)
            callback(dict(percent=50, downloaded=50, total=100, speed=20))
            callback(dict(percent=100, downloaded=100, total=100, speed=20))

        with patch.object(bili, "_download_stream", side_effect=transfer):
            bili._download_dash(stream, "video.mp4", {}, "BV", events.append, 8)
        self.assertEqual(sorted(calls), [("audio", 2), ("video", 6)])
        percentages = [e["percent"] for e in events]
        self.assertEqual(percentages, sorted(percentages))
        self.assertEqual(percentages[-1], 97)
        data_events = [e for e in events if e.get("downloaded") is not None]
        self.assertEqual(data_events[-1]["downloaded"], 200)
        self.assertEqual(data_events[-1]["total"], 200)

    def test_single_connection_setting_stays_serial(self):
        stream = bili.StreamChoice("dash", 80, ("video",), ("audio",))
        calls = []
        with patch.object(bili, "_download_stream", side_effect=lambda *a, **kw: calls.append((a[0], kw))):
            bili._download_dash(stream, "video.mp4", {}, "BV", None, 1)
        self.assertEqual([call[0] for call in calls], [("video",), ("audio",)])
        self.assertTrue(all(call[1]["connection_limit"] == 1 for call in calls))

    def test_cancellation_context_is_restored_after_failed_download(self):
        previous, owner = threading.Event(), threading.Event()
        token = bili._DOWNLOAD_CANCEL.set(previous)
        try:
            with patch.object(bili, "active_cancel_event", return_value=owner), \
                    patch.object(bili, "_download_bilibili", side_effect=RuntimeError("metadata failed")):
                with self.assertRaisesRegex(RuntimeError, "metadata failed"):
                    bili.download_bilibili("url", "out")
            self.assertIs(bili._DOWNLOAD_CANCEL.get(), previous)
            owner.set()
            with patch.object(bili, "active_cancel_event", return_value=owner), \
                    patch.object(bili, "_download_bilibili") as transfer:
                with self.assertRaises(InterruptedError):
                    bili.download_bilibili("url", "out")
                transfer.assert_not_called()
            self.assertIs(bili._DOWNLOAD_CANCEL.get(), previous)
        finally:
            bili._DOWNLOAD_CANCEL.reset(token)

    def test_cancelled_metadata_does_not_try_other_api_endpoints(self):
        with patch.object(bili, "_json_get", side_effect=InterruptedError("cancelled")) as load:
            with self.assertRaises(InterruptedError):
                bili._view_info("BV1234567890", "url", None)
        self.assertEqual(load.call_count, 1)

    def test_parallel_jobs_keep_their_proxy_and_cancel_events(self):
        barrier = threading.Barrier(2)
        events = [threading.Event(), threading.Event()]

        def run_job(index):
            old_proxy = bili.set_download_proxy(f"http://127.0.0.1:{8000 + index}")
            token = bili._DOWNLOAD_CANCEL.set(events[index])
            try:
                def transfer():
                    barrier.wait(timeout=3)
                    return bili._CDNPool([bili.Probe("url", 1, True, "video/mp4")]).proxy, bili._DOWNLOAD_CANCEL.get()

                with ThreadPoolExecutor(max_workers=1) as pool:
                    return pool.submit(contextvars.copy_context().run, transfer).result()
            finally:
                bili._DOWNLOAD_CANCEL.reset(token)
                bili.set_download_proxy(old_proxy)

        with ThreadPoolExecutor(max_workers=2) as pool:
            actual = list(pool.map(run_job, range(2)))
        self.assertEqual(actual, [("http://127.0.0.1:8000", events[0]),
                                  ("http://127.0.0.1:8001", events[1])])

    def test_dash_failure_stops_sibling_without_cancelling_job(self):
        stream = bili.StreamChoice("dash", 80, ("video",), ("audio",))
        barrier = threading.Barrier(2)
        owner, stopped = threading.Event(), threading.Event()
        token = bili._DOWNLOAD_CANCEL.set(owner)

        def transfer(urls, *args, **kwargs):
            barrier.wait(timeout=3)
            if urls == ("video",):
                raise bili.RangeDownloadError("broken video")
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                try:
                    bili._check_cancelled()
                except InterruptedError:
                    stopped.set()
                    raise
                time.sleep(.01)
            self.fail("Sibling stream continued after the video failed")

        try:
            with patch.object(bili, "_download_stream", side_effect=transfer):
                with self.assertRaisesRegex(bili.RangeDownloadError, "broken video"):
                    bili._download_dash(stream, "video.mp4", {}, "BV", None, 8)
            self.assertTrue(stopped.is_set())
            self.assertFalse(owner.is_set())
            self.assertIs(bili._DOWNLOAD_CANCEL.get(), owner)
        finally:
            bili._DOWNLOAD_CANCEL.reset(token)

    def test_cancel_after_first_block_keeps_resume_and_stops_new_ranges(self):
        payload, event = b"a" * 12288, threading.Event()
        token = bili._DOWNLOAD_CANCEL.set(event)

        def progress(info):
            if info.get("downloaded", 0) >= 4096:
                event.set()

        try:
            with tempfile.TemporaryDirectory() as folder, patch.object(bili, "_CHUNK", 4096):
                path = str(Path(folder) / "stream.part")
                with patch.object(bili, "_fetch_range_retry", side_effect=lambda u, h, a, b: payload[a:b + 1]) as fetch:
                    with self.assertRaises(InterruptedError):
                        bili._download_ranges(["cdn"], {}, path, len(payload), "video", progress, 0, 100, window=1)
                    self.assertEqual(fetch.call_count, 1)
                saved = json.loads(Path(path + ".json").read_text())["chunks"]
                self.assertEqual([rec["start"] for rec in saved], [0])
                event.clear()
                with patch.object(bili, "_fetch_range_retry", side_effect=lambda u, h, a, b: payload[a:b + 1]) as fetch:
                    bili._download_ranges(["cdn"], {}, path, len(payload), "video", None, 0, 100, window=1)
                    self.assertEqual(fetch.call_count, 2)
                self.assertEqual(Path(path).read_bytes(), payload)
        finally:
            bili._DOWNLOAD_CANCEL.reset(token)

    def test_range_checkpoint_batches_writes_without_losing_resume(self):
        payload = bytes(range(256)) * 256
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "stream.part")
            with patch.object(bili, "_CHUNK", 4096), \
                    patch.object(bili, "_CHECKPOINT_INTERVAL", 60), \
                    patch.object(bili, "_fetch_range_retry", side_effect=lambda u, h, a, b: payload[a:b + 1]), \
                    patch.object(bili, "_save_integrity", wraps=bili._save_integrity) as save:
                digest = bili._download_ranges(["cdn"], {}, path, len(payload), "video", None, 0, 100, window=3)
                # Initial checkpoint and final checkpoint, not 16 manifest rewrites.
                self.assertEqual(save.call_count, 2)
                records = json.loads(Path(path + ".json").read_text())["chunks"]
                self.assertEqual(len(records), 16)
                with patch.object(bili, "_fetch_range_retry") as fetch:
                    resumed = bili._download_ranges(["cdn"], {}, path, len(payload), "video", None, 0, 100)
                    fetch.assert_not_called()
                self.assertEqual(resumed, digest)
            self.assertEqual(digest, hashlib.sha256(payload).hexdigest())
            self.assertEqual(Path(path).read_bytes(), payload)

    def test_failed_range_saves_other_inflight_chunks_and_resumes_only_missing(self):
        payload = b"a" * 4096 + b"b" * 4096 + b"c" * 4096
        barrier = threading.Barrier(3)

        def partial(urls, headers, start, end):
            barrier.wait(timeout=3)
            if start == 4096:
                raise bili.RangeDownloadError("temporary failure")
            return payload[start:end + 1]

        with tempfile.TemporaryDirectory() as folder, patch.object(bili, "_CHUNK", 4096):
            path = str(Path(folder) / "stream.part")
            with patch.object(bili, "_fetch_range_retry", side_effect=partial):
                with self.assertRaises(bili.RangeDownloadError):
                    bili._download_ranges(["cdn"], {}, path, len(payload), "video", None, 0, 100, window=3)
            saved = json.loads(Path(path + ".json").read_text())["chunks"]
            self.assertEqual(sorted(rec["start"] for rec in saved), [0, 8192])
            with patch.object(bili, "_fetch_range_retry", side_effect=lambda u, h, a, b: payload[a:b + 1]) as fetch:
                bili._download_ranges(["cdn"], {}, path, len(payload), "video", None, 0, 100, window=3)
                self.assertEqual(fetch.call_count, 1)
                self.assertEqual(fetch.call_args.args[2:], (4096, 8191))
            self.assertEqual(Path(path).read_bytes(), payload)

    def test_corrupt_resumed_block_is_downloaded_again(self):
        payload = b"a" * 8192
        with tempfile.TemporaryDirectory() as folder, patch.object(bili, "_CHUNK", 4096):
            path = str(Path(folder) / "stream.part")
            with patch.object(bili, "_fetch_range_retry", side_effect=lambda u, h, a, b: payload[a:b + 1]):
                bili._download_ranges(["cdn"], {}, path, len(payload), "video", None, 0, 100)
            with open(path, "r+b") as handle:
                handle.seek(4096)
                handle.write(b"corrupt")
            with patch.object(bili, "_fetch_range_retry", side_effect=lambda u, h, a, b: payload[a:b + 1]) as fetch:
                bili._download_ranges(["cdn"], {}, path, len(payload), "video", None, 0, 100)
                self.assertEqual(fetch.call_count, 1)
                self.assertEqual(fetch.call_args.args[2:], (4096, 8191))
            self.assertEqual(Path(path).read_bytes(), payload)


class HTTPRangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = bytes(range(256)) * 512
        cls.large_payload = bytes(range(256)) * 4096
        cls.requests = []
        cls.lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def handle(self):
                try:
                    super().handle()
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                    # Invalid-range tests deliberately close unread responses.
                    pass

            def do_GET(self):
                match = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
                start, end = map(int, match.groups())
                payload = cls.large_payload if self.path.startswith("/truncate") else cls.payload
                end = min(end, len(payload) - 1)
                body = payload[start:end + 1]
                truncate = self.path.startswith("/truncate") and len(body) > 256 * 1024
                with cls.lock:
                    cls.requests.append((self.path, self.client_address[1], start, end))
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                offset = start + 1 if self.path == "/bad-offset" else start
                self.send_header("Content-Range", f"bytes {offset}-{end}/{len(payload)}")
                self.send_header("ETag", '"stable"')
                if truncate:
                    self.send_header("Connection", "close")
                    self.close_connection = True
                    body = body[:65536]
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                    pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def probe(self, route):
        return bili.Probe(self.url + route, len(self.payload), True, "video/mp4",
                          10 * 1024 * 1024, "sample", '"stable"')

    def test_multiple_ranges_reuse_tcp_connection_and_keep_exact_bytes(self):
        pool = bili._CDNPool([self.probe("/reuse")])
        try:
            with tempfile.TemporaryDirectory() as folder, patch.object(bili, "_CHUNK", 8192):
                path = str(Path(folder) / "stream.part")
                digest = bili._download_ranges(pool, {}, path, len(self.payload), "video", None, 0, 100, window=1)
                self.assertEqual(Path(path).read_bytes(), self.payload)
                self.assertEqual(digest, hashlib.sha256(self.payload).hexdigest())
            rows = [row for row in self.requests if row[0] == "/reuse"]
            self.assertEqual(len(rows), 16)
            self.assertEqual(len({row[1] for row in rows}), 1)
        finally:
            pool.close()
        self.assertEqual(pool.sessions, [])

    def test_wrong_content_range_is_never_accepted(self):
        pool = bili._CDNPool([self.probe("/bad-offset")])
        try:
            with self.assertRaises(bili.RangeDownloadError):
                bili._fetch_range_retry(pool, {}, 0, 8191)
            self.assertIn(self.url + "/bad-offset", pool.disabled)
        finally:
            pool.close()

    def test_truncated_response_recovers_using_verified_small_ranges(self):
        probe = bili.Probe(self.url + "/truncate", len(self.large_payload), True,
                           "video/mp4", 10 * 1024 * 1024, "sample", '"stable"')
        pool = bili._CDNPool([probe])
        try:
            data = bili._fetch_range_retry(pool, {}, 0, len(self.large_payload) - 1)
            self.assertEqual(data, self.large_payload)
            rows = [row for row in self.requests if row[0] == "/truncate"]
            self.assertEqual(len(rows), 5)
            self.assertTrue(all(end - start + 1 == 256 * 1024 for _, _, start, end in rows[1:]))
        finally:
            pool.close()

    def test_explicit_proxy_is_used_by_range_workers(self):
        target = "http://media.invalid/proxy-stream"
        previous = bili.set_download_proxy(self.url)
        pool = bili._CDNPool([bili.Probe(target, len(self.payload), True, "video/mp4",
                                        10 * 1024 * 1024, "sample", '"stable"')])
        try:
            with tempfile.TemporaryDirectory() as folder, patch.object(bili, "_CHUNK", 8192):
                path = str(Path(folder) / "stream.part")
                bili._download_ranges(pool, {}, path, len(self.payload), "video", None, 0, 100, window=2)
                self.assertEqual(Path(path).read_bytes(), self.payload)
            rows = [row for row in self.requests if row[0] == target]
            self.assertEqual(len(rows), 16)
            self.assertLessEqual(len({row[1] for row in rows}), 2)
        finally:
            pool.close()
            bili.set_download_proxy(previous)

    def test_next_block_remembers_short_range_without_another_failed_large_request(self):
        route = "/truncate-repeat"
        probe = bili.Probe(self.url + route, len(self.large_payload), True,
                           "video/mp4", 10 * 1024 * 1024, "sample", '"stable"')
        events = []
        pool = bili._CDNPool([probe], events.append)
        half = len(self.large_payload) // 2
        try:
            first = bili._fetch_range_retry(pool, {}, 0, half - 1)
            second = bili._fetch_range_retry(pool, {}, half, len(self.large_payload) - 1)
            self.assertEqual(first + second, self.large_payload)
            rows = [row for row in self.requests if row[0] == route]
            sizes = [end - start + 1 for _, _, start, end in rows]
            self.assertEqual(sizes, [half] + [256 * 1024] * 4)
            self.assertEqual(sum(e.get("event") == "range_split" for e in events), 1)
            other = self.probe("/unaffected")
            self.assertIsNone(pool.range_limit(other))
        finally:
            pool.close()


if __name__ == "__main__":
    unittest.main()
