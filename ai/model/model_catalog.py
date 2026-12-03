"""把生成目录文件中按 ``type:id`` 键控的分组展开为 provider 暴露的按类型 ``{id: model}`` 映射。

这些映射是 ``dict[str, Model[Api]]`` 及类似类型；provider 模块会对它们收窄。
"""

from typing import Any

from ..types import ClassifierModel, ImageModel, Model, ModelType

type ModelGroups = dict[str, dict[str, Any]]


def flatten_model_catalog(groups: ModelGroups, type: ModelType) -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    for models in groups.values():
        for model in models.values():
            if model.get("type") == type:
                flattened[model["id"]] = model
    return flattened


def flatten_chat_model_catalog(
    provider: str, groups: ModelGroups
) -> dict[str, Model[Any]]:
    return flatten_model_catalog(groups, "chat")


def flatten_image_model_catalog(
    provider: str, groups: ModelGroups
) -> dict[str, ImageModel[Any]]:
    return flatten_model_catalog(groups, "image")


def flatten_classifier_model_catalog(
    provider: str, groups: ModelGroups
) -> dict[str, ClassifierModel[Any]]:
    return flatten_model_catalog(groups, "classifier")
