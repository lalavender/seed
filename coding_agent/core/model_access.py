"""模型目录、解析、鉴权引导与 provider 元数据。"""

import asyncio
import builtins
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, Protocol, Required, TypedDict, cast
from urllib.parse import urlparse

from jsonschema import Draft7Validator
from jsonschema.exceptions import ValidationError

from ai.auth.extension_oauth_types import OAuthLoginCallbacks
from ai.auth.types import OAuthCredentials, ProviderAuth
from ai.env_api_keys import find_env_keys, get_env_api_key
from ai.model.registry import (
    CreateProviderOptions,
    Models,
    Provider,
    create_models,
    create_provider,
)
from ai.oauth import (
    OAuthProviderId,
    OAuthProviderInterface,
    get_o_auth_api_key,
    get_o_auth_provider,
    get_o_auth_providers,
    register_o_auth_provider,
    reset_o_auth_providers,
)
from ai.providers.all import (
    get_builtin_api_implementation,
    get_builtin_models,
    get_builtin_providers,
)
from ai.providers.openrouter_models import (
    load_cached_openrouter_models,
    model_from_openrouter,
)
from ai.providers.schema.compat import ProviderCompatSchema
from ai.providers.schema.model import (
    ModelCostSchema,
    ModelInputModalitySchema,
    ThinkingLevelMapSchema,
)
from ai.types import AnyModel, Api, ProviderStreams

from ..app_config import get_agent_dir
from ..utils.paths import normalize_path
from ..utils.serialization import strip_json_comments
from ..utils.shell import get_shell_config
from .runtime import is_install_telemetry_enabled

# =============================================================================
# Schemas (TypeBox -> JSON Schema)
# =============================================================================

ModelDefinitionSchema: dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "name": {"type": "string", "minLength": 1},
        "api": {"type": "string", "minLength": 1},
        "baseUrl": {"type": "string", "minLength": 1},
        "reasoning": {"type": "boolean"},
        "thinkingLevelMap": ThinkingLevelMapSchema,
        "input": {"type": "array", "items": ModelInputModalitySchema},
        "cost": ModelCostSchema,
        "contextWindow": {"type": "number"},
        "maxTokens": {"type": "number"},
        "headers": {"type": "object", "additionalProperties": {"type": "string"}},
        "compat": ProviderCompatSchema,
    },
    "required": ["id"],
}

ModelOverrideSchema: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1},
        "reasoning": {"type": "boolean"},
        "thinkingLevelMap": ThinkingLevelMapSchema,
        "input": {"type": "array", "items": ModelInputModalitySchema},
        "cost": {
            "type": "object",
            "properties": {
                name: {"type": "number"}
                for name in ("input", "output", "cacheRead", "cacheWrite")
            },
        },
        "contextWindow": {"type": "number"},
        "maxTokens": {"type": "number"},
        "headers": {"type": "object", "additionalProperties": {"type": "string"}},
        "compat": ProviderCompatSchema,
    },
}

ProviderConfigSchema: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1},
        "baseUrl": {"type": "string", "minLength": 1},
        "apiKey": {"type": "string", "minLength": 1},
        "api": {"type": "string", "minLength": 1},
        "headers": {"type": "object", "additionalProperties": {"type": "string"}},
        "compat": ProviderCompatSchema,
        "authHeader": {"type": "boolean"},
        "models": {"type": "array", "items": ModelDefinitionSchema},
        "modelOverrides": {
            "type": "object",
            "additionalProperties": ModelOverrideSchema,
        },
    },
}

ModelsConfigSchema: dict[str, Any] = {
    "type": "object",
    "properties": {
        "providers": {"type": "object", "additionalProperties": ProviderConfigSchema}
    },
    "required": ["providers"],
}

validate_models_config = Draft7Validator(ModelsConfigSchema)

ModelsConfig = dict[str, Any]
ModelOverride = dict[str, Any]


class ProviderOverride(TypedDict, total=False):
    baseUrl: str
    compat: dict[str, Any]


class ProviderRequestConfig(TypedDict, total=False):
    apiKey: str
    headers: dict[str, str]
    authHeader: bool


class ResolvedRequestAuth(TypedDict, total=False):
    ok: bool
    apiKey: str | None
    headers: dict[str, str] | None
    env: dict[str, str] | None
    error: str


class CustomModelsResult(TypedDict):
    models: list[dict[str, Any]]
    overrides: dict[str, ProviderOverride]
    modelOverrides: dict[str, dict[str, ModelOverride]]
    error: str | None


class ProviderModelDefinition(TypedDict, total=False):
    id: Required[str]
    name: str
    api: str
    baseUrl: str
    reasoning: bool
    thinkingLevelMap: dict[str, Any]
    input: list[str]
    cost: dict[str, float]
    contextWindow: int
    maxTokens: int
    headers: dict[str, str]
    compat: dict[str, Any]


class ProviderConfigInput(TypedDict, total=False):
    name: str
    baseUrl: str
    apiKey: str
    api: str
    streamSimple: Any
    headers: dict[str, str]
    authHeader: bool
    oauth: dict[str, Any]
    models: list[ProviderModelDefinition]


Model = dict[str, Any]


def format_validation_path(error: ValidationError) -> str:
    if error.validator == "required":
        required_properties = cast(list[str], error.validator_value)
        required_property = required_properties[0] if required_properties else None
        if required_property:
            base_path = ".".join(str(part) for part in error.absolute_path)
            return (
                f"{base_path}.{required_property}" if base_path else required_property
            )
    path = ".".join(str(part) for part in error.absolute_path)
    return path or "root"


def empty_custom_models_result(error: str | None = None) -> CustomModelsResult:
    return {"models": [], "overrides": {}, "modelOverrides": {}, "error": error}


