import json
import os

import pytest

from tikiapi_comfy import catalog
from tikiapi_comfy.client import TikiClient


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    catalog.reset_cache()
    monkeypatch.delenv("TIKIAPI_API_KEY", raising=False)
    yield
    catalog.reset_cache()


# --- key -------------------------------------------------------------------------------------------------------


def test_key_from_input_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("TIKIAPI_API_KEY", "tk_env")
    (tmp_path / "tikiapi_key.txt").write_text("tk_file\n")
    assert catalog.find_api_key("  tk_input ", node_dir=str(tmp_path)) == "tk_input"


def test_key_from_env_then_file(tmp_path, monkeypatch):
    (tmp_path / "tikiapi_key.txt").write_text("# my key\n\ntk_file\n")
    assert catalog.find_api_key(None, node_dir=str(tmp_path)) == "tk_file"
    monkeypatch.setenv("TIKIAPI_API_KEY", "tk_env")
    assert catalog.find_api_key("", node_dir=str(tmp_path)) == "tk_env"


def test_key_from_config_json(tmp_path):
    (tmp_path / "tikiapi_config.json").write_text(json.dumps({"api_key": "tk_cfg"}))
    assert catalog.find_api_key(None, node_dir=str(tmp_path)) == "tk_cfg"


def test_no_key(tmp_path):
    assert catalog.find_api_key(None, node_dir=str(tmp_path)) is None


# --- model list ------------------------------------------------------------------------------------------------

LIVE = {
    "object": "list",
    "data": [
        {
            "id": "v1",
            "kind": "video",
            "capabilities": {"resolutions": ["720p"], "aspect_ratios": ["16:9"], "min_seconds": 4, "max_seconds": 10},
        },
        {
            "id": "v2",
            "kind": "video",
            "capabilities": {
                "resolutions": ["480p", "720p"],
                "aspect_ratios": ["9:16", "16:9"],
                "min_seconds": 2,
                "max_seconds": 45,
            },
        },
        {"id": "i1", "kind": "image", "capabilities": {"resolutions": ["2K"]}},
        {"id": "t1", "kind": "text", "capabilities": {}},
        {"id": "up", "kind": "video", "capabilities": {"upscale": True, "image_modes": None}},
        {"id": "lips", "kind": "video", "capabilities": {"lip_sync": True, "image_modes": ["reference"]}},
    ],
}


def test_live_list_is_used_and_saved(api, tmp_path):
    api.on("GET", "/v1/models", (200, LIVE))
    cache = tmp_path / "cache.json"
    models = catalog.get_models(
        client=TikiClient(None, base_url=api.url), cache_file=str(cache), fallback_file=str(tmp_path / "none.json")
    )
    assert [m["id"] for m in models] == ["v1", "v2", "i1", "t1", "up", "lips"]
    assert json.loads(cache.read_text())["data"][0]["id"] == "v1"
    # second call in the same session: no new request
    catalog.get_models(client=TikiClient(None, base_url=api.url), cache_file=str(cache))
    assert len(api.calls("GET", "/v1/models")) == 1


def test_offline_uses_the_saved_list_then_the_fallback(tmp_path):
    offline = TikiClient(None, base_url="http://127.0.0.1:9", max_retries=0)
    cache = tmp_path / "cache.json"
    fallback = tmp_path / "fallback.json"
    fallback.write_text(json.dumps({"data": [{"id": "fb", "kind": "video"}]}))
    assert [
        m["id"]
        for m in catalog.get_models(client=offline, timeout=1, cache_file=str(cache), fallback_file=str(fallback))
    ] == ["fb"]
    catalog.reset_cache()
    cache.write_text(json.dumps({"saved_at": 1, "data": [{"id": "saved", "kind": "video"}]}))
    assert [
        m["id"]
        for m in catalog.get_models(client=offline, timeout=1, cache_file=str(cache), fallback_file=str(fallback))
    ] == ["saved"]


def test_nothing_at_all_gives_an_empty_list(tmp_path):
    offline = TikiClient(None, base_url="http://127.0.0.1:9", max_retries=0)
    assert (
        catalog.get_models(client=offline, timeout=1, cache_file=str(tmp_path / "a"), fallback_file=str(tmp_path / "b"))
        == []
    )


def test_capability_helpers():
    video = catalog.models_of_kind(LIVE["data"], "video")
    assert [m["id"] for m in video] == ["v1", "v2"]  # no upscaler, no lip-sync
    assert catalog.union(video, "resolutions") == ["720p", "480p"]
    assert catalog.union(video, "aspect_ratios") == ["16:9", "9:16"]
    assert catalog.min_cap(video, "min_seconds", 1) == 2
    assert catalog.max_cap(video, "max_seconds", 60) == 45
    assert catalog.max_cap([], "max_seconds", 60) == 60
    assert catalog.find_model(LIVE["data"], "i1")["kind"] == "image"
    assert catalog.find_model(LIVE["data"], "gone") is None


def test_bundled_fallback_is_usable():
    with open(catalog.FALLBACK_FILE, encoding="utf-8") as f:
        data = json.load(f)["data"]
    kinds = {m["kind"] for m in data}
    assert {"video", "image"} <= kinds
    for m in data:
        assert m["id"] and isinstance(m.get("capabilities"), dict)
        assert "pricing" not in m, "prices are always read live, never bundled"
    assert os.path.basename(catalog.CACHE_FILE) == "models_cache.json"
