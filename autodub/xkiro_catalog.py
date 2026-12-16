"""Public Xkiro chat catalog, with an offline snapshot for the model picker."""
from __future__ import annotations

import json
import threading
import urllib.request
from datetime import datetime, timezone

from .providers import XKIRO_DEFAULT_BASE_URL
from ._xkiro_snapshot import SNAPSHOT_DATE, SNAPSHOT_MODELS

_LOCK = threading.Lock()
_catalog = {"models": SNAPSHOT_MODELS, "source": "snapshot", "updated_at": SNAPSHOT_DATE}


def parse_free_models(payload: dict) -> list:
    """Use access_tier, not the :free suffix (many free IDs have no suffix)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Catalog Xkiro không đúng định dạng.")
    models = {}
    for row in payload["data"]:
        if not isinstance(row, dict):
            continue
        model_id = row.get("id")
        if (not isinstance(model_id, str) or not model_id.strip()
                or row.get("access_tier") != "free"
                or row.get("modality", "chat") != "chat"):
            continue
        model_id = model_id.strip()
        models[model_id] = {
            "id": model_id,
            "label": str(row.get("display_name") or model_id),
            "provider": model_id.split("/", 1)[0],
        }
    if not models:
        raise ValueError("Catalog Xkiro không có model chat miễn phí; giữ danh sách đã có.")
    return sorted(models.values(), key=lambda row: (row["provider"], row["label"].lower()))


def get_catalog(refresh: bool = False) -> dict:
    global _catalog
    if refresh:
        # This endpoint is public. No user API key or translation text is needed.
        req = urllib.request.Request(
            XKIRO_DEFAULT_BASE_URL + "/models",
            headers={"Accept": "application/json", "User-Agent": "AutoDubVN/1.0"})
        with urllib.request.urlopen(req, timeout=15) as response:
            models = parse_free_models(json.load(response))
        with _LOCK:
            _catalog = {"models": models, "source": "live",
                        "updated_at": datetime.now(timezone.utc).isoformat()}
    with _LOCK:
        return {**_catalog, "models": [dict(row) for row in _catalog["models"]]}