def merge_compat(
    base_compat: dict[str, Any] | None,
    override_compat: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not override_compat:
        return base_compat

    base = base_compat or {}
    override = override_compat
    merged = {**base, **override}

    for key in ("openRouterRouting", "vercelGatewayRouting", "chatTemplateKwargs"):
        if base.get(key) or override.get(key):
            merged[key] = {**(base.get(key) or {}), **(override.get(key) or {})}

    return merged


def apply_model_override(model: Model, override: ModelOverride) -> Model:
    """Deep merge a model override into a model (cost/compat merge, not replace)."""
    result: Model = {**model}

    if override.get("name") is not None:
        result["name"] = override["name"]
    if override.get("reasoning") is not None:
        result["reasoning"] = override["reasoning"]
    if override.get("thinkingLevelMap") is not None:
        result["thinkingLevelMap"] = {
            **(model.get("thinkingLevelMap") or {}),
            **override["thinkingLevelMap"],
        }
    if override.get("input") is not None:
        result["input"] = override["input"]
    if override.get("contextWindow") is not None:
        result["contextWindow"] = override["contextWindow"]
    if override.get("maxTokens") is not None:
        result["maxTokens"] = override["maxTokens"]

    if override.get("cost"):
        cost = override["cost"]
        model_cost = model.get("cost") or {}
        result["cost"] = {
            "input": cost["input"]
            if cost.get("input") is not None
            else model_cost.get("input"),
            "output": cost["output"]
            if cost.get("output") is not None
            else model_cost.get("output"),
            "cacheRead": cost["cacheRead"]
            if cost.get("cacheRead") is not None
            else model_cost.get("cacheRead"),
            "cacheWrite": cost["cacheWrite"]
            if cost.get("cacheWrite") is not None
            else model_cost.get("cacheWrite"),
        }

    result["compat"] = merge_compat(model.get("compat"), override.get("compat"))

    return result


class AuthStorageLike(Protocol):
    """The subset of ``AuthStorage`` the registry calls."""

    def get(self, provider: str) -> Any: ...
    def has_auth(self, provider: str) -> bool: ...
    def get_auth_status(self, provider: str) -> AuthStatus: ...
    def list(self) -> builtins.list[str]: ...
    def set(self, provider: str, credential: Any) -> None: ...
    def logout(self, provider: str) -> None: ...
    async def login(self, provider_id: str, callbacks: Any) -> None: ...
    def get_provider_env(self, provider: str) -> dict[str, str] | None: ...
    def get_o_auth_providers(self) -> builtins.list[Any]: ...
    async def get_api_key(
        self, provider_id: str, options: Any = None
    ) -> str | None: ...


class _CustomApiStreams:
    """把扩展注册的 ``streamSimple`` 包装成按 api 校验的 ``ProviderStreams``。"""

    def __init__(self, api: str, stream_simple: Callable[..., Any]) -> None:
        self._api = api
        self._stream_simple = stream_simple

    def _run(self, model: Any, context: Any, options: Any = None) -> Any:
        if model["api"] != self._api:
            raise RuntimeError(f"Mismatched api: {model['api']} expected {self._api}")
        return self._stream_simple(model, context, options)

    def stream(self, model: Any, context: Any, options: Any = None) -> Any:
        return self._run(model, context, options)

    def stream_simple(self, model: Any, context: Any, options: Any = None) -> Any:
        return self._run(model, context, options)


class ModelRegistry:
    """Model registry - loads and manages models, resolves API keys via AuthStorage."""

    def __init__(
        self, auth_storage: AuthStorageLike, models_json_path: str | None
    ) -> None:
        self.models: list[Model] = []
        self.providerRequestConfigs: dict[str, ProviderRequestConfig] = {}
        self.modelRequestHeaders: dict[str, dict[str, str]] = {}
        self.registeredProviders: dict[str, ProviderConfigInput] = {}
        self.loadError: str | None = None
        self.auth_storage = auth_storage
        self.models_json_path = (
            normalize_path(models_json_path) if models_json_path else None
        )
        self.dispatcher: Models = create_models()
        self.load_models()
        self._rebuild_dispatcher()

    @staticmethod
    def create(
        auth_storage: AuthStorageLike, models_json_path: str | None = None
    ) -> ModelRegistry:
        return ModelRegistry(
            auth_storage,
            models_json_path or os.path.join(get_agent_dir(), "models.json"),
        )

    @staticmethod
    def in_memory(auth_storage: AuthStorageLike) -> ModelRegistry:
        return ModelRegistry(auth_storage, None)

    def refresh(self) -> None:
        """Reload models from disk (built-in + custom from models.json)."""
        self.providerRequestConfigs.clear()
        self.modelRequestHeaders.clear()
        self.loadError = None

        # OAuth 注册表按 provider 状态重建；请求分发器在模型重载后统一重建。
        reset_o_auth_providers()

        self.load_models()

        for provider_name, config in self.registeredProviders.items():
            self.apply_provider_config(provider_name, config)

        self._rebuild_dispatcher()

    def get_error(self) -> str | None:
        return self.loadError

    def load_models(self) -> None:
        if self.models_json_path:
            custom_models = self.load_custom_models(self.models_json_path)
        else:
            custom_models = empty_custom_models_result()

        if custom_models["error"]:
            self.loadError = custom_models["error"]
            # Keep built-in models even if custom models failed to load

        built_in_models = self.load_built_in_models(
            custom_models["overrides"], custom_models["modelOverrides"]
        )
        combined = self.merge_custom_models(built_in_models, custom_models["models"])

        # Let OAuth providers modify their models (e.g., update baseUrl)
        for oauth_provider in self.auth_storage.get_o_auth_providers():
            cred = self.auth_storage.get(oauth_provider.id)
            if (
                cred is not None
                and cred.get("type") == "oauth"
                and getattr(oauth_provider, "modifyModels", None)
            ):
                combined = oauth_provider.modify_models(combined, cred)

        cached_openrouter = load_cached_openrouter_models(
            os.path.join(get_agent_dir(), "openrouter-models.json")
        )
        if cached_openrouter:
            existing = {(model.get("provider"), model.get("id")) for model in combined}
            for entry in cached_openrouter:
                model = model_from_openrouter(entry)
                key = (model["provider"], model["id"])
                if model["id"] and key not in existing:
                    combined.append(model)
                    existing.add(key)
        self.models = combined

    def _rebuild_dispatcher(self) -> None:
        """按当前模型表重建请求分发器；缺少 api 实现的模型在请求时得到错误事件。"""
        dispatcher = create_models()
        for provider_name in sorted({model["provider"] for model in self.models}):
            provider = self._build_dispatch_provider(provider_name)
            if provider is not None:
                dispatcher.set_provider(provider)
        self.dispatcher = dispatcher

    def _build_dispatch_provider(self, provider_name: str) -> Provider | None:
        provider_models = [
            model for model in self.models if model["provider"] == provider_name
        ]
        if not provider_models:
            return None
        custom = self.registeredProviders.get(provider_name) or {}
        custom_stream = custom.get("streamSimple")
        custom_api = custom.get("api")
        api_map: dict[str, ProviderStreams] = {}
        for api in {model["api"] for model in provider_models}:
            if custom_stream is not None and api == custom_api:
                api_map[api] = _CustomApiStreams(api, custom_stream)
                continue
            implementation = get_builtin_api_implementation(cast("Api", api))
            if implementation is not None:
                api_map[api] = implementation
        if not api_map:
            return None
        return create_provider(
            CreateProviderOptions(
                id=provider_name,
                name=self.get_provider_display_name(provider_name),
                auth=ProviderAuth(),
                models=cast("list[AnyModel]", provider_models),
                api=api_map,
            )
        )

    def load_built_in_models(
        self,
        overrides: dict[str, ProviderOverride],
        model_overrides: dict[str, dict[str, ModelOverride]],
    ) -> list[Model]:
        result: list[Model] = []
        for provider in get_builtin_providers():
            provider_models = get_builtin_models(provider)
            provider_override = overrides.get(provider)
            per_model_overrides = model_overrides.get(provider)

            for model in provider_models:
                model = dict(model)

                # Apply provider-level baseUrl/headers/compat override
                if provider_override:
                    model["baseUrl"] = provider_override.get("baseUrl") or model.get(
                        "baseUrl"
                    )
                    model["compat"] = merge_compat(
                        cast("dict[str, Any] | None", model.get("compat")),
                        provider_override.get("compat"),
                    )

                # Apply per-model override
                model_override = (
                    per_model_overrides.get(cast(str, model["id"]))
                    if per_model_overrides
                    else None
                )
                if model_override:
                    model = apply_model_override(model, model_override)

                result.append(model)
        return result

    def merge_custom_models(
        self, built_in_models: list[Model], custom_models: list[Model]
    ) -> list[Model]:
        """Merge custom models into built-in list by provider+id (custom wins)."""
        merged = list(built_in_models)
        for custom_model in custom_models:
            existing_index = next(
                (
                    index
                    for index, model in enumerate(merged)
                    if model["provider"] == custom_model["provider"]
                    and model["id"] == custom_model["id"]
                ),
                -1,
            )
            if existing_index >= 0:
                merged[existing_index] = custom_model
            else:
                merged.append(custom_model)
        return merged

    def load_custom_models(self, models_json_path: str) -> CustomModelsResult:
        if not os.path.exists(models_json_path):
            return empty_custom_models_result()

        try:
            with open(models_json_path, encoding="utf-8") as file:
                content = file.read()
            parsed = json.loads(strip_json_comments(content))

            errors = list(validate_models_config.iter_errors(parsed))
            if errors:
                formatted = "\n".join(
                    f"  - {format_validation_path(error)}: {error.message}"
                    for error in errors
                )
                return empty_custom_models_result(
                    f"Invalid models.json schema:\n{formatted or 'Unknown schema error'}\n\nFile: {models_json_path}"
                )

            config: ModelsConfig = parsed

            # Additional validation
            self.validate_config(config)

            overrides: dict[str, ProviderOverride] = {}
            model_overrides: dict[str, dict[str, ModelOverride]] = {}

            for provider_name, provider_config in config["providers"].items():
                if provider_config.get("baseUrl") or provider_config.get("compat"):
                    overrides[provider_name] = {
                        "baseUrl": provider_config.get("baseUrl"),
                        "compat": provider_config.get("compat"),
                    }

                self.store_provider_request_config(provider_name, provider_config)

                if provider_config.get("modelOverrides"):
                    model_overrides[provider_name] = dict(
                        provider_config["modelOverrides"]
                    )
                    for model_id, model_override in provider_config[
                        "modelOverrides"
                    ].items():
                        self.store_model_headers(
                            provider_name, model_id, model_override.get("headers")
                        )

            return {
                "models": self.parse_models(config),
                "overrides": overrides,
                "modelOverrides": model_overrides,
                "error": None,
            }
        except json.JSONDecodeError as error:
            return empty_custom_models_result(
                f"Failed to parse models.json: {error}\n\nFile: {models_json_path}"
            )
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            message = str(error)
            return empty_custom_models_result(
                f"Failed to load models.json: {message}\n\nFile: {models_json_path}"
            )

    def validate_config(self, config: ModelsConfig) -> None:
        built_in_providers = set(get_builtin_providers())

        for provider_name, provider_config in config["providers"].items():
            is_built_in = provider_name in built_in_providers
            has_provider_api = bool(provider_config.get("api"))
            models = provider_config.get("models") or []
            has_model_overrides = bool(provider_config.get("modelOverrides"))

            if len(models) == 0:
                # Override-only config: needs baseUrl, headers, compat, modelOverrides, or some combination.
                if (
                    not provider_config.get("baseUrl")
                    and not provider_config.get("headers")
                    and not provider_config.get("compat")
                    and not has_model_overrides
                ):
                    raise RuntimeError(
                        f'Provider {provider_name}: must specify "baseUrl", "headers", "compat", "modelOverrides", or "models".'
                    )
            elif not is_built_in and not provider_config.get("baseUrl"):
                # Non-built-in providers with custom models require an endpoint.
                raise RuntimeError(
                    f'Provider {provider_name}: "baseUrl" is required when defining custom models.'
                )

            for model_def in models:
                has_model_api = bool(model_def.get("api"))
                if not has_provider_api and not has_model_api and not is_built_in:
                    raise RuntimeError(
                        f'Provider {provider_name}, model {model_def["id"]}: no "api" specified. Set at provider or model level.'
                    )

                if not model_def.get("id"):
                    raise RuntimeError(f'Provider {provider_name}: model missing "id"')
                context_window = model_def.get("contextWindow")
                if context_window is not None and context_window <= 0:
                    raise RuntimeError(
                        f"Provider {provider_name}, model {model_def['id']}: invalid contextWindow"
                    )
                max_tokens = model_def.get("maxTokens")
                if max_tokens is not None and max_tokens <= 0:
                    raise RuntimeError(
                        f"Provider {provider_name}, model {model_def['id']}: invalid maxTokens"
                    )

    def parse_models(self, config: ModelsConfig) -> list[Model]:
        models: list[Model] = []
        built_in_providers = set(get_builtin_providers())

        # Cache built-in defaults (api, baseUrl) per provider, from the first model.
        built_in_defaults_cache: dict[str, dict[str, str]] = {}

        def get_built_in_defaults(provider_name: str) -> dict[str, str] | None:
            if provider_name not in built_in_providers:
                return None
            if provider_name in built_in_defaults_cache:
                return built_in_defaults_cache[provider_name]
            built_in = get_builtin_models(provider_name)
            if len(built_in) == 0:
                return None
            defaults = {"api": built_in[0]["api"], "baseUrl": built_in[0]["baseUrl"]}
            built_in_defaults_cache[provider_name] = defaults
            return defaults

        for provider_name, provider_config in config["providers"].items():
            model_defs = provider_config.get("models") or []
            if len(model_defs) == 0:
                continue  # Override-only, no custom models

            built_in_defaults = get_built_in_defaults(provider_name)

            for model_def in model_defs:
                api = (
                    model_def.get("api")
                    or provider_config.get("api")
                    or (built_in_defaults or {}).get("api")
                )
                if not api:
                    continue

                base_url = (
                    model_def.get("baseUrl")
                    or provider_config.get("baseUrl")
                    or (built_in_defaults or {}).get("baseUrl")
                )
                if not base_url:
                    continue

                compat = merge_compat(
                    provider_config.get("compat"), model_def.get("compat")
                )
                self.store_model_headers(
                    provider_name, model_def["id"], model_def.get("headers")
                )

                default_cost = {
                    "input": 0,
                    "output": 0,
                    "cacheRead": 0,
                    "cacheWrite": 0,
                }
                models.append(
                    {
                        "id": model_def["id"],
                        "name": model_def.get("name") or model_def["id"],
                        "api": api,
                        "provider": provider_name,
                        "baseUrl": base_url,
                        "reasoning": model_def.get("reasoning") or False,
                        "thinkingLevelMap": model_def.get("thinkingLevelMap"),
                        "input": model_def.get("input") or ["text"],
                        "cost": model_def.get("cost") or default_cost,
                        "contextWindow": model_def.get("contextWindow") or 128000,
                        "maxTokens": model_def.get("maxTokens") or 16384,
                        "headers": None,
                        "compat": compat,
                    }
                )

        return models

    def get_all(self) -> list[Model]:
        """Get all models (built-in + custom)."""
        return self.models

    async def get_available(self) -> list[Model]:
        """Get only models that have auth configured (no OAuth refresh)."""
        return [model for model in self.models if self.has_configured_auth(model)]

    def find(self, provider: str, model_id: str) -> Model | None:
        return next(
            (
                model
                for model in self.models
                if model["provider"] == provider and model["id"] == model_id
            ),
            None,
        )

    def has_configured_auth(self, model: Mapping[str, Any]) -> bool:
        provider_api_key = (
            self.providerRequestConfigs.get(model["provider"]) or {}
        ).get("apiKey")
        return self.auth_storage.has_auth(model["provider"]) or (
            provider_api_key is not None
            and is_config_value_configured(provider_api_key)
        )

    def get_model_request_key(self, provider: str, model_id: str) -> str:
        return f"{provider}:{model_id}"

    def store_provider_request_config(
        self, provider_name: str, config: Mapping[str, Any]
    ) -> None:
        if (
            not config.get("apiKey")
            and not config.get("headers")
            and not config.get("authHeader")
        ):
            return

        request_config: ProviderRequestConfig = {}
        if (api_key := config.get("apiKey")) is not None:
            request_config["apiKey"] = cast("str", api_key)
        if (headers := config.get("headers")) is not None:
            request_config["headers"] = cast("dict[str, str]", headers)
        if (auth_header := config.get("authHeader")) is not None:
            request_config["authHeader"] = cast("bool", auth_header)
        self.providerRequestConfigs[provider_name] = request_config

    def store_model_headers(
        self, provider_name: str, model_id: str, headers: dict[str, str] | None = None
    ) -> None:
        key = self.get_model_request_key(provider_name, model_id)
        if not headers:
            self.modelRequestHeaders.pop(key, None)
            return
        self.modelRequestHeaders[key] = headers

    async def get_api_key_and_headers(
        self, model: Mapping[str, Any]
    ) -> ResolvedRequestAuth:
        try:
            provider_config = self.providerRequestConfigs.get(model["provider"])
            provider_env = self.auth_storage.get_provider_env(model["provider"])
            api_key_from_auth_storage = await self.auth_storage.get_api_key(
                model["provider"], {"includeFallback": False}
            )
            api_key = api_key_from_auth_storage
            provider_api_key = (
                provider_config.get("apiKey") if provider_config else None
            )
            if api_key is None and provider_api_key:
                api_key = resolve_config_value_or_throw(
                    provider_api_key,
                    f'API key for provider "{model["provider"]}"',
                    provider_env,
                )

            provider_headers = resolve_headers_or_throw(
                (provider_config or {}).get("headers"),
                f'provider "{model["provider"]}"',
                provider_env,
            )
            model_headers = resolve_headers_or_throw(
                self.modelRequestHeaders.get(
                    self.get_model_request_key(model["provider"], model["id"])
                ),
                f'model "{model["provider"]}/{model["id"]}"',
                provider_env,
            )

            headers: dict[str, str] | None = None
            if model.get("headers") or provider_headers or model_headers:
                headers = {
                    **(model.get("headers") or {}),
                    **(provider_headers or {}),
                    **(model_headers or {}),
                }

            if provider_config and provider_config.get("authHeader"):
                if not api_key:
                    return {
                        "ok": False,
                        "error": f'No API key found for "{model["provider"]}"',
                    }
                headers = {**(headers or {}), "Authorization": f"Bearer {api_key}"}

            return {
                "ok": True,
                "apiKey": api_key,
                "headers": headers if headers else None,
                "env": provider_env if provider_env else None,
            }
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            return {"ok": False, "error": str(error)}

    def get_provider_auth_status(self, provider: str) -> AuthStatus:
        """Auth status including models.json request auth; no command execution."""
        auth_status: AuthStatus = self.auth_storage.get_auth_status(provider)
        if auth_status.get("source"):
            return auth_status

        provider_api_key = (self.providerRequestConfigs.get(provider) or {}).get(
            "apiKey"
        )
        if not provider_api_key:
            return auth_status

        if is_command_config_value(provider_api_key):
            return {"configured": True, "source": "models_json_command"}

        env_var_names = get_config_value_env_var_names(provider_api_key)
        if env_var_names:
            if is_config_value_configured(provider_api_key):
                return {
                    "configured": True,
                    "source": "environment",
                    "label": ", ".join(env_var_names),
                }
            return {"configured": False}

        return {"configured": True, "source": "models_json_key"}

    def get_provider_display_name(self, provider: str) -> str:
        registered_provider = self.registeredProviders.get(provider)
        oauth_provider = next(
            (
                item
                for item in self.auth_storage.get_o_auth_providers()
                if item.id == provider
            ),
            None,
        )

        return (
            (registered_provider or {}).get("name")
            or ((registered_provider or {}).get("oauth") or {}).get("name")
            or (getattr(oauth_provider, "name", None) if oauth_provider else None)
            or BUILT_IN_PROVIDER_DISPLAY_NAMES.get(provider)
            or provider
        )

    async def get_api_key_for_provider(self, provider: str) -> str | None:
        api_key = await self.auth_storage.get_api_key(provider)
        if api_key is not None:
            return api_key

        provider_api_key = (self.providerRequestConfigs.get(provider) or {}).get(
            "apiKey"
        )
        if not provider_api_key:
            return None
        return resolve_config_value_uncached(
            provider_api_key, self.auth_storage.get_provider_env(provider)
        )

    def is_using_o_auth(self, model: Mapping[str, Any]) -> bool:
        cred = self.auth_storage.get(model["provider"])
        return cred is not None and cred.get("type") == "oauth"

    # -- dynamic providers ----------------------------------------------------

    def register_provider(
        self, provider_name: str, config: ProviderConfigInput
    ) -> None:
        """Register a provider dynamically (from extensions)."""
        self.validate_provider_config(provider_name, config)
        self.apply_provider_config(provider_name, config)
        self.upsert_registered_provider(provider_name, config)
        self._rebuild_dispatcher()

    def unregister_provider(self, provider_name: str) -> None:
        """Unregister a provider and reload models from disk."""
        if provider_name not in self.registeredProviders:
            return
        del self.registeredProviders[provider_name]
        self.refresh()

    def upsert_registered_provider(
        self, provider_name: str, config: ProviderConfigInput
    ) -> None:
        existing = self.registeredProviders.get(provider_name)
        if existing is None:
            self.registeredProviders[provider_name] = config
            return
        existing.update(config)

    def validate_provider_config(
        self, provider_name: str, config: ProviderConfigInput
    ) -> None:
        if config.get("streamSimple") and not config.get("api"):
            raise RuntimeError(
                f'Provider {provider_name}: "api" is required when registering streamSimple.'
            )

        models = config.get("models")
        if not models:
            return

        if not config.get("baseUrl"):
            raise RuntimeError(
                f'Provider {provider_name}: "baseUrl" is required when defining models.'
            )
        if not config.get("apiKey") and not config.get("oauth"):
            raise RuntimeError(
                f'Provider {provider_name}: "apiKey" or "oauth" is required when defining models.'
            )

        for model_def in models:
            api = model_def.get("api") or config.get("api")
            if not api:
                raise RuntimeError(
                    f'Provider {provider_name}, model {model_def["id"]}: no "api" specified.'
                )

    def apply_provider_config(
        self, provider_name: str, config: ProviderConfigInput
    ) -> None:
        # Register OAuth provider if provided. The extension surface is a plain
        # mapping; wrap it so the registry can read ``.id``/``.login`` like an
        # OAuthProviderInterface.
        if config.get("oauth"):
            # Ensure the OAuth provider ID matches the provider name
            oauth_provider = SimpleNamespace(
                **{"usesCallbackServer": False, **config["oauth"], "id": provider_name}
            )
            register_o_auth_provider(cast("OAuthProviderInterface", oauth_provider))

        self.store_provider_request_config(provider_name, config)

        models = config.get("models")
        if models:
            # Full replacement: remove existing models for this provider
            self.models = [
                model for model in self.models if model["provider"] != provider_name
            ]

            for model_def in models:
                api = model_def.get("api") or config.get("api")
                self.store_model_headers(
                    provider_name, model_def["id"], model_def.get("headers")
                )

                self.models.append(
                    {
                        "id": model_def["id"],
                        "name": model_def.get("name"),
                        "api": api,
                        "provider": provider_name,
                        "baseUrl": model_def.get("baseUrl") or config.get("baseUrl"),
                        "reasoning": model_def.get("reasoning"),
                        "thinkingLevelMap": model_def.get("thinkingLevelMap"),
                        "input": model_def.get("input"),
                        "cost": model_def.get("cost"),
                        "contextWindow": model_def.get("contextWindow"),
                        "maxTokens": model_def.get("maxTokens"),
                        "headers": None,
                        "compat": model_def.get("compat"),
                    }
                )

            # Apply OAuth modifyModels if credentials exist (e.g., to update baseUrl)
            oauth_config = config.get("oauth") or {}
            if oauth_config.get("modifyModels"):
                cred = self.auth_storage.get(provider_name)
                if cred is not None and cred.get("type") == "oauth":
                    self.models = oauth_config["modifyModels"](self.models, cred)
        elif config.get("baseUrl") or config.get("headers"):
            # Override-only: update baseUrl for existing models. Headers resolve per request.
            self.models = [
                (
                    model
                    if model["provider"] != provider_name
                    else {
                        **model,
                        "baseUrl": config.get("baseUrl") or model.get("baseUrl"),
                    }
                )
                for model in self.models
            ]


UNKNOWN_PROVIDER = "unknown"


def get_provider_login_help() -> str:
    return "Use /login to log into a provider via OAuth or API key."


def format_no_models_available_message() -> str:
    return f"No models available. {get_provider_login_help()}"


def format_no_model_selected_message() -> str:
    return f"No model selected.\n\n{get_provider_login_help()}\n\nThen use /model to select a model."


def format_no_api_key_found_message(provider: str) -> str:
    provider_display = (
        "the selected model" if provider == UNKNOWN_PROVIDER else provider
    )
    return f"No API key found for {provider_display}.\n\n{get_provider_login_help()}"


OPENROUTER_HOST = "openrouter.ai"
NVIDIA_NIM_HOST = "integrate.api.nvidia.com"
CLOUDFLARE_API_HOST = "api.cloudflare.com"
CLOUDFLARE_AI_GATEWAY_HOST = "gateway.ai.cloudflare.com"
OPENCODE_HOST = "opencode.ai"
VERCEL_GATEWAY_HOST = "ai-gateway.vercel.sh"


class _SettingsSource(Protocol):
    def get_enable_install_telemetry(self) -> bool: ...


def matches_host(base_url: str, expected_host: str) -> bool:
    try:
        return urlparse(base_url).hostname == expected_host
    except ValueError:
        return False


def is_open_router_model(model: Model) -> bool:
    return model.get("provider") == "openrouter" or OPENROUTER_HOST in model.get(
        "baseUrl", ""
    )


def is_nvidia_nim_model(model: Model) -> bool:
    return model.get("provider") == "nvidia" or matches_host(
        model.get("baseUrl", ""), NVIDIA_NIM_HOST
    )


def is_cloudflare_model(model: Model) -> bool:
    return (
        model.get("provider") in ("cloudflare-workers-ai", "cloudflare-ai-gateway")
        or matches_host(model.get("baseUrl", ""), CLOUDFLARE_API_HOST)
        or matches_host(model.get("baseUrl", ""), CLOUDFLARE_AI_GATEWAY_HOST)
    )


def is_vercel_gateway_model(model: Model) -> bool:
    return model.get("provider") == "vercel-ai-gateway" or matches_host(
        model.get("baseUrl", ""), VERCEL_GATEWAY_HOST
    )


def get_default_attribution_headers(
    model: Model,
    settings_manager: _SettingsSource,
) -> dict[str, str] | None:
    if not is_install_telemetry_enabled(settings_manager):
        return None

    if is_open_router_model(model):
        return {
            "HTTP-Referer": "https://pi.dev",
            "X-OpenRouter-Title": "seed",
            "X-OpenRouter-Categories": "cli-agent",
        }

    if is_nvidia_nim_model(model):
        return {
            "X-BILLING-INVOKE-ORIGIN": "Seed",
        }

    if is_cloudflare_model(model):
        return {
            "User-Agent": "seed-coding-agent",
        }

    if is_vercel_gateway_model(model):
        return {
            "http-referer": "https://pi.dev",
            "x-title": "seed",
        }

    return None


def get_session_headers(model: Model, session_id: str | None) -> dict[str, str] | None:
    if not session_id:
        return None
    if (
        model.get("provider") != "opencode"
        and model.get("provider") != "opencode-go"
        and not matches_host(model.get("baseUrl", ""), OPENCODE_HOST)
    ):
        return None
    return {"x-opencode-session": session_id, "x-opencode-client": "seed"}


def merge_provider_attribution_headers(
    model: Model,
    settings_manager: _SettingsSource,
    session_id: str | None,
    *header_sources: dict[str, Any] | None,
) -> dict[str, str] | None:
    merged: dict[str, str] = {
        **(get_session_headers(model, session_id) or {}),
        **(get_default_attribution_headers(model, settings_manager) or {}),
    }

    for headers in header_sources:
        if headers:
            merged.update(headers)

    return merged if merged else None


BUILT_IN_PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    "anthropic": "Anthropic",
    "amazon-bedrock": "Amazon Bedrock",
    "ant-ling": "Ant Ling",
    "azure": "Azure OpenAI",
    "cerebras": "Cerebras",
    "cloudflare-ai-gateway": "Cloudflare AI Gateway",
    "cloudflare-workers-ai": "Cloudflare Workers AI",
    "deepseek": "DeepSeek",
    "fireworks": "Fireworks",
    "google": "Google Gemini",
    "google-vertex": "Google Vertex AI",
    "groq": "Groq",
    "huggingface": "Hugging Face",
    "kimi-coding": "Kimi For Coding",
    "mistral": "Mistral",
    "minimax": "MiniMax",
    "minimax-cn": "MiniMax (China)",
    "moonshotai": "Moonshot AI",
    "moonshotai-cn": "Moonshot AI (China)",
    "nvidia": "NVIDIA NIM",
    "opencode": "OpenCode Zen",
    "opencode-go": "OpenCode Go",
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
    "together": "Together AI",
    "vercel-ai-gateway": "Vercel AI Gateway",
    "xai": "xAI",
    "zai": "ZAI Coding Plan (Global)",
    "zai-coding-cn": "ZAI Coding Plan (China)",
    "xiaomi": "Xiaomi MiMo",
    "xiaomi-token-plan-cn": "Xiaomi MiMo Token Plan (China)",
    "xiaomi-token-plan-ams": "Xiaomi MiMo Token Plan (Amsterdam)",
    "xiaomi-token-plan-sgp": "Xiaomi MiMo Token Plan (Singapore)",
}


