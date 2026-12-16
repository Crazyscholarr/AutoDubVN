import io
import unittest
from unittest.mock import patch

from autodub import xkiro_catalog as catalog
from autodub.providers import api_params_for_provider


class XkiroCatalogTests(unittest.TestCase):
    def test_free_tier_without_suffix_and_exclude_paid_or_non_chat(self):
        rows = [
            {"id": "deepseek/model", "access_tier": "free", "modality": "chat"},
            {"id": "qwen/model:free", "access_tier": "paid", "modality": "chat"},
            {"id": "image/model", "access_tier": "free", "modality": "image"},
            {"id": "unknown/model:free", "modality": "chat"},
            None, {"id": [], "access_tier": "free"},
        ]
        self.assertEqual([r["id"] for r in catalog.parse_free_models({"data": rows})],
                         ["deepseek/model"])

    def test_snapshot_is_unique_and_selected_id_reaches_translation(self):
        rows = catalog.get_catalog()["models"]
        self.assertGreater(len(rows), 2)
        self.assertEqual(len(rows), len({r["id"] for r in rows}))
        for row in rows:
            params = api_params_for_provider({"xkiro_model": row["id"]}, "xkiro")
            self.assertEqual(params[1], row["id"])

    def test_failed_or_empty_refresh_preserves_catalog(self):
        before = catalog.get_catalog()
        with patch.object(catalog.urllib.request, "urlopen", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                catalog.get_catalog(refresh=True)
        with patch.object(catalog.urllib.request, "urlopen", return_value=io.BytesIO(b'{"data":[]}')):
            with self.assertRaises(ValueError):
                catalog.get_catalog(refresh=True)
        self.assertEqual(catalog.get_catalog(), before)

    def test_refresh_replaces_snapshot_and_returns_defensive_copy(self):
        previous = catalog._catalog
        self.addCleanup(setattr, catalog, "_catalog", previous)
        body = b'{"data":[{"id":"new/model","access_tier":"free","modality":"chat"}]}'
        with patch.object(catalog.urllib.request, "urlopen", return_value=io.BytesIO(body)):
            result = catalog.get_catalog(refresh=True)
        self.assertEqual(result["source"], "live")
        result["models"][0]["id"] = "mutated"
        self.assertEqual(catalog.get_catalog()["models"][0]["id"], "new/model")


if __name__ == "__main__":
    unittest.main()
