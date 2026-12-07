"""GitHub Copilot 模型过滤：OAuth token 只列出订阅可用模型."""

from collections.abc import Sequence
from typing import Any, cast

from ..auth.types import Credential
from ..types import Api, Model


def filter_copilot_models(
    models: Sequence[Model[Api]], credential: Credential | None
) -> Sequence[Model[Api]]:
    """OAuth token 会列出订阅可使用的模型."""
    if credential is None or credential.get("type") != "oauth":
        return models
    available_model_ids = cast("Any", credential).get("availableModelIds")
    if not isinstance(available_model_ids, list) or not all(
        isinstance(id, str) for id in available_model_ids
    ):
        return models
    available = set(available_model_ids)
    return [model for model in models if model["id"] in available]