class OAuthCredential(OAuthCredentials, total=False):
    type: str  # "oauth"


AuthCredential = dict[str, Any]

AuthStorageData = dict[str, AuthCredential]

AuthSource = Literal[
    "stored",
    "runtime",
    "environment",
    "fallback",
    "models_json_key",
    "models_json_command",
]


class AuthStatus(TypedDict, total=False):
    configured: bool
    source: AuthSource
    label: str


class GetApiKeyOptions(TypedDict, total=False):
    includeFallback: bool


class LockResult(TypedDict, total=False):
    result: Any
    next: str


AUTH_FILE_WRITE_OPTIONS: dict[str, Any] = {"encoding": "utf-8", "mode": 0o600}

_LOCK_STALE_MS = 30000


def _lock_path(path: str) -> str:
    return f"{path}.lock"


def _lock_is_stale(lock_path: str) -> bool:
    try:
        return (time.time() - os.stat(lock_path).st_mtime) * 1000 > _LOCK_STALE_MS
    except OSError:
        return False


def acquire_lock_sync_with_retry(
    path: str, max_attempts: int = 10, delay_ms: float = 20
) -> Callable[[], None]:
    lock_path = _lock_path(path)
    dir_name = os.path.dirname(lock_path)
    if dir_name and not os.path.exists(dir_name):
        os.makedirs(dir_name, exist_ok=True)

    last_error: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            return lambda: release_lock(lock_path)
        except FileExistsError as error:
            last_error = error
            if _lock_is_stale(lock_path):
                release_lock(lock_path)
            if attempt == max_attempts:
                raise
            time.sleep(delay_ms / 1000)
    raise RuntimeError("Failed to acquire auth storage lock") from last_error


