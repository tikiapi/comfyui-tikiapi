"""TikiAPI nodes for ComfyUI: video and image generation through the TikiAPI REST API (https://tikiapi.com)."""

# ComfyUI imports this folder as a package and calls comfy_entrypoint(). pytest also imports this file, but on its
# own (no parent package) and without ComfyUI: then there is nothing to register.
if __package__:
    from .tikiapi_comfy.nodes import comfy_entrypoint

    __all__ = ["comfy_entrypoint"]
