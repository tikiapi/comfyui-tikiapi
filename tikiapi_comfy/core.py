"""Turning node inputs into a TikiAPI order body, checked against the model's live capabilities.

Pure Python plus (lazily) numpy and Pillow for image conversion; no ComfyUI imports, so the tests run it directly.
The server checks every order again and has the last word; these checks only stop a bad order before any upload.
"""

from __future__ import annotations

import io
from typing import Any, Optional, Sequence

AUTO = "auto"
MAX_UPLOAD_IMAGE_BYTES = 19 * 1024 * 1024  # the API takes images up to 20 MB
ESTIMATE_PLACEHOLDER = "https://cdn.tikiapi.com/estimate-placeholder.png"  # an estimate counts images, never reads them


class OrderError(ValueError):
    """An order the chosen model can't take, said in words a ComfyUI user can act on."""


def _caps(model: dict) -> dict:
    return model.get("capabilities") or {}


def _check_prompt(model: dict, prompt: str, has_images: bool) -> str:
    text = (prompt or "").strip()
    if not text and not has_images:
        raise OrderError("Write a prompt: what should happen in the result?")
    limit = _caps(model).get("max_prompt_characters")
    if isinstance(limit, int) and len(text) > limit:
        raise OrderError(
            f"The prompt is {len(text):,} characters; {model['id']} takes at most {limit:,}. "
            "A longer prompt is refused, never cut."
        )
    return text


def _check_choice(model: dict, field: str, label: str, value: str) -> Optional[str]:
    """None for auto (the model's own default), else the value if the model lists it."""
    if not value or value == AUTO:
        return None
    allowed = _caps(model).get(field)
    if allowed is None:
        return None  # the model has no such setting (an aspect ratio, for one, may follow the input picture)
    if value not in allowed:
        raise OrderError(f"{model['id']} takes {label} {', '.join(map(str, allowed))}, not {value}.")
    return value


def plan_video(
    model: dict,
    *,
    prompt: str,
    seconds: int,
    resolution: str = AUTO,
    aspect_ratio: str = AUTO,
    audio: bool = True,
    has_first_frame: bool = False,
    has_last_frame: bool = False,
    reference_count: int = 0,
) -> tuple[dict, Optional[str]]:
    """The order body without its images, and the image_mode the images go in with (None: no images)."""
    if model.get("kind") != "video":
        raise OrderError(f"{model.get('id')} is not a video model.")
    caps = _caps(model)
    mid = model["id"]
    has_frames = has_first_frame or has_last_frame
    if has_last_frame and not has_first_frame:
        raise OrderError("A last frame needs a first frame too: connect first_frame.")
    if has_frames and reference_count:
        raise OrderError("Use either first/last frames or reference images in one order, not both.")

    image_mode: Optional[str] = None
    modes = caps.get("image_modes") or []
    if has_frames:
        image_mode = "first_last_frame" if has_last_frame else "first_frame"
        if image_mode not in modes:
            if "reference" in modes:
                raise OrderError(
                    f"{mid} takes pictures only as references, not as a "
                    f"{'first and last' if has_last_frame else 'first'} frame: connect them to reference_1 instead."
                )
            raise OrderError(f"{mid} doesn't take a {'first and last' if has_last_frame else 'first'} frame.")
    elif reference_count:
        image_mode = "reference"
        if "reference" not in modes:
            if "first_frame" in modes:
                raise OrderError(f"{mid} takes pictures only as frames: connect your picture to first_frame instead.")
            raise OrderError(f"{mid} doesn't take reference images.")
        most = caps.get("max_reference_images")
        if isinstance(most, int) and reference_count > most:
            raise OrderError(f"{mid} takes at most {most} reference images; {reference_count} are connected.")

    text = _check_prompt(model, prompt, bool(has_frames or reference_count))
    body: dict[str, Any] = {"model": mid}
    if text:
        body["prompt"] = text

    lo, hi = caps.get("min_seconds"), caps.get("max_seconds")
    seconds = int(seconds)
    if isinstance(lo, (int, float)) and seconds < lo or isinstance(hi, (int, float)) and seconds > hi:
        raise OrderError(f"{mid} makes clips of {lo} to {hi} seconds, not {seconds}.")
    body["duration"] = seconds

    res = _check_choice(model, "resolutions", "resolution", resolution)
    if res:
        body["resolution"] = res
    ar = _check_choice(model, "aspect_ratios", "aspect ratio", aspect_ratio)
    if ar and not (has_frames and caps.get("image_sets_aspect_ratio")):
        body["aspect_ratio"] = ar

    if caps.get("audio"):
        if caps.get("audio_optional"):
            body["audio"] = bool(audio)
        elif not audio:
            raise OrderError(f"{mid} always makes clips with sound: turn audio on, or pick a model that can be silent.")
    if image_mode:
        body["image_mode"] = image_mode
    return body, image_mode