async def acquire_lock_async_with_retry(
    path: str,
    max_attempts: int = 10,
    delay_ms: float = 100,
) -> Callable[[], Awaitable[None]]:
    """``lockfile.lock`` with retries, exponential backoff and 30s staleness."""
    lock_path = _lock_path(path)
    dir_name = os.path.dirname(lock_path)
    if dir_name and not os.path.exists(dir_name):
        os.makedirs(dir_name, exist_ok=True)

    for attempt in range(1, max_attempts + 1):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)

            async def release() -> None:
                release_lock(lock_path)

            return release
        except FileExistsError:
            if _lock_is_stale(lock_path):
                release_lock(lock_path)
            if attempt == max_attempts:
                raise
            await asyncio.sleep(min(delay_ms * 2 ** (attempt - 1), 10000) / 1000)
    raise RuntimeError("Failed to acquire auth storage lock")


def release_lock(lock_path: str) -> None:
    with suppress(OSError):
        os.remove(lock_path)


class AuthStorageBackend(Protocol):
    def withLock(self, fn: Callable[[str | None], LockResult]) -> Any: ...  # noqa: N802 - AuthStorageBackend 协议方法名

    async def withLockAsync(  # noqa: N802 - AuthStorageBackend 协议方法名
        self, fn: Callable[[str | None], Awaitable[LockResult]]
    ) -> Any: ...


