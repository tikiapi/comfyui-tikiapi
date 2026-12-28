"""Refresh tikiapi_comfy/fallback_models.json from the live catalog.

The fallback only fills the dropdowns when ComfyUI starts offline; prices are left out on purpose (they change
hourly and are always read live). Run: python scripts/update_fallback_models.py
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tikiapi_comfy.client import TikiClient  # noqa: E402

KEEP = ("id", "object", "name", "kind", "capabilities")


def main() -> None:
    models = TikiClient().list_models()
    slim = [{k: m[k] for k in KEEP if k in m} for m in models if m.get("kind") in ("video", "image")]
    path = os.path.join(ROOT, "tikiapi_comfy", "fallback_models.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"data": slim}, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"Saved {len(slim)} models to {path}")


if __name__ == "__main__":
    main()
