"""分类器协议适配器组；按 model.api 分派到具体实现."""

from collections.abc import Awaitable
from typing import Any, cast

from ...types import (
    ClassifierContext,
    ClassifierModel,
    ClassifierOptions,
    ClassifierResult,
)
from . import cloudflare_workers_ai, llama_cpp, typesafe

_MODULES: dict[str, Any] = {
    "cloudflare-workers-ai-system-one": cloudflare_workers_ai,
    "llama-cpp-classify": llama_cpp,
    "typesafe-system-one": typesafe,
}


def classify(
    model: ClassifierModel[Any],
    context: ClassifierContext,
    options: ClassifierOptions | None = None,
) -> Awaitable[ClassifierResult]:
    """按 model.api 分类输入."""
    module = _MODULES.get(model["api"])
    if module is None:
        raise RuntimeError(f"Unsupported classifier API: {model['api']}")
    return cast("Awaitable[ClassifierResult]", module.classify(model, context, options))