class FileAuthStorageBackend:
    def __init__(self, auth_path: str | None = None) -> None:
        self.auth_path = normalize_path(
            auth_path or os.path.join(get_agent_dir(), "auth.json")
        )

    def ensure_parent_dir(self) -> None:
        dir_name = os.path.dirname(self.auth_path)
        if dir_name and not os.path.exists(dir_name):
            os.makedirs(dir_name, mode=0o700, exist_ok=True)

    def ensure_file_exists(self) -> None:
        if not os.path.exists(self.auth_path):
            with open(
                self.auth_path, "w", encoding=AUTH_FILE_WRITE_OPTIONS["encoding"]
            ) as file:
                file.write("{}")
            os.chmod(self.auth_path, 0o600)

    def acquire_lock_sync_with_retry(self, path: str) -> Callable[[], None]:
        return acquire_lock_sync_with_retry(path)

    def withLock(self, fn: Callable[[str | None], LockResult]) -> Any:  # noqa: N802 - AuthStorageBackend 协议方法名
        self.ensure_parent_dir()
        self.ensure_file_exists()

        release: Callable[[], None] | None = None
        try:
            release = self.acquire_lock_sync_with_retry(self.auth_path)
            current = None
            if os.path.exists(self.auth_path):
                with open(
                    self.auth_path, encoding=AUTH_FILE_WRITE_OPTIONS["encoding"]
                ) as file:
                    current = file.read()
            locked = fn(current)
            next = locked.get("next")
            if next is not None:
                with open(
                    self.auth_path, "w", encoding=AUTH_FILE_WRITE_OPTIONS["encoding"]
                ) as file:
                    file.write(next)
                os.chmod(self.auth_path, 0o600)
            return locked.get("result")
        finally:
            if release is not None:
                release()

    async def withLockAsync(  # noqa: N802 - AuthStorageBackend 协议方法名
        self, fn: Callable[[str | None], Awaitable[LockResult]]
    ) -> Any:
        self.ensure_parent_dir()
        self.ensure_file_exists()

        release: Callable[[], Awaitable[None]] | None = None
        try:
            release = await acquire_lock_async_with_retry(self.auth_path)
            current = None
            if os.path.exists(self.auth_path):
                current = await asyncio.to_thread(
                    Path(self.auth_path).read_text,
                    encoding=AUTH_FILE_WRITE_OPTIONS["encoding"],
                )
            locked = await fn(current)
            next = locked.get("next")
            if next is not None:
                await asyncio.to_thread(
                    Path(self.auth_path).write_text,
                    next,
                    encoding=AUTH_FILE_WRITE_OPTIONS["encoding"],
                )
                os.chmod(self.auth_path, 0o600)
            return locked.get("result")
        finally:
            if release is not None:
                with suppress(Exception):  # 解锁失败不得覆盖主路径结果
                    await release()


