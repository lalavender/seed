"""Registers the built-in image API providers and exposes a lazily loaded
``generateImages`` wrapper for OpenRouter images.
"""

import asyncio
import time
from importlib import import_module
from typing import Any

from ...images_api_registry import register_images_api_provider
from ...types import (
    AssistantImages,
    ImageApi,
    ImageModel,
    ImagesContext,
    ImagesFunction,
    ImagesOptions,
)

_module_promise: asyncio.Future[Any] | None = None


def _create_lazy_load_error_images(
    model: ImageModel[ImageApi], error: BaseException
) -> AssistantImages:
    return {
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "output": [],
        "stopReason": "error",
        "errorMessage": str(error),
        "timestamp": int(time.time() * 1000),
    }


def _load_open_router_images_provider_module() -> asyncio.Future[Any]:
    global _module_promise
    if _module_promise is None:
        _module_promise = asyncio.ensure_future(
            asyncio.to_thread(import_module, "ai.api.openrouter_images")
        )
    return _module_promise


async def generate_images_open_router(
    model: ImageModel[ImageApi],
    context: ImagesContext,
    options: ImagesOptions | None = None,
) -> AssistantImages:
    try:
        module = await _load_open_router_images_provider_module()
        result: AssistantImages = await module.generate_images(model, context, options)
        return result
    except Exception as error:  # noqa: BLE001 - encoded in the result, like the TS version
        return _create_lazy_load_error_images(model, error)


def register_built_in_images_api_providers() -> None:
    register_images_api_provider(
        _Provider(api="openrouter-images", generate_images=generate_images_open_router),
        "builtin",
    )


class _Provider:
    """Minimal ``ImagesApiProvider`` value object."""

    __slots__ = ("api", "generate_images")

    def __init__(self, api: ImageApi, generate_images: ImagesFunction[Any]) -> None:
        self.api = api
        self.generate_images = generate_images


register_built_in_images_api_providers()


__all__ = [
    "generate_images_open_router",
    "register_built_in_images_api_providers",
]
