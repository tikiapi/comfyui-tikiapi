import numpy as np
import pytest
from fakes import image_model, video_model

from tikiapi_comfy.core import (
    OrderError,
    decode_image,
    encode_image,
    estimate_text,
    format_usd,
    frames_of,
    plan_image,
    plan_video,
)

# --- video orders ----------------------------------------------------------------------------------------------


def test_text_to_video_body():
    body, mode = plan_video(
        video_model(), prompt=" a cat surfing ", seconds=5, resolution="720p", aspect_ratio="9:16", audio=False
    )
    assert mode is None
    assert body == {
        "model": "video-model",
        "prompt": "a cat surfing",
        "duration": 5,
        "resolution": "720p",
        "aspect_ratio": "9:16",
        "audio": False,
    }


def test_auto_leaves_the_model_default():
    body, _ = plan_video(video_model(), prompt="x", seconds=5)
    assert "resolution" not in body and "aspect_ratio" not in body
    assert body["audio"] is True


def test_first_frame_and_last_frame_modes():
    _, mode = plan_video(video_model(), prompt="x", seconds=5, has_first_frame=True)
    assert mode == "first_frame"
    body, mode = plan_video(video_model(), prompt="", seconds=5, has_first_frame=True, has_last_frame=True)
    assert mode == "first_last_frame" and body["image_mode"] == "first_last_frame"
    assert "prompt" not in body  # a frame may stand without a prompt; the API decides


def test_frame_sets_the_aspect_ratio_where_the_model_says_so():
    m = video_model(image_sets_aspect_ratio=True)
    body, _ = plan_video(m, prompt="x", seconds=5, aspect_ratio="16:9", has_first_frame=True)
    assert "aspect_ratio" not in body
    body, _ = plan_video(m, prompt="x", seconds=5, aspect_ratio="16:9")
    assert body["aspect_ratio"] == "16:9"


def test_references():
    body, mode = plan_video(video_model(), prompt="x", seconds=5, reference_count=3)
    assert mode == "reference" and body["image_mode"] == "reference"
    with pytest.raises(OrderError, match="at most 3 reference images"):
        plan_video(video_model(), prompt="x", seconds=5, reference_count=4)


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"has_last_frame": True}, "needs a first frame"),
        ({"has_first_frame": True, "reference_count": 1}, "not both"),
        ({"seconds": 3}, "4 to 15 seconds"),
        ({"seconds": 16}, "4 to 15 seconds"),
        ({"resolution": "4k"}, "takes resolution 720p, 1080p"),
        ({"aspect_ratio": "21:9"}, "takes aspect ratio"),
        ({"prompt": "   "}, "Write a prompt"),
        ({"prompt": "y" * 101}, "at most 100"),
    ],
)
def test_video_orders_refused_before_upload(kwargs, message):
    args = {"prompt": "x", "seconds": 5, **kwargs}
    with pytest.raises(OrderError, match=message):
        plan_video(video_model(), **args)


def test_frames_only_model_points_references_to_first_frame():
    m = video_model(image_modes=["first_frame", "first_last_frame"], max_reference_images=0)
    with pytest.raises(OrderError, match="connect your picture to first_frame"):
        plan_video(m, prompt="x", seconds=5, reference_count=1)


def test_references_only_model_points_frames_to_references():
    m = video_model(image_modes=["reference"])
    with pytest.raises(OrderError, match="connect them to reference_1"):
        plan_video(m, prompt="x", seconds=5, has_first_frame=True)


def test_sound_always_on_model():
    m = video_model(audio_optional=False)
    body, _ = plan_video(m, prompt="x", seconds=5, audio=True)
    assert "audio" not in body
    with pytest.raises(OrderError, match="always makes clips with sound"):
        plan_video(m, prompt="x", seconds=5, audio=False)


def test_silent_model_gets_no_audio_field():
    body, _ = plan_video(video_model(audio=False), prompt="x", seconds=5, audio=True)
    assert "audio" not in body


def test_video_node_refuses_an_image_model():
    with pytest.raises(OrderError, match="not a video model"):
        plan_video(image_model(), prompt="x", seconds=5)