class InMemoryAuthStorageBackend:
    def __init__(self) -> None:
        self.value: str | None = None

    def withLock(self, fn: Callable[[str | None], LockResult]) -> Any:  # noqa: N802 - AuthStorageBackend 协议方法名
        locked = fn(self.value)
        next = locked.get("next")
        if next is not None:
            self.value = next
        return locked.get("result")

    async def withLockAsync(  # noqa: N802 - AuthStorageBackend 协议方法名
        self, fn: Callable[[str | None], Awaitable[LockResult]]
    ) -> Any:
        locked = await fn(self.value)
        next = locked.get("next")
        if next is not None:
            self.value = next
        return locked.get("result")


class AuthStorage:
    """Credential storage backed by a JSON file (``auth.json``)."""

    def __init__(self, storage: AuthStorageBackend) -> None:
        self.data: AuthStorageData = {}
        self.runtimeOverrides: dict[str, str] = {}
        self.loadError: BaseException | None = None
        self.errors: list[BaseException] = []
        self.storage = storage
        self.reload()

    @staticmethod
    def create(auth_path: str | None = None) -> AuthStorage:
        return AuthStorage(
            FileAuthStorageBackend(
                auth_path or os.path.join(get_agent_dir(), "auth.json")
            )
        )

    @staticmethod
    def from_storage(storage: AuthStorageBackend) -> AuthStorage:
        return AuthStorage(storage)

    @staticmethod
    def in_memory(data: AuthStorageData | None = None) -> AuthStorage:
        storage = InMemoryAuthStorageBackend()
        storage.withLock(
            lambda _current: {
                "result": None,
                "next": json.dumps(data or {}, indent=2, ensure_ascii=False),
            }
        )
        return AuthStorage.from_storage(storage)

    def set_runtime_api_key(self, provider: str, api_key: str) -> None:
        """Set a runtime API key override (not persisted to disk)."""
        self.runtimeOverrides[provider] = api_key

    def remove_runtime_api_key(self, provider: str) -> None:
        """Remove a runtime API key override."""
        self.runtimeOverrides.pop(provider, None)

    def record_error(self, error: Any) -> None:
        normalized_error = (
            error if isinstance(error, BaseException) else RuntimeError(str(error))
        )
        self.errors.append(normalized_error)

    def parse_storage_data(self, content: str | None) -> AuthStorageData:
        if not content:
            return {}
        return json.loads(content)

    def reload(self) -> None:
        """Reload credentials from storage."""
        content: list[str | None] = [None]

        def read(current: str | None) -> LockResult:
            content[0] = current
            return {"result": None}

        try:
            self.storage.withLock(read)
            self.data = self.parse_storage_data(content[0])
            self.loadError = None
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            self.loadError = error
            self.record_error(error)

    def persist_provider_change(
        self, provider: str, credential: AuthCredential | None
    ) -> None:
        if self.loadError:
            return

        def persist(current: str | None) -> LockResult:
            current_data = self.parse_storage_data(current)
            merged: AuthStorageData = {**current_data}
            if credential is not None:
                merged[provider] = credential
            else:
                merged.pop(provider, None)
            return {
                "result": None,
                "next": json.dumps(merged, indent=2, ensure_ascii=False),
            }

        try:
            self.storage.withLock(persist)
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            self.record_error(error)

    def get(self, provider: str) -> AuthCredential | None:
        """Get credential for a provider."""
        return self.data.get(provider)

    def get_provider_env(self, provider: str) -> dict[str, str] | None:
        """Get provider-scoped environment values for an API key credential."""
        cred = self.data.get(provider)
        if cred is not None and cred.get("type") == "api_key" and cred.get("env"):
            return dict(cred["env"])
        return None

    def set(self, provider: str, credential: AuthCredential) -> None:
        """Set credential for a provider."""
        self.data[provider] = credential
        self.persist_provider_change(provider, credential)

    def remove(self, provider: str) -> None:
        """Remove credential for a provider."""
        self.data.pop(provider, None)
        self.persist_provider_change(provider, None)

    def list(self) -> builtins.list[str]:
        """List all providers with credentials."""
        return builtins.list(self.data.keys())

    def has(self, provider: str) -> bool:
        """Check if credentials exist for a provider in auth.json."""
        return provider in self.data

    def has_auth(self, provider: str) -> bool:
        """Any form of auth configured for a provider; does not refresh OAuth."""
        if provider in self.runtimeOverrides:
            return True
        if self.data.get(provider):
            return True
        return bool(get_env_api_key(provider))

    def get_auth_status(self, provider: str) -> AuthStatus:
        """Auth status without exposing credential values or refreshing tokens."""
        if self.data.get(provider):
            return {"configured": True, "source": "stored"}

        if provider in self.runtimeOverrides:
            return {"configured": False, "source": "runtime", "label": "--api-key"}

        env_keys = find_env_keys(provider)
        if env_keys and env_keys[0]:
            return {"configured": False, "source": "environment", "label": env_keys[0]}

        return {"configured": False}

    def get_all(self) -> AuthStorageData:
        """Get all credentials (for passing to getOAuthApiKey)."""
        return {**self.data}

    def drain_errors(self) -> builtins.list[BaseException]:
        drained = list(self.errors)
        self.errors = []
        return drained

    async def login(
        self, provider_id: OAuthProviderId, callbacks: OAuthLoginCallbacks
    ) -> None:
        """Login to an OAuth provider."""
        provider = get_o_auth_provider(provider_id)
        if provider is None:
            raise RuntimeError(f"Unknown OAuth provider: {provider_id}")

        credentials = await provider.login(callbacks)
        self.set(provider_id, {"type": "oauth", **credentials})

    def logout(self, provider: str) -> None:
        """Logout from a provider."""
        self.remove(provider)

    async def refresh_oauth_token_with_lock(
        self,
        provider_id: OAuthProviderId,
    ) -> dict[str, Any] | None:
        """Refresh OAuth token with backend locking to prevent race conditions."""
        provider = get_o_auth_provider(provider_id)
        if provider is None:
            return None

        async def refresh(current: str | None) -> LockResult:
            current_data = self.parse_storage_data(current)
            self.data = current_data
            self.loadError = None

            cred = current_data.get(provider_id)
            if cred is None or cred.get("type") != "oauth":
                return {"result": None}

            if time.time() * 1000 < cred["expires"]:
                return {
                    "result": {
                        "apiKey": provider.get_api_key(cast(OAuthCredentials, cred)),
                        "newCredentials": cred,
                    }
                }

            oauth_creds: dict[str, OAuthCredentials] = {}
            for key, value in current_data.items():
                if value.get("type") == "oauth":
                    # 已按 type 判别为 oauth 凭据，TypedDict 联合无法表达该收窄。
                    oauth_creds[key] = cast(OAuthCredentials, value)

            refreshed = await get_o_auth_api_key(provider_id, oauth_creds)
            if not refreshed:
                return {"result": None}

            merged: AuthStorageData = {
                **current_data,
                provider_id: {"type": "oauth", **refreshed["newCredentials"]},
            }
            self.data = merged
            self.loadError = None
            return {
                "result": refreshed,
                "next": json.dumps(merged, indent=2, ensure_ascii=False),
            }

        return await self.storage.withLockAsync(refresh)

    async def get_api_key(
        self, provider_id: str, options: GetApiKeyOptions | None = None
    ) -> str | None:
        """Get API key for a provider.

        Priority:
        1. Runtime override (CLI --api-key)
        2. API key from auth.json
        3. OAuth token from auth.json (auto-refreshed with locking)
        4. Environment variable
        """
        # Runtime override takes highest priority
        runtime_key = self.runtimeOverrides.get(provider_id)
        if runtime_key:
            return runtime_key

        cred = self.data.get(provider_id)

        if cred is not None and cred.get("type") == "api_key":
            return resolve_config_value(cred["key"], cred.get("env"))

        if cred is not None and cred.get("type") == "oauth":
            provider = get_o_auth_provider(provider_id)
            if provider is None:
                # Unknown OAuth provider, can't get API key
                return None

            # Check if token needs refresh
            needs_refresh = time.time() * 1000 >= cred["expires"]

            if needs_refresh:
                # Use locked refresh to prevent race conditions
                try:
                    result = await self.refresh_oauth_token_with_lock(provider_id)
                    if result:
                        return result["apiKey"]
                except Exception as error:  # noqa: BLE001 - mirrors the source's catch
                    self.record_error(error)
                    # Refresh failed - re-read file to check if another instance succeeded
                    self.reload()
                    updated_cred = self.data.get(provider_id)

                    if (
                        updated_cred is not None
                        and updated_cred.get("type") == "oauth"
                        and time.time() * 1000 < updated_cred["expires"]
                    ):
                        # Another instance refreshed successfully, use those credentials
                        return provider.get_api_key(
                            cast(OAuthCredentials, updated_cred)
                        )

                    # Refresh truly failed - return None so model discovery skips this provider
                    return None
            else:
                # Token not expired, use current access token
                return provider.get_api_key(cast(OAuthCredentials, cred))

        if options is not None and options.get("includeFallback") is False:
            return None

        # Fall back to environment variable
        env_key = get_env_api_key(provider_id)
        if env_key:
            return env_key

        return None

    def get_o_auth_providers(self) -> builtins.list[Any]:
        """Get all registered OAuth providers."""
        return get_o_auth_providers()


