"""Sample API answers and model entries for the tests (not real model ids)."""


def gen(status="queued", **extra):
    base = {
        "id": "gen_1",
        "object": "generation",
        "model": "video-model",
        "status": status,
        "mode": "test",
        "price": "0.50",
        "charged": "0.00",
        "input": {},
        "outputs": [],
        "error": None,
        "end_user": None,
        "metadata": {},
        "created_at": "2026-12-28T00:00:00Z",
        "finished_at": None,
    }
    base.update(extra)
    return base


def video_model(**caps):
    c = {
        "resolutions": ["720p", "1080p"],
        "aspect_ratios": ["16:9", "9:16", "1:1"],
        "min_seconds": 4,
        "max_seconds": 15,
        "max_prompt_characters": 100,
        "max_reference_images": 3,
        "image_modes": ["reference", "first_frame", "first_last_frame"],
        "audio": True,
        "audio_optional": True,
    }
    c.update(caps)
    return {"id": "video-model", "kind": "video", "name": "Video Model", "capabilities": c}


def image_model(**caps):
    c = {
        "resolutions": ["1K", "2K"],
        "aspect_ratios": ["1:1", "16:9"],
        "max_prompt_characters": 100,
        "max_reference_images": 4,
        "image_modes": None,
        "audio": False,
    }
    c.update(caps)
    return {"id": "image-model", "kind": "image", "name": "Image Model", "capabilities": c}
