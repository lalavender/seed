"""模型列表操作。"""

import time
from typing import Any, Literal, cast, overload

from ..types import (
    AnyModel,
    AssistantImages,
    ClassifierContext,
    ClassifierModel,
    ClassifierResult,
    ImageModel,
    Model,
    ModelType,
)
from .models_error import ModelsError


def get_model_type(model: AnyModel) -> ModelType:
    """The type of a model. Models without ``type`` are chat models.

    An unknown stored type is returned as-is (the TS object reads
    ``model.type ?? "chat"``), so callers can drop models a newer version wrote.
    """
    model_type = model.get("type")
    return "chat" if model_type is None else model_type


@overload
def is_model_type(model: AnyModel, type: Literal["chat"]) -> bool: ...


@overload
def is_model_type(model: AnyModel, type: Literal["image"]) -> bool: ...


@overload
def is_model_type(model: AnyModel, type: Literal["classifier"]) -> bool: ...


def is_model_type(model: AnyModel, type: ModelType) -> bool:
    """Runtime-checked model type narrowing, including legacy chat models without ``type``."""
    return get_model_type(model) == type


def assert_chat_model(model: AnyModel) -> Model[Any]:
    if not is_model_type(model, "chat"):
        raise ModelsError(
            "provider", f"Model {model['provider']}/{model['id']} is not a chat model"
        )
    return cast("Model[Any]", model)


def assert_image_model(model: AnyModel) -> ImageModel[Any]:
    if not is_model_type(model, "image"):
        raise ModelsError(
            "provider", f"Model {model['provider']}/{model['id']} is not an image model"
        )
    return cast("ImageModel[Any]", model)


def assert_classifier_model(model: AnyModel) -> ClassifierModel[Any]:
    if not is_model_type(model, "classifier"):
        raise ModelsError(
            "provider",
            f"Model {model['provider']}/{model['id']} is not a classifier model",
        )
    return cast("ClassifierModel[Any]", model)


def assert_classifier_input_supported(
    model: ClassifierModel[Any], context: ClassifierContext
) -> None:
    """Reject classifier images for models whose catalog entry does not accept image input."""
    if context.get("images") and "image" not in model["input"]:
        raise ModelsError(
            "provider",
            f"Model {model['provider']}/{model['id']} does not accept image input",
        )


def image_error_result(
    model: ImageModel[Any], error: Any, aborted: bool = False
) -> AssistantImages:
    return {
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "output": [],
        "stopReason": "aborted" if aborted else "error",
        "errorMessage": _error_message(error),
        "timestamp": int(time.time() * 1000),
    }


def classifier_error_result(
    model: ClassifierModel[Any], error: Any, aborted: bool = False
) -> ClassifierResult:
    return {
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "answers": {},
        "stopReason": "aborted" if aborted else "error",
        "errorMessage": _error_message(error),
        "timestamp": int(time.time() * 1000),
    }


def _error_message(error: Any) -> str:
    return str(error)
