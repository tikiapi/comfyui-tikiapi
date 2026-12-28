<p align="center"><a href="https://tikiapi.com"><img src="https://raw.githubusercontent.com/tikiapi/comfyui-tikiapi/main/.github/assets/banner-light.webp" alt="TikiAPI nodes for ComfyUI: cheaper video generation" width="100%"></a></p>

# TikiAPI for ComfyUI

**Cheaper video generation in ComfyUI: Seedance, Kling, Wan and more, pay per result, no GPU needed.**

These nodes connect ComfyUI to [TikiAPI](https://tikiapi.com): one key for the latest video models (Seedance,
Kling, Wan, Gemini Omni, MAGI-2, HappyWan, Muse Video) and image models (Nano Banana, GPT Image, Seedream). The
models run on our side, so any computer that runs ComfyUI will do. You pay only for results: a failed order is not
charged, and the Estimate node shows the price of an order before you place it.

| Node | What it does | Outputs |
|---|---|---|
| **TikiAPI Video** | Text to video, first frame (and last frame) to video, or video from reference pictures | `video` (VIDEO), `url`, `price` |
| **TikiAPI Image** | Text to image, or image editing with up to the model's limit of reference pictures | `image` (IMAGE), `mask`, `url`, `price` |
| **TikiAPI Estimate** | The price of the same order, without ordering anything | `price` |

All three are in the **TikiAPI** category of the node menu.

The model lists, resolutions, aspect ratios, lengths and prices come live from the API
([GET /v1/models](https://tikiapi.com/docs)), so new models show up without updating the nodes. See every model with
its limits and price at [tikiapi.com/models](https://tikiapi.com/models).

## Install

**ComfyUI Manager:** open *Manager → Custom Nodes Manager*, search for **TikiAPI**, install, restart ComfyUI.

**Comfy Registry (comfy-cli):**

```bash
comfy node install comfyui-tikiapi
```

**git clone:**

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/tikiapi/comfyui-tikiapi
```

Then restart ComfyUI. The nodes need nothing beyond what ComfyUI already ships (no extra Python packages, no model
downloads). They use the current node API (`comfy_api`), so ComfyUI 0.3.50 or newer is required; a recent version
is recommended.

## Your API key

Sign up at [tikiapi.com](https://tikiapi.com) and create a key in your [dashboard](https://tikiapi.com/dashboard).
The nodes look for the key in this order:

1. The optional `api_key` input of the node (connect a text node to it).
2. The `TIKIAPI_API_KEY` environment variable:

   ```bash
   # macOS / Linux
   export TIKIAPI_API_KEY="tk_live_..."
   # Windows (PowerShell), then reopen the terminal
   setx TIKIAPI_API_KEY "tk_live_..."
   ```

3. A file named `tikiapi_key.txt` in the node's folder (`ComfyUI/custom_nodes/comfyui-tikiapi/`) with the key on
   one line, or `tikiapi_config.json` there with `{"api_key": "tk_live_..."}`.

Options 2 and 3 keep the key out of your workflows. A key connected to the `api_key` input is saved inside the
workflow file, so don't share such a workflow. The nodes never print or log the key.

Test keys (`tk_test_…`) return sample results and are never charged: handy for wiring up a workflow first.

## Example: image to Seedance video

Open **Workflow → Browse Templates**, find **comfyui-tikiapi**, and pick *tikiapi_image_to_seedance_video*, or drag
[`example_workflows/tikiapi_image_to_seedance_video.json`](example_workflows/tikiapi_image_to_seedance_video.json)
onto the canvas.

`Load Image` → `TikiAPI Video` (first_frame, Seedance) → `Save Video`, with the price shown in `Preview as Text`.
Load your picture, write what should happen and press **Run**.

## How the nodes work

- **Pictures** connected to `first_frame`, `last_frame` or `reference_1..3` are uploaded to TikiAPI for the order
  (the links expire after 48 hours). A batch counts as several pictures. A first and last frame order uses the first
  picture of `first_frame` and the last of `last_frame`.
- **Each model has its own limits.** The dropdowns list every value any model takes; the node checks your choice
  against the chosen model before uploading anything and tells you what that model takes. `auto` leaves a setting to
  the model's default.
- **Progress:** the node shows the order id, its state (queued, running) and the time, and you can stop it with
  ComfyUI's *Cancel*. An order that hasn't started yet is canceled and costs nothing; one that has started keeps
  running, and if it finishes it is charged and the result is in your dashboard.
- **Price:** the `price` output is what the order was charged. The price is held when you order and taken only
  when the result is ready.
- **Running again:** with unchanged inputs ComfyUI reuses the last result and orders nothing. To order a new take of
  the same settings, change `take` (it is not sent to the model).
- **Results:** the video is saved to ComfyUI's temp folder and previewed on the node; connect `Save Video` to keep
  it. The `url` output is the result's link; it is temporary, so download what you want to keep.

### Settings (environment variables)

| Variable | Default | What it does |
|---|---|---|
| `TIKIAPI_API_KEY` | | Your key |
| `TIKIAPI_TIMEOUT_MINUTES` | `60` | How long the video node waits for a result |
| `TIKIAPI_IMAGE_TIMEOUT_MINUTES` | `15` | How long the image node waits for a result |

When ComfyUI starts offline, the dropdowns fall back to the model list saved at the last start (or the one shipped
with the nodes); orders always check the live list.

## Troubleshooting

- **"No API key"**: set the key as above and restart ComfyUI.
- **"… is no longer offered"**: models change; press **R** in ComfyUI to reload the node definitions and pick
  another model from [tikiapi.com/models](https://tikiapi.com/models).
- **"… takes resolution …" / "… takes pictures only as references"**: that model doesn't take this setting; the
  message says what it does take.
- **An order failed**: the message says why (for example, the model's safety check refused the prompt or a
  picture). Nothing is charged for a failed order.
- Every error from the API carries a request id: send it to support at [tikiapi.com](https://tikiapi.com) if you
  need help.

## Links

- Models, limits and prices: [tikiapi.com/models](https://tikiapi.com/models)
- API docs: [tikiapi.com/docs](https://tikiapi.com/docs)
- Dashboard and keys: [tikiapi.com/dashboard](https://tikiapi.com/dashboard)

## Development

```bash
pip install pytest numpy pillow
python -m pytest            # mocked HTTP, no network needed
TIKIAPI_API_KEY=tk_... python -m pytest tests/test_live.py   # live: only the model list and estimates, never an order
python scripts/update_fallback_models.py                       # refresh the offline model list
```

The live tests only read the model list and ask for estimates; they never place an order.

## License

MIT, see [LICENSE](LICENSE).
