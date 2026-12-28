import json

import pytest
from fakes import gen

from tikiapi_comfy.client import (
    GenerationFailed,
    GenerationTimeout,
    Interrupted,
    TikiAPIError,
    TikiClient,
)

KEY = "tk_test_secret_value_123"


def error(code, message, retryable=False, **extra):
    return {"error": {"code": code, "message": message, "retryable": retryable, "docs_url": "", **extra}}


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(seconds, 0.01)


# --- upload ----------------------------------------------------------------------------------------------------


def test_upload_sends_raw_bytes_with_content_type_and_key(api, client):
    api.on("POST", "/v1/uploads", (201, {"id": "upl_1", "url": "https://cdn.example/u.png"}))
    res = client.upload(b"\x89PNG-bytes", "image/png")
    assert res["url"] == "https://cdn.example/u.png"
    (call,) = api.calls("POST", "/v1/uploads")
    assert call["body"] == b"\x89PNG-bytes"
    assert call["headers"]["Content-Type"] == "image/png"
    assert call["headers"]["Authorization"] == f"Bearer {KEY}"
    assert call["headers"]["User-Agent"].startswith("comfyui-tikiapi/")


def test_upload_rejects_an_unexpected_answer(api, client):
    api.on("POST", "/v1/uploads", (201, {"something": "else"}))
    with pytest.raises(TikiAPIError, match="Unexpected answer"):
        client.upload(b"x", "image/png")


# --- create ----------------------------------------------------------------------------------------------------


def test_create_sends_json_and_an_idempotency_key(api, client):
    api.on("POST", "/v1/generations", (202, gen()))
    res = client.create_generation({"model": "video-model", "prompt": "a cat", "duration": 5})
    assert res["id"] == "gen_1"
    (call,) = api.calls("POST", "/v1/generations")
    assert json.loads(call["body"]) == {"model": "video-model", "prompt": "a cat", "duration": 5}
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["headers"]["Idempotency-Key"].startswith("comfyui-")


def test_create_retries_a_server_error_with_the_same_idempotency_key(api, client):
    api.on(
        "POST",
        "/v1/generations",
        (503, error("unavailable", "Busy.", retryable=True)),
        (502, b"<html>bad gateway</html>", {"Content-Type": "text/html"}),
        (202, gen()),
    )
    assert client.create_generation({"model": "m"})["id"] == "gen_1"
    keys = {c["headers"]["Idempotency-Key"] for c in api.calls("POST", "/v1/generations")}
    assert len(api.calls("POST", "/v1/generations")) == 3
    assert len(keys) == 1


def test_create_does_not_retry_a_refused_order(api, client):
    api.on(
        "POST",
        "/v1/generations",
        (
            400,
            error(
                "invalid_parameter", "This model takes resolution 480p, 1080p.", path="resolution", request_id="req_9"
            ),
        ),
    )
    with pytest.raises(TikiAPIError) as e:
        client.create_generation({"model": "m", "resolution": "720p"})
    assert e.value.code == "invalid_parameter"
    assert e.value.path == "resolution"
    assert e.value.status == 400
    assert "480p, 1080p" in str(e.value) and "req_9" in str(e.value)
    assert len(api.calls("POST", "/v1/generations")) == 1


def test_rate_limit_is_retried(api, client):
    api.on(
        "POST",
        "/v1/generations",
        (429, error("rate_limited", "Slow down.", retryable=True), {"Retry-After": "1"}),
        (202, gen()),
    )
    assert client.create_generation({"model": "m"})["status"] == "queued"


def test_gives_up_after_max_retries(api):
    api.on("GET", "/v1/generations/gen_1", (500, error("internal_error", "Oops.", retryable=True)))
    c = TikiClient(KEY, base_url=api.url, sleep=lambda s: None, max_retries=2)
    with pytest.raises(TikiAPIError, match="Oops"):
        c.get_generation("gen_1")
    assert len(api.calls("GET")) == 3


def test_no_key_fails_before_any_request(api):
    c = TikiClient(None, base_url=api.url)
    with pytest.raises(TikiAPIError, match="TIKIAPI_API_KEY") as e:
        c.create_generation({"model": "m"})
    assert e.value.code == "invalid_api_key"
    assert api.requests == []


def test_network_error_is_reported_without_the_key():
    c = TikiClient(KEY, base_url="http://127.0.0.1:9", sleep=lambda s: None, max_retries=1, timeout=1)
    with pytest.raises(TikiAPIError) as e:
        c.estimate({"model": "m"})
    assert e.value.code == "network_error"
    assert KEY not in str(e.value)
    assert KEY not in repr(c)


# --- poll ------------------------------------------------------------------------------------------------------


def test_wait_polls_until_succeeded_and_reports_each_state(api, client):
    done = gen(
        "succeeded",
        charged="0.50",
        outputs=[
            {
                "url": "https://cdn.example/v.mp4",
                "content_type": "video/mp4",
                "bytes": 10,
                "preview_url": None,
                "expires_at": None,
            }
        ],
    )
    api.on("GET", "/v1/generations/gen_1", (200, gen("running")), (200, gen("running")), (200, done))
    seen = []
    clock = FakeClock()
    client._sleep = clock.sleep
    res = client.wait(gen("queued"), on_update=lambda g, t: seen.append(g["status"]), clock=clock)
    assert res["outputs"][0]["url"] == "https://cdn.example/v.mp4"
    assert seen == ["queued", "running", "running", "succeeded"]
    assert len(api.calls("GET", "/v1/generations/gen_1")) == 3


