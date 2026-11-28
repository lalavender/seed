"""图像模型辅助函数。"""

from typing import Any

from .model.models_generated import IMAGE_MODELS
from .types import ImageModel

image_models_by_provider: dict[str, dict[str, ImageModel[Any]]] = {}
for _provider, _models in IMAGE_MODELS.items():
    _image_models: dict[str, ImageModel[Any]] = {
        model["id"]: model for model in _models.values()
    }
    if _image_models:
        image_models_by_provider[_provider] = _image_models


def get_image_model(provider: str, model_id: str) -> ImageModel[Any] | None:
    """One built-in image model, or None.

    Deprecated upstream: use ``getBuiltinImageModel`` or
    ``Models.getModelOfType("image", ...)``.
    """
    return (image_models_by_provider.get(provider) or {}).get(model_id)


def get_image_providers() -> list[str]:
    """Built-in providers with at least one image model.

    Deprecated upstream: use ``Models.getProviders()``.
    """
    return list(image_models_by_provider)


def get_image_models(provider: str) -> list[ImageModel[Any]]:
    """All built-in image models of a provider.

    Deprecated upstream: use ``getBuiltinImageModels`` or
    ``Models.getModelsOfType("image")``.
    """
    return list(image_models_by_provider.get(provider, {}).values())