# Cache for shell command results (persists for process lifetime)
_command_result_cache: dict[str, str | None] = {}
ENV_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ENV_VAR_NAME_PREFIX_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*")


class TemplatePartLiteral(TypedDict):
    type: Literal["literal"]
    value: str


class TemplatePartEnv(TypedDict):
    type: Literal["env"]
    name: str


TemplatePart = TemplatePartLiteral | TemplatePartEnv


class ConfigValueCommand(TypedDict):
    type: Literal["command"]
    config: str


class ConfigValueTemplate(TypedDict):
    type: Literal["template"]
    parts: list[TemplatePart]


ConfigValueReference = ConfigValueCommand | ConfigValueTemplate


def append_literal(parts: list[TemplatePart], value: str) -> None:
    if not value:
        return
    previous_part = parts[-1] if parts else None
    if previous_part is not None and previous_part["type"] == "literal":
        previous_part["value"] += value  # type: ignore[index]
        return
    parts.append(TemplatePartLiteral(type="literal", value=value))


def parse_config_value_template(config: str) -> list[TemplatePart]:
    parts: list[TemplatePart] = []
    index = 0

    while index < len(config):
        dollar_index = config.find("$", index)
        if dollar_index < 0:
            append_literal(parts, config[index:])
            break

        append_literal(parts, config[index:dollar_index])
        next_char = config[dollar_index + 1] if dollar_index + 1 < len(config) else None

        if next_char == "$" or next_char == "!":
            append_literal(parts, next_char)
            index = dollar_index + 2
            continue

        if next_char == "{":
            end_index = config.find("}", dollar_index + 2)
            if end_index < 0:
                append_literal(parts, "$")
                index = dollar_index + 1
                continue

            name = config[dollar_index + 2 : end_index]
            if ENV_VAR_NAME_RE.match(name):
                parts.append(TemplatePartEnv(type="env", name=name))
            else:
                append_literal(parts, config[dollar_index : end_index + 1])
            index = end_index + 1
            continue

        match = ENV_VAR_NAME_PREFIX_RE.match(config[dollar_index + 1 :])
        if match:
            parts.append(TemplatePartEnv(type="env", name=match.group(0)))
            index = dollar_index + 1 + len(match.group(0))
            continue

        append_literal(parts, "$")
        index = dollar_index + 1

    return parts


