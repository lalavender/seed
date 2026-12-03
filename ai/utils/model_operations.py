"""模型列表操作。"""

import time
from typing import Any, cast

from ..types import (
    AnyModel,
    AssistantImages,
    ClassifierModel,
    ClassifierResult,
    ImageModel,
    Model,
    ModelType,
)
from .models_error import ModelsError


def get_model_type(model: AnyModel) -> ModelType:
    """模型的类型。没有 ``type`` 的模型是 chat 模型。"""
    model_type = model.get("type")
    return "chat" if model_type is None else model_type


def is_model_type(model: AnyModel, type: ModelType) -> bool:
    """模型是否属于给定类型，包括没有 ``type`` 的旧版 chat 模型。"""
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