def test_wait_rides_out_a_passing_network_error(api, client):
    api.on(
        "GET",
        "/v1/generations/gen_1",
        (503, error("unavailable", "Busy.", retryable=True)),
        (503, error("unavailable", "Busy.", retryable=True)),
        (503, error("unavailable", "Busy.", retryable=True)),
        (503, error("unavailable", "Busy.", retryable=True)),
        (200, gen("succeeded")),
    )
    clock = FakeClock()
    client._sleep = clock.sleep
    assert client.wait(gen("running"), clock=clock)["status"] == "succeeded"


# --- failure ---------------------------------------------------------------------------------------------------


def test_failed_order_raises_with_the_api_message(api, client):
    failed = gen(
        "failed",
        error={
            "code": "content_refused",
            "message": "The model's safety check refused this prompt. Nothing was charged.",
        },
    )
    api.on("GET", "/v1/generations/gen_1", (200, failed))
    clock = FakeClock()
    client._sleep = clock.sleep
    with pytest.raises(GenerationFailed) as e:
        client.wait(gen("running"), clock=clock)
    assert e.value.code == "content_refused"
    assert "Nothing was charged" in e.value.message
    assert e.value.generation["status"] == "failed"


def test_canceled_order_raises(client):
    with pytest.raises(GenerationFailed) as e:
        client.wait(gen("canceled", error=None))
    assert e.value.code == "canceled"


def test_unknown_order_is_not_retried(api, client):
    clock = FakeClock()
    client._sleep = clock.sleep
    with pytest.raises(TikiAPIError) as e:
        client.wait(gen("running", id="gen_missing"), clock=clock)
    assert e.value.status == 404
    assert len(api.calls("GET")) == 1


# --- timeout and interrupt -------------------------------------------------------------------------------------


def test_timeout_cancels_a_queued_order(api, client):
    api.on("GET", "/v1/generations/gen_1", (200, gen("queued")))
    api.on("POST", "/v1/generations/gen_1/cancel", (200, gen("canceled")))
    clock = FakeClock()
    client._sleep = clock.sleep
    with pytest.raises(GenerationTimeout) as e:
        client.wait(gen("queued"), timeout=30, clock=clock)
    assert "canceled" in e.value.message and "Nothing was charged" in e.value.message
    assert len(api.calls("POST", "/v1/generations/gen_1/cancel")) == 1


def test_timeout_of_a_running_order_says_it_keeps_running(api, client):
    api.on("GET", "/v1/generations/gen_1", (200, gen("running")))
    clock = FakeClock()
    client._sleep = clock.sleep
    with pytest.raises(GenerationTimeout) as e:
        client.wait(gen("running"), timeout=30, clock=clock)
    assert "keeps running" in e.value.message
    assert api.calls("POST", "/v1/generations/gen_1/cancel") == []  # only a queued order can be canceled


def test_interrupt_cancels_and_reports(api, client):
    refused = error("not_cancelable", "Only a queued order can be canceled.")
    api.on("POST", "/v1/generations/gen_1/cancel", (409, refused))
    clock = FakeClock()
    client._sleep = clock.sleep
    with pytest.raises(Interrupted) as e:
        client.wait(gen("running"), is_interrupted=lambda: True, clock=clock)
    assert e.value.canceled is False
    assert "keeps running" in str(e.value)
    assert len(api.calls("POST", "/v1/generations/gen_1/cancel")) == 1


# --- estimate, models, download --------------------------------------------------------------------------------


def test_estimate_posts_the_order_body(api, client):
    api.on(
        "POST",
        "/v1/generations/estimate",
        (200, {"object": "estimate", "model": "m", "price": "0.48", "can_order_now": True}),
    )
    res = client.estimate({"model": "m", "duration": 5})
    assert res["price"] == "0.48"
    assert json.loads(api.calls()[0]["body"]) == {"model": "m", "duration": 5}


def test_list_models_parses_the_catalog(api, client):
    api.on(
        "GET",
        "/v1/models",
        (
            200,
            {
                "object": "list",
                "data": [
                    {"id": "a", "kind": "video", "capabilities": {}},
                    {"kind": "image"},
                    "junk",
                    {"id": "b", "kind": "image"},
                ],
            },
        ),
    )
    assert [m["id"] for m in client.list_models()] == ["a", "b"]


def test_list_models_works_without_a_key(api):
    api.on("GET", "/v1/models", (200, {"object": "list", "data": [{"id": "a", "kind": "video"}]}))
    assert TikiClient(None, base_url=api.url).list_models()[0]["id"] == "a"
    assert "Authorization" not in api.calls()[0]["headers"]


def test_download_returns_bytes(api, client):
    api.on("GET", "/files/v.mp4", (200, b"mp4-bytes", {"Content-Type": "video/mp4"}))
    assert client.download(f"{api.url}/files/v.mp4") == b"mp4-bytes"
    assert "Authorization" not in api.calls()[0]["headers"]  # the key never goes to a file host
