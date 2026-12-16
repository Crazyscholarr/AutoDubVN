import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from autodub.server.cache_api import clean_cache, inspect_cache, _safe
from autodub.server.job_manager import JobManager


class CacheTests(unittest.TestCase):
    def test_cleanup_preserves_outputs_models_and_unselected_cache(self):
        with tempfile.TemporaryDirectory() as root:
            files = ["output/movie/_tmp/audio16k.wav", "_tmp/dialogue/checkpoint.json",
                     "cache/media/hash/asr.wav", "output/movie/final.mp4",
                     "output/movie/movie.srt", "output/movie/movie.project.json",
                     "models/weights.bin", "downloads/source.mp4"]
            for name in files:
                path = Path(root, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"test")
            self.assertEqual(sum(g["bytes"] for g in inspect_cache(root)["groups"]), 12)
            self.assertEqual(clean_cache(["temp"], root)["bytes"], 8)
            for name in files[2:]:
                self.assertTrue(Path(root, name).exists(), name)
            self.assertEqual(clean_cache(["media"], root)["files"], 1)
            self.assertEqual(clean_cache(["temp", "media"], root)["files"], 0)

    def test_invalid_category_and_locked_file(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "_tmp", "asr.wav")
            path.parent.mkdir()
            path.write_bytes(b"test")
            with self.assertRaises(ValueError):
                clean_cache(["../../"], root)
            with patch("autodub.server.cache_api.os.remove", side_effect=PermissionError("locked")):
                result = clean_cache(["temp"], root)
            self.assertEqual(result["files"], 0)
            self.assertEqual(result["failed_count"], 1)
            self.assertTrue(path.exists())

    def test_symlink_is_not_followed(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            Path(outside, "keep.wav").write_bytes(b"keep")
            try:
                os.symlink(outside, Path(root, "_tmp"), target_is_directory=True)
            except OSError:
                self.skipTest("Symlink privilege unavailable")
            self.assertEqual(clean_cache(["temp"], root)["files"], 0)
            self.assertTrue(Path(outside, "keep.wav").exists())

    def test_maintenance_blocks_submission_and_releases_on_error(self):
        with tempfile.TemporaryDirectory() as root:
            manager = JobManager(str(Path(root, "jobs.json")))
            try:
                with self.assertRaisesRegex(RuntimeError, "test"):
                    with manager.maintenance():
                        with self.assertRaises(ValueError):
                            manager.submit(lambda: None, name="blocked")
                        raise RuntimeError("test")
                with manager.maintenance():
                    pass
            finally:
                manager.shutdown()

    def test_windows_junction_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            with patch("autodub.server.cache_api.os.lstat",
                       return_value=SimpleNamespace(st_mode=0o40755, st_file_attributes=0x400)):
                self.assertFalse(_safe(root, os.path.join(root, "_tmp")))

    def test_active_job_blocks_cleanup(self):
        with tempfile.TemporaryDirectory() as root:
            manager = JobManager(str(Path(root, "jobs.json")))
            release = threading.Event()
            try:
                manager.submit(lambda: release.wait(5), name="working")
                with self.assertRaises(ValueError):
                    with manager.maintenance():
                        self.fail("Must not enter cleanup with an active job")
            finally:
                release.set()
                manager.shutdown()


if __name__ == "__main__":
    unittest.main()
