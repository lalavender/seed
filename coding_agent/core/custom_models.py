"""models.json 中自定义 provider/model 的读取、校验与原子写入。"""

import json
import math
import os
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

from ai.providers.all import get_builtin_api_implementation, get_builtin_providers

from ..utils.serialization import strip_json_comments
from .model_access import (
    ModelRegistry,
    format_validation_path,
    validate_models_config,
)


class CustomModelsError(RuntimeError):
    """models.json 自定义模型操作失败。"""


def _format_schema_errors(errors: list[Any]) -> str:
    return "\n".join(
        f"  - {format_validation_path(error)}: {error.message}" for error in errors
    )


def load_models_config(
    registry: ModelRegistry,
) -> tuple[dict[str, Any] | None, str | None]:
    """读取 registry 对应的 models.json；缺失返回 ``(None, None)``。"""
    path = registry.models_json_path
    if not path or not os.path.exists(path):
        return None, None

    try:
        content = Path(path).read_text(encoding="utf-8")
        config = json.loads(strip_json_comments(content))
    except (OSError, json.JSONDecodeError) as error:
        return None, f"Failed to parse models.json: {error}"

    errors = list(validate_models_config.iter_errors(config))
    if errors:
        return None, "Invalid models.json schema:\n" + _format_schema_errors(errors)

    try:
        registry.validate_config(config)
    except Exception as error:  # noqa: BLE001 - 统一转换为可展示错误
        return None, str(error)

    return config, None


def _load_config_for_write(registry: ModelRegistry) -> dict[str, Any]:
    if not registry.models_json_path:
        raise CustomModelsError("models.json path is not configured")

    config, error = load_models_config(registry)
    if error:
        raise CustomModelsError(error)
    if config is None:
        return {"providers": {}}
    return config


def _required_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CustomModelsError(f"{field} must be a non-empty string")
    return value.strip()


