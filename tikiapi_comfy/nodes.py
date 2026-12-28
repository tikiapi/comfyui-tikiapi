"""TikiAPI nodes for ComfyUI, on the V3 node schema (comfy_api.latest)."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from typing import Any, Callable, Optional

from comfy_api.latest import ComfyExtension, InputImpl, io, ui

from . import catalog
from .client import GenerationFailed, GenerationTimeout, Interrupted, TikiAPIError, TikiClient
from .core import (
    AUTO,
    ESTIMATE_PLACEHOLDER,
    OrderError,
    decode_image,
    encode_image,
    estimate_text,
    format_usd,
    frames_of,
    plan_image,
    plan_video,
)

log = logging.getLogger("comfyui-tikiapi")

CATEGORY = "TikiAPI"
VIDEO_TIMEOUT = float(os.environ.get("TIKIAPI_TIMEOUT_MINUTES", "60")) * 60
IMAGE_TIMEOUT = float(os.environ.get("TIKIAPI_IMAGE_TIMEOUT_MINUTES", "15")) * 60
VIDEO_EXT = {"video/mp4": "mp4", "video/webm": "webm", "video/quicktime": "mov"}

KEY_TOOLTIP = (
    "Optional. Without it the key comes from TIKIAPI_API_KEY or tikiapi_key.txt next to this node. "
    "A key connected here is saved inside the workflow file: don't share such a workflow."
)
TAKE_TOOLTIP = (
    "Not sent to the model. Change it to order a new take with the same settings; "
    "with the same inputs ComfyUI reuses the last result and orders nothing."
)


# --- dropdowns from the live catalog ---------------------------------------------------------------------------


def _ids(models: list) -> list:
    return [m["id"] for m in models] or ["(no models: check your connection)"]


def _default_video(models: list) -> Optional[str]:
    for m in models:
        if "seedance" in m["id"] and "first_frame" in ((m.get("capabilities") or {}).get("image_modes") or []):
            return m["id"]
    return models[0]["id"] if models else None


def _model_tooltip(models: list, kind: str) -> str:
    return (
        f"{len(models)} {kind} models, read from https://api.tikiapi.com/v1/models when ComfyUI starts. "
        "Limits and prices: https://tikiapi.com/models"
    )


def _key_input() -> io.String.Input:
    return io.String.Input("api_key", optional=True, force_input=True, tooltip=KEY_TOOLTIP)


def _ref_inputs() -> list:
    return [
        io.Image.Input(
            f"reference_{i}",
            optional=True,
            tooltip="Reference pictures (a batch counts as several). Reference 1 is the first image of the order.",
        )
        for i in (1, 2, 3)
    ]


# --- progress --------------------------------------------------------------------------------------------------


class _Progress:
    """Status text on the node plus a bar that creeps toward 95% while the order runs (orders give no percent)."""

    def __init__(self, node_id: Optional[str], label: str, typical_seconds: float) -> None:
        self.node_id = node_id
        self.label = label
        self.typical = typical_seconds
        self.bar = None
        try:
            import comfy.utils

            self.bar = comfy.utils.ProgressBar(100, node_id=node_id)
        except Exception:  # noqa: BLE001 - progress is a nicety, never a failure
            self.bar = None

    def text(self, *lines: str) -> None:
        if not self.node_id:
            return
        try:
            from server import PromptServer

            PromptServer.instance.send_progress_text("\n".join([self.label, *lines]), self.node_id)
        except Exception:  # noqa: BLE001
            pass

    def bar_to(self, pct: float) -> None:
        if self.bar is None:
            return
        try:
            self.bar.update_absolute(int(pct), 100)
        except Exception:  # noqa: BLE001 - progress is a nicety, never a failure
            pass
        except BaseException as e:  # ComfyUI's interrupt: the wait loop sees it too, cancels the order and stops
            if type(e).__name__ != "InterruptProcessingException":
                raise

    def on_update(self, gen: dict, elapsed: float) -> None:
        status = gen.get("status", "queued")
        mins, secs = divmod(int(elapsed), 60)
        lines = [f"Order {gen.get('id')}: {status} · {mins}:{secs:02d}"]
        if gen.get("price"):
            lines.append(f"Price {format_usd(gen['price'])}, charged only when the result is ready")
        self.text(*lines)
        if status == "running":
            self.bar_to(5 + 90 * (1 - math.exp(-elapsed / self.typical)))
        elif status == "queued":
            self.bar_to(2)


def _interrupted() -> bool:
    try:
        import comfy.model_management as mm

        return bool(mm.processing_interrupted())
    except Exception:  # noqa: BLE001
        return False


def _raise_interrupt(message: str) -> None:
    log.warning("TikiAPI: %s", message)
    import comfy.model_management as mm

    raise mm.InterruptProcessingException()


# --- the shared order flow -------------------------------------------------------------------------------------


async def _thread(fn: Callable, *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(fn, *args, **kwargs)


async def _load_model(client: TikiClient, model_id: str, kind: str) -> dict:
    models = await _thread(catalog.live_models, client)
    model = catalog.find_model(models, model_id)
    if model is None:
        raise OrderError(
            f"{model_id} is no longer offered. Press R in ComfyUI to reload the model list, "
            "or see https://tikiapi.com/models."
        )
    if model.get("kind") != kind:
        raise OrderError(f"{model_id} is a {model.get('kind')} model, not a {kind} model.")
    return model


async def _upload_frames(client: TikiClient, frames: list, progress: _Progress) -> list:
    urls = []
    for i, frame in enumerate(frames, 1):
        progress.text(f"Uploading picture {i} of {len(frames)}")
        data, content_type = await _thread(encode_image, frame)
        res = await _thread(client.upload, data, content_type)
        urls.append(res.get("url") or res["id"])
    return urls


async def _order(client: TikiClient, body: dict, progress: _Progress, timeout: float) -> dict:
    gen = await _thread(client.create_generation, body)
    try:
        return await _thread(
            client.wait, gen, timeout=timeout, on_update=progress.on_update, is_interrupted=_interrupted
        )
    except Interrupted as e:
        progress.text(str(e))
        _raise_interrupt(str(e))
    except (GenerationFailed, GenerationTimeout) as e:
        progress.text(e.message)
        raise


def _all_frames(*images: Any) -> list:
    out: list = []
    for image in images:
        out.extend(frames_of(image))
    return out


def _price_of(gen: dict) -> str:
    charged = gen.get("charged")
    return format_usd(charged if charged not in (None, "") else gen.get("price"))


def _friendly(e: Exception) -> Exception:
    """API errors as a plain RuntimeError with our message, which ComfyUI shows on the node."""
    if isinstance(e, TikiAPIError):
        return RuntimeError(str(e))
    return e


# --- nodes -----------------------------------------------------------------------------------------------------


class TikiAPIVideo(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        models = catalog.models_of_kind(catalog.get_models(), "video")
        ids = _ids(models)
        return io.Schema(
            node_id="TikiAPIVideo",
            display_name="TikiAPI Video",
            category=CATEGORY,
            description="Make a video clip with a TikiAPI video model (Seedance, Kling, Wan and more). "
            "Pay per result: a failed order is not charged. Needs a TikiAPI key.",
            inputs=[
                io.Combo.Input(
                    "model",
                    options=ids,
                    default=_default_video(models) or ids[0],
                    tooltip=_model_tooltip(models, "video"),
                ),
                io.String.Input("prompt", multiline=True, default="", tooltip="What happens in the clip."),
                io.Int.Input(
                    "seconds",
                    default=5,
                    min=catalog.min_cap(models, "min_seconds", 1),
                    max=catalog.max_cap(models, "max_seconds", 60),
                    step=1,
                    tooltip="Length of the clip. Each model has its own range: see the model list.",
                ),
                io.Combo.Input(
                    "resolution",
                    options=[AUTO, *catalog.union(models, "resolutions")],
                    default=AUTO,
                    tooltip="auto: the model's own default. A value the model doesn't make is refused "
                    "before anything is uploaded.",
                ),
                io.Combo.Input(
                    "aspect_ratio",
                    options=[AUTO, *catalog.union(models, "aspect_ratios")],
                    default=AUTO,
                    tooltip="auto: the model's default, or the first frame's shape where the model "
                    "takes it from the frame.",
                ),
                io.Boolean.Input(
                    "audio",
                    default=True,
                    tooltip="Sound in the clip. Some models always make sound; they need this on.",
                ),
                io.Int.Input("take", default=1, min=1, max=2**31 - 1, tooltip=TAKE_TOOLTIP),
                io.Image.Input(
                    "first_frame", optional=True, tooltip="Start the clip from this picture (the first of a batch)."
                ),
                io.Image.Input(
                    "last_frame",
                    optional=True,
                    tooltip="End the clip on this picture (the last of a batch). Needs first_frame.",
                ),
                *_ref_inputs(),
                _key_input(),
            ],
            outputs=[
                io.Video.Output(display_name="video"),
                io.String.Output(display_name="url"),
                io.String.Output(display_name="price"),
            ],
            hidden=[io.Hidden.unique_id],
        )

    @classmethod
    async def execute(
        cls,
        model: str,
        prompt: str,
        seconds: int,
        resolution: str,
        aspect_ratio: str,
        audio: bool,
        take: int,
        first_frame: Any = None,
        last_frame: Any = None,
        reference_1: Any = None,
        reference_2: Any = None,
        reference_3: Any = None,
        api_key: Optional[str] = None,
    ) -> io.NodeOutput:
        progress = _Progress(getattr(cls.hidden, "unique_id", None), f"TikiAPI · {model}", typical_seconds=150)
        try:
            client = TikiClient(catalog.find_api_key(api_key))
            spec = await _load_model(client, model, "video")
            firsts = frames_of(first_frame)
            lasts = frames_of(last_frame)
            refs = _all_frames(reference_1, reference_2, reference_3)
            body, mode = plan_video(
                spec,
                prompt=prompt,
                seconds=seconds,
                resolution=resolution,
                aspect_ratio=aspect_ratio,
                audio=audio,
                has_first_frame=bool(firsts),
                has_last_frame=bool(lasts),
                reference_count=len(refs),
            )
            if mode in ("first_frame", "first_last_frame"):
                frames = [firsts[0]] + ([lasts[-1]] if lasts else [])
            else:
                frames = refs
            if frames:
                body["images"] = await _upload_frames(client, frames, progress)
            result = await _order(client, body, progress, VIDEO_TIMEOUT)
            output = (result.get("outputs") or [{}])[0]
            url = output.get("url")
            if not url:
                raise OrderError(f"Order {result.get('id')} succeeded without a file; contact support.")
            progress.text("Downloading the clip")
            data = await _thread(client.download, url)
        except (TikiAPIError, OrderError) as e:
            raise _friendly(e) from None

        import folder_paths

        ext = VIDEO_EXT.get(str(output.get("content_type", "")).split(";")[0], "mp4")
        name = f"tikiapi_{result.get('id', int(time.time()))}.{ext}"
        path = os.path.join(folder_paths.get_temp_directory(), name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        price = _price_of(result)
        progress.text(f"Done: order {result.get('id')}, {price}")
        progress.bar_to(100)
        preview = ui.PreviewVideo([ui.SavedResult(name, "", io.FolderType.temp)])
        return io.NodeOutput(InputImpl.VideoFromFile(path), url, price, ui=preview)


class TikiAPIImage(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        models = catalog.models_of_kind(catalog.get_models(), "image")
        ids = _ids(models)
        return io.Schema(
            node_id="TikiAPIImage",
            display_name="TikiAPI Image",
            category=CATEGORY,
            description="Make or edit a picture with a TikiAPI image model. "
            "Pay per result: a failed order is not charged. Needs a TikiAPI key.",
            inputs=[
                io.Combo.Input("model", options=ids, default=ids[0], tooltip=_model_tooltip(models, "image")),
                io.String.Input("prompt", multiline=True, default="", tooltip="What to make or change."),
                io.Combo.Input(
                    "resolution",
                    options=[AUTO, *catalog.union(models, "resolutions")],
                    default=AUTO,
                    tooltip="auto: the model's own default.",
                ),
                io.Combo.Input(
                    "aspect_ratio",
                    options=[AUTO, *catalog.union(models, "aspect_ratios")],
                    default=AUTO,
                    tooltip="auto: the model's own default.",
                ),
                io.Int.Input("take", default=1, min=1, max=2**31 - 1, tooltip=TAKE_TOOLTIP),
                *_ref_inputs(),
                _key_input(),
            ],
            outputs=[
                io.Image.Output(display_name="image"),
                io.Mask.Output(display_name="mask"),
                io.String.Output(display_name="url"),
                io.String.Output(display_name="price"),
            ],
            hidden=[io.Hidden.unique_id],
        )

    @classmethod
    async def execute(
        cls,
        model: str,
        prompt: str,
        resolution: str,
        aspect_ratio: str,
        take: int,
        reference_1: Any = None,
        reference_2: Any = None,
        reference_3: Any = None,
        api_key: Optional[str] = None,
    ) -> io.NodeOutput:
        progress = _Progress(getattr(cls.hidden, "unique_id", None), f"TikiAPI · {model}", typical_seconds=25)
        try:
            client = TikiClient(catalog.find_api_key(api_key))
            spec = await _load_model(client, model, "image")
            refs = _all_frames(reference_1, reference_2, reference_3)
            body = plan_image(
                spec, prompt=prompt, resolution=resolution, aspect_ratio=aspect_ratio, reference_count=len(refs)
            )
            if refs:
                body["images"] = await _upload_frames(client, refs, progress)
            result = await _order(client, body, progress, IMAGE_TIMEOUT)
            outputs = [o for o in (result.get("outputs") or []) if o.get("url")]
            if not outputs:
                raise OrderError(f"Order {result.get('id')} succeeded without a file; contact support.")
            progress.text("Downloading the picture")
            files = [await _thread(client.download, o["url"]) for o in outputs]
        except (TikiAPIError, OrderError) as e:
            raise _friendly(e) from None

        import numpy as np
        import torch

        decoded = [decode_image(f) for f in files]
        first_shape = decoded[0][0].shape
        same = [d for d in decoded if d[0].shape == first_shape]
        if len(same) < len(decoded):
            log.info(
                "TikiAPI: %d results differ in size; the image output carries the first size only.",
                len(decoded) - len(same),
            )
        image = torch.from_numpy(np.stack([d[0] for d in same]))
        mask = torch.from_numpy(np.stack([d[1] for d in same]))
        urls = "\n".join(o["url"] for o in outputs)
        price = _price_of(result)
        progress.text(f"Done: order {result.get('id')}, {price}")
        progress.bar_to(100)
        return io.NodeOutput(image, mask, urls, price, ui=ui.PreviewImage(image, cls=cls))


class TikiAPIEstimate(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        everything = catalog.get_models()
        models = catalog.models_of_kind(everything, "video") + catalog.models_of_kind(everything, "image")
        ids = _ids(models)
        return io.Schema(
            node_id="TikiAPIEstimate",
            display_name="TikiAPI Estimate",
            category=CATEGORY,
            description="The price of an order before you place it: nothing is made or charged. "
            "Pictures are only counted, never uploaded. Needs a TikiAPI key (prices are your account's own).",
            inputs=[
                io.Combo.Input(
                    "model",
                    options=ids,
                    default=_default_video(catalog.models_of_kind(models, "video")) or ids[0],
                    tooltip=_model_tooltip(models, "video and image"),
                ),
                io.String.Input(
                    "prompt",
                    multiline=True,
                    default="",
                    tooltip="Optional: a long prompt is checked against the model's limit.",
                ),
                io.Int.Input(
                    "seconds",
                    default=5,
                    min=catalog.min_cap(models, "min_seconds", 1),
                    max=catalog.max_cap(models, "max_seconds", 60),
                    tooltip="Video only.",
                ),
                io.Combo.Input("resolution", options=[AUTO, *catalog.union(models, "resolutions")], default=AUTO),
                io.Combo.Input("aspect_ratio", options=[AUTO, *catalog.union(models, "aspect_ratios")], default=AUTO),
                io.Boolean.Input("audio", default=True, tooltip="Video only."),
                io.Image.Input("first_frame", optional=True, tooltip="Video only."),
                io.Image.Input("last_frame", optional=True, tooltip="Video only."),
                *_ref_inputs(),
                _key_input(),
            ],
            outputs=[io.String.Output(display_name="price")],
            hidden=[io.Hidden.unique_id],
        )

    @classmethod
    def fingerprint_inputs(cls, **kwargs: Any) -> Any:
        return time.time()  # prices change: ask again on every run (an estimate costs nothing)

    @classmethod
    async def execute(
        cls,
        model: str,
        prompt: str,
        seconds: int,
        resolution: str,
        aspect_ratio: str,
        audio: bool,
        first_frame: Any = None,
        last_frame: Any = None,
        reference_1: Any = None,
        reference_2: Any = None,
        reference_3: Any = None,
        api_key: Optional[str] = None,
    ) -> io.NodeOutput:
        try:
            client = TikiClient(catalog.find_api_key(api_key))
            models = await _thread(catalog.live_models, client)
            spec = catalog.find_model(models, model)
            if spec is None:
                raise OrderError(f"{model} is no longer offered. Press R in ComfyUI to reload the model list.")
            refs = len(_all_frames(reference_1, reference_2, reference_3))
            if spec.get("kind") == "video":
                has_first, has_last = bool(frames_of(first_frame)), bool(frames_of(last_frame))
                body, _ = plan_video(
                    spec,
                    prompt=prompt or "estimate",
                    seconds=seconds,
                    resolution=resolution,
                    aspect_ratio=aspect_ratio,
                    audio=audio,
                    has_first_frame=has_first,
                    has_last_frame=has_last,
                    reference_count=refs,
                )
                count = (1 + int(has_last)) if has_first else refs
            else:
                body = plan_image(
                    spec,
                    prompt=prompt or "estimate",
                    resolution=resolution,
                    aspect_ratio=aspect_ratio,
                    reference_count=refs,
                )
                count = refs
            if not prompt.strip():
                body.pop("prompt", None)
            if count:
                body["images"] = [ESTIMATE_PLACEHOLDER] * count
            est = await _thread(client.estimate, body)
        except (TikiAPIError, OrderError) as e:
            raise _friendly(e) from None
        text = estimate_text(est)
        return io.NodeOutput(text, ui=ui.PreviewText(f"{model}: {text}"))


class TikiAPIExtension(ComfyExtension):
    async def get_node_list(self) -> list[type[io.ComfyNode]]:
        return [TikiAPIVideo, TikiAPIImage, TikiAPIEstimate]


async def comfy_entrypoint() -> TikiAPIExtension:
    return TikiAPIExtension()
