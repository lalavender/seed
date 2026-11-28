"""Flattens the ``type:id``-keyed groups of a generated catalog file into the
per-type ``{id: model}`` maps a provider exposes.

The maps are ``dict[str, Model[Api]]`` and friends; the provider modules narrow
them.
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
