"""The model catalog (GET /v1/models) and the API key lookup.

Model ids, limits and prices change all the time, so they are never written into the nodes: the catalog is read
from the API, kept for the session, saved next to the node for the next start, and only when both fail does the
bundled fallback list fill the dropdowns so the UI can load offline.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Optional

from .client import TikiAPIError, TikiClient

log = logging.getLogger("comfyui-tikiapi")

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
NODE_DIR = os.path.dirname(PACKAGE_DIR)
FALLBACK_FILE = os.path.join(PACKAGE_DIR, "fallback_models.json")
CACHE_FILE = os.path.join(NODE_DIR, "models_cache.json")
KEY_FILES = ("tikiapi_key.txt", ".tikiapi_key")
CONFIG_FILE = "tikiapi_config.json"

SESSION_TTL = 3600.0  # a browser refresh of node definitions after an hour picks up new models
STARTUP_TIMEOUT = 6.0

_lock = threading.Lock()
_cache: dict = {"models": None, "at": 0.0, "source": None}


# --- API key ---------------------------------------------------------------------------------------------------


def find_api_key(explicit: Optional[str] = None, node_dir: str = NODE_DIR) -> Optional[str]:
    """The key from (1) the node's api_key input, (2) TIKIAPI_API_KEY, (3) tikiapi_key.txt or tikiapi_config.json
    next to the node. Returns None when there is none. The key is never logged."""
    if explicit and explicit.strip():
        return explicit.strip()
    env = os.environ.get("TIKIAPI_API_KEY", "").strip()
    if env:
        return env
    for name in KEY_FILES:
        path = os.path.join(node_dir, name)
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#"):
                            return line
            except OSError:
                pass
    path = os.path.join(node_dir, CONFIG_FILE)
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                key = (json.load(f) or {}).get("api_key", "")
            if isinstance(key, str) and key.strip():
                return key.strip()
        except (OSError, ValueError, AttributeError):
            pass
    return None


# --- catalog ---------------------------------------------------------------------------------------------------


def _read_json(path: str) -> Optional[list]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data = data.get("data")
        if isinstance(data, list) and data:
            return [m for m in data if isinstance(m, dict) and m.get("id")]
    except (OSError, ValueError):
        pass
    return None


def _write_cache(models: list, path: str) -> None:
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"saved_at": int(time.time()), "data": models}, f)
        os.replace(tmp, path)
    except OSError as e:
        log.debug("TikiAPI: could not save the model cache: %s", e)


def get_models(
    *,
    client: Optional[TikiClient] = None,
    force: bool = False,
    timeout: float = STARTUP_TIMEOUT,
    cache_file: str = CACHE_FILE,
    fallback_file: str = FALLBACK_FILE,
) -> list:
    """The catalog for dropdowns: live, else the saved copy, else the bundled fallback. Never raises."""
    with _lock:
        fresh = _cache["models"] is not None and time.monotonic() - _cache["at"] < SESSION_TTL
        if fresh and not force and _cache["source"] == "live":
            return _cache["models"]
        try:
            models = (client or TikiClient(find_api_key())).list_models(timeout=timeout)
            if models:
                _cache.update(models=models, at=time.monotonic(), source="live")
                _write_cache(models, cache_file)
                return models
        except TikiAPIError as e:
            log.warning("TikiAPI: could not load the model list (%s); using the saved list.", e.message)
        if _cache["models"] is not None and not force:
            return _cache["models"]
        for source, path in (("saved", cache_file), ("fallback", fallback_file)):
            models = _read_json(path)
            if models:
                # retry live on the next call soon rather than after an hour
                _cache.update(models=models, at=time.monotonic() - SESSION_TTL + 60, source=source)
                return models
        _cache.update(models=[], at=time.monotonic() - SESSION_TTL + 60, source="none")
        return []


def live_models(client: TikiClient) -> list:
    """The catalog to validate an order against: always the live one (from the session cache if recent)."""
    with _lock:
        if _cache["source"] == "live" and time.monotonic() - _cache["at"] < 300:
            return _cache["models"]
    models = client.list_models()
    with _lock:
        _cache.update(models=models, at=time.monotonic(), source="live")
    return models


def reset_cache() -> None:
    with _lock:
        _cache.update(models=None, at=0.0, source=None)


# Models that need inputs these nodes don't take: a video to upscale, a voice to lip-sync.
SPECIAL_CAPABILITIES = ("upscale", "lip_sync")


def models_of_kind(models: list, kind: str) -> list:
    """The models of a kind that make a result from a prompt and pictures (upscalers and lip-sync left out)."""
    return [
        m
        for m in models
        if m.get("kind") == kind and not any((m.get("capabilities") or {}).get(c) for c in SPECIAL_CAPABILITIES)
    ]


def find_model(models: list, model_id: str) -> Optional[dict]:
    for m in models:
        if m.get("id") == model_id:
            return m
    return None


def union(models: list, field: str) -> list:
    """Every value of a list capability across models, in first-seen order."""
    seen: list = []
    for m in models:
        for v in (m.get("capabilities") or {}).get(field) or []:
            if v not in seen:
                seen.append(v)
    return seen


def max_cap(models: list, field: str, default: int) -> int:
    vals = [(m.get("capabilities") or {}).get(field) for m in models]
    vals = [v for v in vals if isinstance(v, (int, float))]
    return int(max(vals)) if vals else default


def min_cap(models: list, field: str, default: int) -> int:
    vals = [(m.get("capabilities") or {}).get(field) for m in models]
    vals = [v for v in vals if isinstance(v, (int, float))]
    return int(min(vals)) if vals else default
