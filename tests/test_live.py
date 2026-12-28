"""Calls the real API, only on endpoints that cost nothing (the model list and estimates): never places an order.

Skipped unless TIKIAPI_API_KEY is set.
"""

import os

import pytest

from tikiapi_comfy import catalog
from tikiapi_comfy.client import TikiClient
from tikiapi_comfy.core import ESTIMATE_PLACEHOLDER, estimate_text, plan_image, plan_video

pytestmark = pytest.mark.skipif(not os.environ.get("TIKIAPI_API_KEY"), reason="TIKIAPI_API_KEY is not set")


@pytest.fixture(scope="module")
def live():
    return TikiClient(os.environ["TIKIAPI_API_KEY"])


@pytest.fixture(scope="module")
def models(live):
    return live.list_models()


def test_catalog_has_video_and_image_models_with_capabilities(models):
    video = catalog.models_of_kind(models, "video")
    image = catalog.models_of_kind(models, "image")
    assert video and image
    for m in video:
        caps = m["capabilities"]
        assert isinstance(caps["min_seconds"], int) and isinstance(caps["max_seconds"], int), m["id"]
        assert caps.get("resolutions") is None or caps["resolutions"], m["id"]
        assert isinstance(caps.get("image_modes"), list)


def test_every_video_model_estimates_at_its_shortest_length(live, models):
    for m in catalog.models_of_kind(models, "video"):
        caps = m["capabilities"]
        body, _ = plan_video(
            m,
            prompt="A wave rolls onto a beach at sunset.",
            seconds=caps["min_seconds"],
            resolution=(caps.get("resolutions") or ["auto"])[0],
        )
        est = live.estimate(body)
        assert est["object"] == "estimate" and est["model"] == m["id"], m["id"]
        assert float(est["price"]) > 0, m["id"]
        assert estimate_text(est).startswith("$")


def test_first_frame_estimate_counts_the_picture_without_reading_it(live, models):
    m = next(
        m
        for m in catalog.models_of_kind(models, "video")
        if "first_frame" in (m["capabilities"].get("image_modes") or [])
    )
    body, mode = plan_video(
        m, prompt="The scene comes alive.", seconds=m["capabilities"]["min_seconds"], has_first_frame=True
    )
    body["images"] = [ESTIMATE_PLACEHOLDER]
    est = live.estimate(body)
    assert est["input"]["images"] == 1 and est["input"]["image_mode"] == mode


def test_image_estimate(live, models):
    m = next(m for m in catalog.models_of_kind(models, "image") if not m["capabilities"].get("exact_images"))
    resolution = (m["capabilities"].get("resolutions") or ["auto"])[0]
    est = live.estimate(plan_image(m, prompt="A red fox in snow.", resolution=resolution))
    assert float(est["price"]) > 0