# --- image orders ----------------------------------------------------------------------------------------------


def test_image_body():
    body = plan_image(image_model(), prompt="a red fox", resolution="2K", aspect_ratio="16:9", reference_count=2)
    assert body == {"model": "image-model", "prompt": "a red fox", "resolution": "2K", "aspect_ratio": "16:9"}


def test_image_limits():
    with pytest.raises(OrderError, match="at most 4"):
        plan_image(image_model(), prompt="x", reference_count=5)
    with pytest.raises(OrderError, match="from text only"):
        plan_image(image_model(max_reference_images=0), prompt="x", reference_count=1)
    with pytest.raises(OrderError, match="exactly 1 image"):
        plan_image(image_model(exact_images=1, max_reference_images=1), prompt="x", reference_count=0)
    with pytest.raises(OrderError, match="takes resolution"):
        plan_image(image_model(), prompt="x", resolution="8K")


def test_model_without_a_resolution_setting_gets_none():
    body, _ = plan_video(video_model(resolutions=None), prompt="x", seconds=5, resolution="720p")
    assert "resolution" not in body


def test_image_model_without_aspect_ratios_keeps_the_input_shape():
    body = plan_image(
        image_model(aspect_ratios=None, exact_images=1), prompt="", aspect_ratio="16:9", reference_count=1
    )
    assert "aspect_ratio" not in body and "prompt" not in body


# --- prices ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, shown",
    [("0.48", "$0.48"), ("0.5", "$0.50"), ("0.13175", "$0.13175"), ("2", "$2.00"), ("0.00", "$0.00"), (None, "")],
)
def test_format_usd(raw, shown):
    assert format_usd(raw) == shown


def test_estimate_text():
    assert estimate_text({"price": "0.48", "can_order_now": True}) == "$0.48"
    text = estimate_text(
        {
            "price": "0.13",
            "max_price": "0.33",
            "promo_until": "2026-12-31T23:59:59.000Z",
            "list_price": "0.90",
            "enough_balance": False,
            "available_balance": "0.05",
            "can_order_now": False,
        }
    )
    assert "$0.13" in text and "up to $0.33" in text and "2026-12-31" in text and "$0.90" in text
    assert "more than your balance of $0.05" in text and "can't be made right now" in text


# --- pictures --------------------------------------------------------------------------------------------------


def test_frames_of_batches():
    batch = np.zeros((3, 8, 6, 3), dtype=np.float32)
    assert len(frames_of(batch)) == 3
    assert len(frames_of(batch[0])) == 1
    assert frames_of(None) == []


def test_frames_of_torch_tensor():
    torch = pytest.importorskip("torch")
    assert len(frames_of(torch.zeros(2, 4, 4, 3))) == 2


def test_png_round_trip():
    rng = np.random.default_rng(1)
    frame = rng.random((16, 24, 3), dtype=np.float32)
    data, content_type = encode_image(frame)
    assert content_type == "image/png" and data[:4] == b"\x89PNG"
    rgb, mask = decode_image(data)
    assert rgb.shape == (16, 24, 3) and mask.shape == (16, 24)
    assert np.abs(rgb - frame).max() <= 1 / 255 + 1e-6
    assert mask.max() == 0.0


def test_alpha_becomes_the_mask():
    import io

    from PIL import Image

    img = Image.new("RGBA", (4, 2), (255, 0, 0, 0))
    img.putpixel((0, 0), (255, 0, 0, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    rgb, mask = decode_image(buf.getvalue())
    assert mask[0, 0] == 0.0 and mask[1, 3] == 1.0
    assert rgb[0, 0, 0] == 1.0


def test_large_picture_falls_back_to_jpeg(monkeypatch):
    from tikiapi_comfy import core

    monkeypatch.setattr(core, "MAX_UPLOAD_IMAGE_BYTES", 2000)
    frame = np.random.default_rng(2).random((64, 64, 3), dtype=np.float32) * 0.1 + 0.5
    data, content_type = encode_image(frame)
    assert content_type == "image/jpeg" and len(data) <= 2000
