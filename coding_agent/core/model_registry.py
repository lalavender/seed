"""Built-in plus custom model registry.

The TypeBox schemas become plain JSON Schema dicts validated with ``jsonschema``;
schema diagnostics therefore use jsonschema's message text instead of TypeBox's.
"""

import builtins
import json
import os
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Protocol, Required, TypedDict, cast

from jsonschema import Draft7Validator
from jsonschema.exceptions import ValidationError

from ai.auth.types import ProviderAuth
from ai.model.models import (
    CreateProviderOptions,
    Models,
    Provider,
    create_models,
    create_provider,
)
from ai.oauth import (
    OAuthProviderInterface,
    register_o_auth_provider,
    reset_o_auth_providers,
)
from ai.providers.all import (
    get_builtin_api_implementation,
    get_builtin_models,
    get_builtin_providers,
)
from ai.providers.compat_schema import ProviderCompatSchema
from ai.providers.model_schema import (
    ModelCostSchema,
    ModelInputModalitySchema,
    ThinkingLevelMapSchema,
)
from ai.types import AnyModel, Api, ProviderStreams

from ..config import get_agent_dir
from ..utils.json import strip_json_comments
from ..utils.paths import normalize_path
from .provider_display_names import BUILT_IN_PROVIDER_DISPLAY_NAMES
from .resolve_config_value import (
    get_config_value_env_var_names,
    is_command_config_value,
    is_config_value_configured,
    resolve_config_value_or_throw,
    resolve_config_value_uncached,
    resolve_headers_or_throw,
)

if TYPE_CHECKING:
    from .auth_storage import AuthStatus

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