def plan_image(
    model: dict,
    *,
    prompt: str,
    resolution: str = AUTO,
    aspect_ratio: str = AUTO,
    reference_count: int = 0,
) -> dict:
    """The order body for a picture, without its images."""
    if model.get("kind") != "image":
        raise OrderError(f"{model.get('id')} is not an image model.")
    caps = _caps(model)
    mid = model["id"]
    exact = caps.get("exact_images")
    if isinstance(exact, int) and exact and reference_count != exact:
        raise OrderError(f"{mid} takes exactly {exact} image{'s' if exact != 1 else ''}; {reference_count} connected.")
    most = caps.get("max_reference_images")
    if isinstance(most, int) and reference_count > most:
        if most == 0:
            raise OrderError(f"{mid} makes pictures from text only: disconnect the reference images.")
        raise OrderError(f"{mid} takes at most {most} reference images; {reference_count} are connected.")
    text = _check_prompt(model, prompt, reference_count > 0)
    body: dict[str, Any] = {"model": mid}
    if text:
        body["prompt"] = text
    res = _check_choice(model, "resolutions", "resolution", resolution)
    if res:
        body["resolution"] = res
    ar = _check_choice(model, "aspect_ratios", "aspect ratio", aspect_ratio)
    if ar:
        body["aspect_ratio"] = ar
    return body


def format_usd(value: Any) -> str:
    """'0.48' -> '$0.48'. The API's decimal string is shown as is, never rounded into a different price."""
    if value is None or value == "":
        return ""
    text = str(value)
    if "." in text:
        whole, frac = text.split(".", 1)
        frac = frac.rstrip("0").ljust(2, "0")
        text = f"{whole}.{frac}"
    else:
        text = f"{text}.00"
    return f"${text}"


def estimate_text(est: dict) -> str:
    """One line for the Estimate node: the price, and the most it can come to when that differs."""
    price = format_usd(est.get("price"))
    parts = [price]
    if est.get("max_price") and est.get("max_price") != est.get("price"):
        parts.append(f"(up to {format_usd(est['max_price'])} is held until it's made)")
    if est.get("promo_until") and est.get("list_price"):
        parts.append(f"promo until {str(est['promo_until'])[:10]}, then {format_usd(est['list_price'])}")
    if est.get("enough_balance") is False:
        parts.append(f"- more than your balance of {format_usd(est.get('available_balance'))}")
    if est.get("can_order_now") is False:
        parts.append("- can't be made right now")
    return " ".join(p for p in parts if p)


# --- pictures --------------------------------------------------------------------------------------------------


def frames_of(image: Any) -> list:
    """The pictures of a ComfyUI IMAGE (a [B,H,W,C] tensor, or one [H,W,C]) as a list of [H,W,C] arrays."""
    if image is None:
        return []
    arr = image.detach().cpu().numpy() if hasattr(image, "detach") else image
    import numpy as np

    arr = np.asarray(arr)
    if arr.ndim == 3:
        return [arr]
    if arr.ndim == 4:
        return [arr[i] for i in range(arr.shape[0])]
    raise OrderError(f"Expected an IMAGE, got an array of shape {arr.shape}.")


def encode_image(frame: Any) -> tuple[bytes, str]:
    """One [H,W,C] float picture (0..1) as PNG, or JPEG when the PNG would be over the upload limit."""
    import numpy as np
    from PIL import Image

    arr = np.clip(np.asarray(frame, dtype=np.float32) * 255.0 + 0.5, 0, 255).astype(np.uint8)
    if arr.ndim == 3 and arr.shape[2] == 1:
        arr = arr[:, :, 0]
    img = Image.fromarray(arr)
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=4)
    if buf.tell() <= MAX_UPLOAD_IMAGE_BYTES:
        return buf.getvalue(), "image/png"
    for quality in (95, 90, 80):
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=quality)
        if buf.tell() <= MAX_UPLOAD_IMAGE_BYTES:
            return buf.getvalue(), "image/jpeg"
    raise OrderError("A picture is too large to upload (over 20 MB even as JPEG): scale it down first.")


def decode_image(data: bytes) -> tuple[Any, Any]:
    """A result file as numpy (image [H,W,3] float32 0..1, mask [H,W] float32), mask = 1 - alpha like LoadImage."""
    import numpy as np
    from PIL import Image, ImageOps

    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img)
    if img.mode == "I":
        img = img.point(lambda i: i * (1 / 255))
    rgb = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0
    if "A" in img.getbands():
        mask = 1.0 - np.asarray(img.getchannel("A"), dtype=np.float32) / 255.0
    else:
        mask = np.zeros(rgb.shape[:2], dtype=np.float32)
    return rgb, mask


def count_frames(images: Sequence[Any]) -> int:
    return sum(len(frames_of(i)) for i in images if i is not None)
