"""图像生成协议适配器组；按 model.api 分派到具体实现。"""

from collections.abc import Awaitable
from typing import Any, cast

from ...types import (
    AssistantImages,
    ImageModel,
    ImagesContext,
    ImagesOptions,
)
from . import openrouter

_MODULES: dict[str, Any] = {"openrouter-images": openrouter}


def generate_images(
    model: ImageModel[Any],
    context: ImagesContext,
    options: ImagesOptions | None = None,
) -> Awaitable[AssistantImages]:
    """按 model.api 生成图像。"""
    module = _MODULES.get(model["api"])
    if module is None:
        raise RuntimeError(f"Unsupported image API: {model['api']}")
    return cast(
        "Awaitable[AssistantImages]", module.generate_images(model, context, options)
    )
