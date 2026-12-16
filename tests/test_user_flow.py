"""User-flow regressions: queue batch run, launcher discovery, voice names, cache scan."""
import os
import tempfile
import unittest
from unittest.mock import patch

from autodub.server import pipeline
from autodub.server.state import STATE, _LOCK


class QueueBatchTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.files = []
        for name in ("a.mp4", "b.mp4", "c.mp4"):
            path = os.path.join(self.folder.name, name)
            open(path, "wb").close()
            self.files.append(path)
        with _LOCK:
            self.saved = (list(STATE["queue"]), STATE["running"], STATE.get("batch"))
            STATE["queue"] = [
                dict(id=1, name="a", path=self.files[0], status="chờ"),
                dict(id=2, name="b", path=self.files[1], status="xong"),
                dict(id=3, name="c", path=self.files[2], status="lỗi"),
                dict(id=4, name="d", path="", status="đang tải"),
                dict(id=5, name="e", path=os.path.join(self.folder.name, "missing.mp4"), status="chờ"),
            ]
            STATE["running"] = False
            STATE["batch"] = None

    def tearDown(self):
        with _LOCK:
            STATE["queue"], STATE["running"], STATE["batch"] = self.saved
        self.folder.cleanup()

    def test_candidates_skip_finished_downloading_and_missing_files(self):
        self.assertEqual(pipeline.batch_candidates(), [1, 3])
        self.assertEqual(pipeline.batch_candidates([3, 2]), [3])

    def test_batch_runs_in_order_and_continues_after_a_failure(self):
        calls, seen_batch = [], []

        def fake_run(jid, steps):
            calls.append((jid, tuple(steps)))
            seen_batch.append(dict(STATE["batch"]))
            if jid == 1:
                raise RuntimeError("boom")
            return {"status": "REVIEW_REQUIRED"} if jid == 3 else None

        with patch.object(pipeline, "run_pipeline", side_effect=fake_run), \
                patch.object(pipeline, "_log"):
            result = pipeline.run_queue_batch([1, 3], ["asr", "translate", "tts", "render"])
        self.assertEqual([c[0] for c in calls], [1, 3])
        self.assertEqual([r["status"] for r in result["results"]], ["error", "REVIEW_REQUIRED"])
        self.assertEqual([(b["index"], b["total"]) for b in seen_batch], [(1, 2), (2, 2)])
        self.assertFalse(STATE["running"])
        self.assertIsNone(STATE["batch"])

    def test_cancel_stops_the_remaining_queue(self):
        import threading
        event = threading.Event()

        def fake_run(jid, steps):
            event.set()  # user pressed Cancel during the first video
            return None

        with patch("autodub.server.state.current_cancel_event", return_value=event), \
                patch.object(pipeline, "run_pipeline", side_effect=fake_run) as run, \
                patch.object(pipeline, "_log"):
            with self.assertRaises(InterruptedError):
                pipeline.run_queue_batch([1, 3], ["asr"])
        self.assertEqual(run.call_count, 1)
        self.assertFalse(STATE["running"])


class LauncherTests(unittest.TestCase):
    def test_finds_project_root_from_root_dist_or_gui(self):
        from gui.launcher import find_project_root, find_python
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for start in (root, os.path.join(root, "gui"), os.path.join(root, "build", "dist")):
            self.assertEqual(os.path.normcase(find_project_root(start)), os.path.normcase(root))
        with tempfile.TemporaryDirectory() as empty:
            self.assertIsNone(find_project_root(empty))
            self.assertIsNone(find_python(empty))


class VoiceLabelTests(unittest.TestCase):
    def test_placeholder_catalog_names_become_readable(self):
        from autodub.tts.timeline import friendly_voice_label
        self.assertEqual(friendly_voice_label("Quên Tên Tự Test", "multi_female_tianmeijieshuo_uranus_bigtts"),
                         "Nữ ngọt ngào thuyết minh")
        self.assertEqual(friendly_voice_label("Ban Mai", "multi_female_yangguangnv_uranus_bigtts"), "Ban Mai")
        self.assertEqual(friendly_voice_label("", "BV999_streaming"), "BV999_streaming")


class CacheScanTests(unittest.TestCase):
    def test_counts_only_tmp_folders_under_output(self):
        from autodub.server.cache_api import inspect_cache
        with tempfile.TemporaryDirectory() as root:
            for rel, size in (("output/film/_tmp/a.wav", 10), ("output/film/_tmp/sub/b.wav", 5),
                              ("output/film/film.vietsub_dub.mp4", 100), ("_tmp/x.bin", 7)):
                path = os.path.join(root, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(b"0" * size)
            temp = next(g for g in inspect_cache(root)["groups"] if g["id"] == "temp")
            self.assertEqual((temp["files"], temp["bytes"]), (3, 22))


class FlowAccountTests(unittest.TestCase):
    def test_parses_account_button_and_credits(self):
        from autodub.flow_web import parse_account_label, parse_credits
        self.assertEqual(parse_account_label("Tài khoản Google: johar lulu (lulu@gmail.com)"),
                         {"name": "johar lulu", "email": "lulu@gmail.com"})
        self.assertEqual(parse_account_label("Google Account: A B (a.b@x.org)")["email"], "a.b@x.org")
        self.assertEqual(parse_account_label("Lựa chọn khác"), {})
        self.assertEqual(parse_credits("25.000 tín dụng Google Flow"), "25.000")
        self.assertEqual(parse_credits("50 credits"), "50")

    def test_dedicated_profile_status_and_safe_reset(self):
        from autodub import flow_web
        with tempfile.TemporaryDirectory() as root:
            fake_root = type(flow_web.PROJECT_ROOT)(root)
            with patch.object(flow_web, "PROJECT_ROOT", fake_root):
                cfg = {"flow": {"browser_profile": "browser_profile_flow"}}
                status = flow_web.flow_account_status(cfg)
                self.assertFalse(status["profile_exists"])
                self.assertIsNone(status["logged_in"])
                profile = os.path.join(root, "browser_profile_flow")
                os.makedirs(profile)
                flow_web._save_status(profile, {"logged_in": True, "email": "u@x.com",
                                                "name": "U", "credits": "100"})
                status = flow_web.flow_account_status(cfg)
                self.assertTrue(status["logged_in"])
                self.assertEqual(status["email"], "u@x.com")
                flow_web.reset_flow_profile(cfg)
                self.assertFalse(os.path.exists(profile))
                with self.assertRaises(ValueError):
                    flow_web.reset_flow_profile({"flow": {"browser_profile": os.path.join(root, "..", "other")}})


if __name__ == "__main__":
    unittest.main()