def parse_config_value_reference(config: str) -> ConfigValueReference:
    if config.startswith("!"):
        return ConfigValueCommand(type="command", config=config)

    return ConfigValueTemplate(
        type="template", parts=parse_config_value_template(config)
    )


def resolve_env_config_value(
    name: str, env: dict[str, str] | None = None
) -> str | None:
    return (env.get(name) if env else None) or os.environ.get(name) or None


def get_template_env_var_names(parts: list[TemplatePart]) -> list[str]:
    names: list[str] = []
    for part in parts:
        if part["type"] != "env" or part["name"] in names:
            continue
        names.append(part["name"])
    return names


def resolve_template(
    parts: list[TemplatePart], env: dict[str, str] | None = None
) -> str | None:
    resolved = ""
    for part in parts:
        if part["type"] == "literal":
            resolved += part["value"]
            continue
        env_value = resolve_env_config_value(part["name"], env)
        if env_value is None:
            return None
        resolved += env_value
    return resolved


def get_config_value_env_var_names(config: str) -> list[str]:
    reference = parse_config_value_reference(config)
    return (
        get_template_env_var_names(reference["parts"])
        if reference["type"] == "template"
        else []
    )


def get_missing_config_value_env_var_names(
    config: str, env: dict[str, str] | None = None
) -> list[str]:
    return [
        name
        for name in get_config_value_env_var_names(config)
        if resolve_env_config_value(name, env) is None
    ]


def is_command_config_value(config: str) -> bool:
    return parse_config_value_reference(config)["type"] == "command"


def is_config_value_configured(config: str, env: dict[str, str] | None = None) -> bool:
    return len(get_missing_config_value_env_var_names(config, env)) == 0


def resolve_config_value(config: str, env: dict[str, str] | None = None) -> str | None:
    """Resolve a config value (API key, header value, etc.) to an actual value."""
    reference = parse_config_value_reference(config)
    if reference["type"] == "command":
        return execute_command(reference["config"])
    return resolve_template(reference["parts"], env)


def _execute_with_configured_shell(command: str) -> dict[str, object]:
    try:
        shell_config = get_shell_config()
        shell = shell_config["shell"]
        args = list(shell_config.get("args", []))
        command_transport = shell_config.get("commandTransport")
        command_from_stdin = command_transport == "stdin"
        argv = list(args) if command_from_stdin else [*args, command]
        try:
            result = subprocess.run(
                [shell, *argv],
                input=command if command_from_stdin else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.PIPE if command_from_stdin else subprocess.DEVNULL,
                timeout=10,
                text=True,
                check=False,
            )
        except FileNotFoundError:
            return {"executed": False, "value": None}
        except subprocess.SubprocessError, OSError:
            return {"executed": True, "value": None}

        if result.returncode != 0:
            return {"executed": True, "value": None}

        value = (result.stdout or "").strip()
        return {"executed": True, "value": value or None}
    except Exception:  # noqa: BLE001 - mirrors the source's catch-all
        return {"executed": False, "value": None}


def _execute_with_default_shell(command: str) -> str | None:
    try:
        result = subprocess.run(
            command,
            shell=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            text=True,
            check=False,
        )
        output = (result.stdout or "").strip()
        return output or None
    except Exception:  # noqa: BLE001 - mirrors the source's catch-all
        return None


def execute_command_uncached(command_config: str) -> str | None:
    command = command_config[1:]
    if sys.platform == "win32":
        configured_result = _execute_with_configured_shell(command)
        if configured_result["executed"]:
            return configured_result["value"]  # type: ignore[return-value]
        return _execute_with_default_shell(command)
    return _execute_with_default_shell(command)


def execute_command(command_config: str) -> str | None:
    if command_config in _command_result_cache:
        return _command_result_cache[command_config]

    result = execute_command_uncached(command_config)
    _command_result_cache[command_config] = result
    return result


def resolve_config_value_uncached(
    config: str, env: dict[str, str] | None = None
) -> str | None:
    """Resolve all header values using the same resolution logic as API keys."""
    reference = parse_config_value_reference(config)
    if reference["type"] == "command":
        return execute_command_uncached(reference["config"])
    return resolve_template(reference["parts"], env)


def resolve_config_value_or_throw(
    config: str, description: str, env: dict[str, str] | None = None
) -> str:
    resolved_value = resolve_config_value_uncached(config, env)
    if resolved_value is not None:
        return resolved_value

    reference = parse_config_value_reference(config)
    if reference["type"] == "command":
        raise RuntimeError(
            f"Failed to resolve {description} from shell command: {reference['config'][1:]}"
        )

    if reference["type"] == "template":
        missing_env_vars = get_missing_config_value_env_var_names(config, env)
        if len(missing_env_vars) == 1:
            raise RuntimeError(
                f"Failed to resolve {description} from environment variable: {missing_env_vars[0]}"
            )
        if len(missing_env_vars) > 1:
            raise RuntimeError(
                f"Failed to resolve {description} from environment variables: {', '.join(missing_env_vars)}"
            )

    raise RuntimeError(f"Failed to resolve {description}")


def resolve_headers_or_throw(
    headers: dict[str, str] | None,
    description: str,
    env: dict[str, str] | None = None,
) -> dict[str, str] | None:
    if not headers:
        return None
    resolved: dict[str, str] = {}
    for key, value in headers.items():
        resolved[key] = resolve_config_value_or_throw(
            value, f'{description} header "{key}"', env
        )
    return resolved if resolved else None