def _optional_string(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise CustomModelsError(f"{field} must be a string")
    return value.strip() or None


def _non_negative_int(value: Any, field: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise CustomModelsError(f"{field} must be a non-negative whole number")

    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError as error:
            raise CustomModelsError(
                f"{field} must be a non-negative whole number"
            ) from error
    elif isinstance(value, (int, float)):
        number = value
    else:
        raise CustomModelsError(f"{field} must be a non-negative whole number")

    if not math.isfinite(number) or number < 0 or not number.is_integer():
        raise CustomModelsError(f"{field} must be a non-negative whole number")
    return int(number) or None


def _optional_bool(value: Any, field: str) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise CustomModelsError(f"{field} must be a boolean")
    return value


def _validate_base_url(base_url: str) -> None:
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise CustomModelsError("baseUrl must be an absolute http(s) URL")


def _validate_api(api: str) -> None:
    if get_builtin_api_implementation(api) is None:
        raise CustomModelsError(f"Unsupported API: {api}")


def _validate_config(registry: ModelRegistry, config: dict[str, Any]) -> None:
    errors = list(validate_models_config.iter_errors(config))
    if errors:
        raise CustomModelsError(
            "Invalid models.json schema:\n" + _format_schema_errors(errors)
        )
    try:
        registry.validate_config(config)
    except Exception as error:  # noqa: BLE001 - 统一转换为可展示错误
        raise CustomModelsError(str(error)) from error


def _write_config_atomic(path: str, config: dict[str, Any]) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, mode=0o700, exist_ok=True)

    fd, temporary_path = tempfile.mkstemp(
        prefix=".models-", suffix=".json", dir=directory
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(config, file, indent=2, ensure_ascii=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, path)
        os.chmod(path, 0o600)
    except OSError as error:
        with suppress(OSError):
            os.unlink(temporary_path)
        raise CustomModelsError(f"Failed to write models.json: {error}") from error
    except Exception:
        with suppress(OSError):
            os.unlink(temporary_path)
        raise


def save_custom_model(
    registry: ModelRegistry,
    provider: Any,
    model: Any,
) -> None:
    """把一条自定义模型写入 models.json 并刷新 registry。"""
    if not isinstance(provider, dict):
        raise CustomModelsError("provider must be an object")
    if not isinstance(model, dict):
        raise CustomModelsError("model must be an object")

    provider_id = _required_string(provider.get("id"), "provider.id")
    provider_name = _optional_string(provider.get("name"), "provider.name")
    base_url = _optional_string(provider.get("baseUrl"), "provider.baseUrl")
    provided_api = _optional_string(provider.get("api"), "provider.api")

    config = _load_config_for_write(registry)
    providers = config.get("providers")
    if not isinstance(providers, dict):
        raise CustomModelsError("models.json providers must be an object")

    existing = providers.get(provider_id)
    if existing is None:
        existing = {}
    elif not isinstance(existing, dict):
        raise CustomModelsError(f"Provider {provider_id} must be an object")

    built_in = provider_id in set(get_builtin_providers())
    effective_base_url = base_url or _optional_string(
        existing.get("baseUrl"), "provider.baseUrl"
    )
    if not built_in and not effective_base_url:
        raise CustomModelsError(
            f'Provider {provider_id}: "baseUrl" is required for custom providers.'
        )
    if effective_base_url:
        _validate_base_url(effective_base_url)

    existing_models = existing.get("models") or []
    if not isinstance(existing_models, list):
        raise CustomModelsError(f"Provider {provider_id}: models must be an array")
    existing_api = _optional_string(existing.get("api"), "provider.api")
    first_model_api = next(
        (
            _optional_string(item.get("api"), "model.api")
            for item in existing_models
            if isinstance(item, dict) and item.get("api")
        ),
        None,
    )
    api = provided_api or existing_api or first_model_api
    if not api:
        raise CustomModelsError(f"Provider {provider_id}: api is required.")
    _validate_api(api)

    model_id = _required_string(model.get("id"), "model.id")
    model_update: dict[str, Any] = {"id": model_id}
    model_name = _optional_string(model.get("name"), "model.name")
    if model_name is not None:
        model_update["name"] = model_name

    context_window = _non_negative_int(
        model.get("contextWindow"), "model.contextWindow"
    )
    if context_window is not None:
        model_update["contextWindow"] = context_window
    max_tokens = _non_negative_int(model.get("maxTokens"), "model.maxTokens")
    if max_tokens is not None:
        model_update["maxTokens"] = max_tokens
    reasoning = _optional_bool(model.get("reasoning"), "model.reasoning")
    if reasoning is not None:
        model_update["reasoning"] = reasoning

    updated_provider = dict(existing)
    if provider_name is not None:
        updated_provider["name"] = provider_name
    if base_url is not None:
        updated_provider["baseUrl"] = base_url
    updated_provider["api"] = api

    api_key = provider.get("apiKey")
    if api_key is not None:
        if not isinstance(api_key, str):
            raise CustomModelsError("provider.apiKey must be a string")
        if api_key.strip():
            updated_provider["apiKey"] = api_key

    models = list(existing_models)
    existing_index = next(
        (
            index
            for index, item in enumerate(models)
            if isinstance(item, dict) and item.get("id") == model_id
        ),
        -1,
    )
    if existing_index >= 0:
        current = models[existing_index]
        if not isinstance(current, dict):
            raise CustomModelsError(f"Provider {provider_id}: model must be an object")
        models[existing_index] = {**current, **model_update}
    else:
        model_update.setdefault("name", model_id)
        models.append(model_update)
    updated_provider["models"] = models

    providers[provider_id] = updated_provider
    config["providers"] = providers
    _validate_config(registry, config)
    _write_config_atomic(cast("str", registry.models_json_path), config)
    registry.refresh()


def delete_custom_provider(registry: ModelRegistry, provider_id: Any) -> None:
    """从 models.json 删除一个 provider 条目并刷新 registry。"""
    provider_id = _required_string(provider_id, "provider")
    config = _load_config_for_write(registry)
    providers = config.get("providers")
    if not isinstance(providers, dict) or provider_id not in providers:
        raise CustomModelsError(f"Provider not found: {provider_id}")

    del providers[provider_id]
    config["providers"] = providers
    _validate_config(registry, config)
    _write_config_atomic(cast("str", registry.models_json_path), config)
    registry.refresh()
