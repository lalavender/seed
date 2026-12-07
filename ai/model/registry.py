"""模型目录、provider 构建与刷新协调."""

import asyncio
import copy
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Required, TypedDict, cast

from ..auth.context import default_provider_auth_context
from ..auth.credential_store import InMemoryCredentialStore
from ..auth.resolve import (
    AuthResolutionOverrides,
    refresh_stored_o_auth_credential,
    resolve_provider_auth,
)
from ..auth.types import (
    ApiKeyAuthInput,
    ApiKeyCredential,
    AuthCheck,
    AuthCheckInput,
    AuthContext,
    AuthInteraction,
    AuthOperationOptions,
    AuthResult,
    AuthType,
    Credential,
    CredentialStore,
    LoginOptions,
    OAuthCredential,
    ProviderAuth,
    ProviderAuthInteraction,
)
from ..types import (
    AnyModel,
    Api,
    AssistantImages,
    AssistantMessage,
    AssistantMessageEventStream,
    ClassifierApi,
    ClassifierContext,
    ClassifierModel,
    ClassifierOptions,
    ClassifierResult,
    Context,
    DeferredCancelOptions,
    DeferredFetchOptions,
    DeferredHandle,
    ImageApi,
    ImageModel,
    ImagesContext,
    ImagesOptions,
    Model,
    ModelType,
    ProviderClassifier,
    ProviderHeaders,
    ProviderImages,
    ProviderStreams,
    SimpleStreamOptions,
    StreamOptions,
    TranscriptContext,
)
from ..utils.abort import (
    AbortController,
    AbortSignal,
    operation_signal,
    race_with_abort_signal,
)
from ..utils.async_utils import maybe_await as _maybe_await
from ..utils.model_support import (
    ModelsError,
    assert_chat_model,
    assert_classifier_model,
    assert_image_model,
    classifier_error_result,
    get_model_type,
    image_error_result,
    is_model_type,
)
from ..utils.model_support import models_are_equal as models_are_equal
from ..utils.streaming import lazy_stream
from ..utils.text import normalize_context
from .store import (
    InMemoryModelsStore,
    ModelsStore,
    ModelsStoreEntry,
)

SUPPORTED_MODEL_TYPES: tuple[ModelType, ...] = ("chat", "image", "classifier")


class ModelsPublication(TypedDict, total=False):
    """provider 选择的持久化目录及其同步状态更新."""

    # 省略表示不改变存储；显式 None 表示删除。
    persist: ModelsStoreEntry | None
    update: Callable[[], None]


class RefreshModelsContext(TypedDict, total=False):
    """传给 provider ``refreshModels`` 的上下文."""

    credential: Credential
    stored: ModelsStoreEntry
    publish: Required[Callable[[ModelsPublication], Awaitable[bool]]]
    allowNetwork: Required[bool]
    force: bool
    signal: Required[AbortSignal]


class ModelsRefreshOptions(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    allowNetwork: bool
    # 将刷新限制在这些 provider ID。未知和静态 provider 会被忽略。
    providers: Sequence[str]
    # 跳过 provider 新鲜度检查，在允许网络访问时立即获取。
    force: bool
    signal: AbortSignal


class ModelsRefreshResult(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    aborted: bool
    errors: dict[str, BaseException]


class ModelsRequestTransforms(TypedDict, total=False):
    """在 provider 分发前转换完全组装好的 model/auth/请求头."""

    transformHeaders: Callable[
        [ProviderHeaders], ProviderHeaders | Awaitable[ProviderHeaders]
    ]


type ModelsApiStreamOptions = StreamOptions  # 加上 ModelsRequestTransforms
type ModelsSimpleStreamOptions = SimpleStreamOptions  # 加上 ModelsRequestTransforms
type ModelsDeferredFetchOptions = DeferredFetchOptions  # 加上 ModelsRequestTransforms
type ModelsDeferredCancelOptions = DeferredCancelOptions  # 加上 ModelsRequestTransforms
type ModelsImagesOptions = ImagesOptions  # 加上 ModelsRequestTransforms
type ModelsClassifierOptions = ClassifierOptions  # 加上 ModelsRequestTransforms


def has_known_model_type(model: AnyModel) -> bool:
    """存储的模型可能带有只有较新版本才知道的类型."""
    return get_model_type(model) in SUPPORTED_MODEL_TYPES


def with_known_model_types(entry: ModelsStoreEntry) -> ModelsStoreEntry:
    return {
        **entry,
        "models": [model for model in entry["models"] if has_known_model_type(model)],
    }


@dataclass
class Provider:
    """具体运行时单元：元数据、鉴权、模型列表和操作."""

    id: str
    name: str
    auth: ProviderAuth
    get_models: Callable[[], Sequence[Model[Api]]]
    stream: Callable[
        [Model[Api], TranscriptContext, StreamOptions | None],
        AssistantMessageEventStream,
    ]
    stream_simple: Callable[
        [Model[Api], TranscriptContext, SimpleStreamOptions | None],
        AssistantMessageEventStream,
    ]
    base_url: str | None = None
    headers: ProviderHeaders | None = None
    get_all_models: Callable[[], Sequence[AnyModel]] | None = None
    refresh_models: Callable[[RefreshModelsContext], Awaitable[None]] | None = None
    filter_models: (
        Callable[[Sequence[Model[Api]], Credential | None], Sequence[Model[Api]]] | None
    ) = None
    filter_all_models: (
        Callable[[Sequence[AnyModel], Credential | None], Sequence[AnyModel]] | None
    ) = None
    fetch_deferred: Callable[..., AssistantMessageEventStream] | None = None
    cancel_deferred: Callable[..., Awaitable[None]] | None = None
    generate_images: Callable[..., Awaitable[AssistantImages]] | None = None
    classify: Callable[..., Awaitable[ClassifierResult]] | None = None


@dataclass
class CreateModelsOptions:
    """构造模型集合时可注入依赖；缺省时各字段由调用方按需创建."""

    credentials: CredentialStore | None = None
    models_store: ModelsStore | None = None
    auth_context: AuthContext | None = None


def merge_headers(
    base: ProviderHeaders | None, override: ProviderHeaders | None
) -> ProviderHeaders | None:
    if not base and not override:
        return None
    merged: ProviderHeaders = dict(base or {})
    for name, value in (override or {}).items():
        lower_name = name.lower()
        for existing_name in [key for key in merged if key.lower() == lower_name]:
            del merged[existing_name]
        merged[name] = value
    return merged


class Models:
    """provider 的运行时集合，外加鉴权应用和请求便捷方法."""

    def __init__(self, options: CreateModelsOptions | None = None) -> None:
        """建立空的 provider 表与凭据存储."""
        options = options or CreateModelsOptions()
        self._providers: dict[str, Provider] = {}
        self._credentials: CredentialStore = (
            options.credentials or InMemoryCredentialStore()
        )
        self._models_store: ModelsStore = options.models_store or InMemoryModelsStore()
        self._auth_context: AuthContext = (
            options.auth_context or default_provider_auth_context()
        )
        self._refresh_generations: dict[str, int] = {}
        self._refresh_controllers: dict[str, AbortController] = {}
        self._publication_chains: dict[str, asyncio.Future[Any]] = {}

    # -- provider 集合 ------------------------------------------------

    def set_provider(self, provider: Provider) -> None:
        """登记一个 provider，同 id 的旧条目会被替换."""
        self._supersede_provider_refresh(provider.id)
        self._providers[provider.id] = provider

    def delete_provider(self, id: str) -> None:
        """移除指定 provider；不存在时静默返回."""
        self._supersede_provider_refresh(id)
        self._providers.pop(id, None)

    def clear_providers(self) -> None:
        """清空全部 provider，并让进行中的刷新失效."""
        for id in {*self._providers, *self._refresh_controllers}:
            self._supersede_provider_refresh(id)
        self._providers.clear()

    def get_providers(self) -> list[Provider]:
        """返回当前已登记的 provider 列表."""
        return list(self._providers.values())

    def get_provider(self, id: str) -> Provider | None:
        """按 id 取 provider；不存在返回 None."""
        return self._providers.get(id)

    # -- 模型读取 --------------------------------------------------------

    def get_models(self, provider: str | None = None) -> list[Model[Api]]:
        """按模型类型、ID 和 provider 判断相等。任一侧缺失时为 False."""
        if provider is not None:
            entry = self._providers.get(provider)
            if entry is None:
                return []
            try:
                return list(entry.get_models())
            except Exception:  # noqa: BLE001
                return []

        models: list[Model[Api]] = []
        for entry in self._providers.values():
            try:
                models.extend(entry.get_models())
            except Exception:  # noqa: BLE001, S112 - 行为异常的 provider 返回空模型列表
                continue
        return models

    def get_all_models(self, provider: str | None = None) -> list[AnyModel]:
        """返回全部模型；给定 provider 时只返回它的."""
        if provider is not None:
            entry = self._providers.get(provider)
            if entry is None:
                return []
            try:
                return list(
                    entry.get_all_models()
                    if entry.get_all_models
                    else entry.get_models()
                )
            except Exception:  # noqa: BLE001
                return []

        models: list[AnyModel] = []
        for entry in self._providers.values():
            try:
                models.extend(
                    entry.get_all_models()
                    if entry.get_all_models
                    else entry.get_models()
                )
            except Exception:  # noqa: BLE001, S112 - 行为异常的 provider 返回空模型列表
                continue
        return models

    def get_models_of_type(
        self, type: ModelType, provider: str | None = None
    ) -> list[AnyModel]:
        """按模型类型筛选，返回该类型下的所有模型."""
        return [
            model
            for model in self.get_all_models(provider)
            if is_model_type(model, type)
        ]

    def get_model(self, provider: str, id: str) -> Model[Api] | None:
        """按 provider 与 id 精确取模型；没有时返回 None."""
        return next(
            (model for model in self.get_models(provider) if model["id"] == id), None
        )

    def get_model_of_type(
        self, type: ModelType, provider: str, id: str
    ) -> AnyModel | None:
        """按类型取模型，命中第一个即返回."""
        return next(
            (
                model
                for model in self.get_models_of_type(type, provider)
                if model["id"] == id
            ),
            None,
        )

    # -- 刷新 ------------------------------------------------------------

    def _supersede_provider_refresh(self, provider_id: str) -> int:
        generation = self._refresh_generations.get(provider_id, 0) + 1
        self._refresh_generations[provider_id] = generation
        previous = self._refresh_controllers.pop(provider_id, None)
        if previous is not None:
            previous.abort()
        return generation

    def _begin_provider_refresh(self, provider_id: str) -> tuple[int, AbortController]:
        generation = self._supersede_provider_refresh(provider_id)
        controller = AbortController()
        self._refresh_controllers[provider_id] = controller
        return generation, controller

    def _publish_provider_models(
        self,
        provider_id: str,
        generation: int,
        signal: AbortSignal,
        publication: ModelsPublication,
    ) -> Awaitable[bool]:
        previous = self._publication_chains.get(provider_id)

        async def queued() -> bool:
            if previous is not None:
                # 先前发布失败只会解除链的阻塞。
                with suppress(Exception):
                    await previous
            if (
                signal.aborted
                or self._refresh_generations.get(provider_id) != generation
            ):
                return False

            persist = publication.get("persist", _UNSET)
            if persist is None and "persist" in publication:
                await self._models_store.delete(provider_id, {"signal": signal})
            elif persist is not _UNSET:
                await self._models_store.write(
                    provider_id,
                    cast("ModelsStoreEntry", copy.deepcopy(persist)),
                    {"signal": signal},
                )

            if (
                signal.aborted
                or self._refresh_generations.get(provider_id) != generation
            ):
                return False
            update = publication.get("update")
            if update is not None:
                update()
            return True

        task = asyncio.ensure_future(queued())

        async def tail() -> None:
            # 该链只需要完成；错误由等待点上报。
            with suppress(Exception):
                await task

        chained = asyncio.ensure_future(tail())
        self._publication_chains[provider_id] = chained

        def cleanup(_future: asyncio.Future[Any]) -> None:
            if self._publication_chains.get(provider_id) is chained:
                del self._publication_chains[provider_id]

        chained.add_done_callback(cleanup)
        return race_with_abort_signal(task, signal)

    async def _run_provider_refresh_phase(
        self,
        provider: Provider,
        credential: Credential | None,
        allow_network: bool,
        force: bool | None,
        generation: int,
        signal: AbortSignal,
    ) -> None:
        refresh_models = cast(
            "Callable[[RefreshModelsContext], Awaitable[None]]", provider.refresh_models
        )
        stored = await self._models_store.read(provider.id, {"signal": signal})
        context: RefreshModelsContext = {
            "publish": lambda publication: self._publish_provider_models(
                provider.id, generation, signal, publication
            ),
            "allowNetwork": allow_network,
            "signal": signal,
        }
        if stored is not None:
            context["stored"] = with_known_model_types(copy.deepcopy(stored))
        if credential is not None:
            context["credential"] = credential
        if allow_network and force is not None:
            context["force"] = force
        await refresh_models(context)

    async def refresh(
        self, options: ModelsRefreshOptions | None = None
    ) -> ModelsRefreshResult:
        """刷新全部或指定 provider 的模型列表，逐个发布结果."""
        options = options or {}
        allow_network = options.get("allowNetwork")
        if allow_network is None:
            allow_network = True
        caller_signal = operation_signal(options.get("signal"))
        errors: dict[str, BaseException] = {}
        if caller_signal.aborted:
            return {"aborted": True, "errors": errors}
        providers_value = options.get("providers")
        selected = set(providers_value) if providers_value else None
        refreshable = [
            provider
            for provider in self._providers.values()
            if provider.refresh_models is not None
            and (selected is None or provider.id in selected)
        ]

        async def refresh_one(provider: Provider) -> None:
            generation, controller = self._begin_provider_refresh(provider.id)
            signal = AbortSignal.any([caller_signal, controller.signal])

            async def operation() -> None:
                stored_credential: Credential | None = None
                credential_error: BaseException | None = None
                try:
                    stored_credential = await self._read_credential(provider.id, signal)
                except Exception as error:  # noqa: BLE001 - 在恢复缓存状态后报告
                    credential_error = error

                # 在鉴权解析或网络访问前恢复缓存的 provider 状态。
                await self._run_provider_refresh_phase(
                    provider,
                    stored_credential,
                    allow_network=False,
                    force=None,
                    generation=generation,
                    signal=signal,
                )
                if credential_error is not None:
                    raise credential_error
                if not allow_network or signal.aborted:
                    return

                credential = await self._resolve_refresh_credential(
                    provider, stored_credential, signal
                )
                if credential is None:
                    return
                await self._run_provider_refresh_phase(
                    provider,
                    credential,
                    allow_network=True,
                    force=options.get("force"),
                    generation=generation,
                    signal=signal,
                )

            try:
                await race_with_abort_signal(operation(), signal)
            except Exception as error:  # noqa: BLE001 - 按 provider 收集
                if not signal.aborted:
                    errors[provider.id] = (
                        error
                        if isinstance(error, BaseException)
                        else ModelsError(
                            "model_source",
                            f"Model refresh failed for {provider.id}",
                            error,
                        )
                    )
            finally:
                if self._refresh_controllers.get(provider.id) is controller:
                    del self._refresh_controllers[provider.id]

        tasks = [
            asyncio.ensure_future(refresh_one(provider)) for provider in refreshable
        ]
        try:
            await race_with_abort_signal(
                asyncio.gather(*tasks) if tasks else _resolved(), caller_signal
            )
        except Exception:
            if not caller_signal.aborted:
                raise

        return {"aborted": caller_signal.aborted, "errors": dict(errors)}

    async def _resolve_refresh_credential(
        self,
        provider: Provider,
        stored: Credential | None,
        signal: AbortSignal,
    ) -> Credential | None:
        if stored is not None and stored.get("type") == "oauth":
            oauth = provider.auth.oauth
            if oauth is None:
                return None
            oauth_credential = cast("OAuthCredential", stored)
            if time.time() * 1000 < oauth_credential["expires"]:
                return oauth_credential
            if signal.aborted:
                return None
            # 已开始的刷新在取消或被新模型刷新取代后仍会继续，
            # 因此已轮换的 refresh token 总会被持久化。
            return await refresh_stored_o_auth_credential(
                self._credentials,
                provider.id,
                oauth,
                lambda current: time.time() * 1000 >= current["expires"],
                signal,
            )

        api_key = provider.auth.api_key
        if api_key is None:
            return None
        credential: ApiKeyCredential | None = (
            cast("ApiKeyCredential", stored)
            if stored is not None and stored.get("type") == "api_key"
            else None
        )
        if api_key.resolve is None:
            return None
        resolve_input: ApiKeyAuthInput = {
            "ctx": self._auth_context,
            "signal": signal,
        }
        if credential is not None:
            resolve_input["credential"] = credential
        result = await api_key.resolve(resolve_input)
        if result is None:
            return None
        auth = result.get("auth") or {}
        resolved = ApiKeyCredential(type="api_key", key=auth.get("apiKey", ""))
        if env_value := result.get("env"):
            resolved["env"] = cast("Any", env_value)
        return resolved

    async def _read_credential(
        self, provider_id: str, signal: AbortSignal
    ) -> Credential | None:
        try:
            return await self._credentials.read(provider_id, {"signal": signal})
        except Exception as error:
            raise ModelsError(
                "auth", f"Credential store read failed for {provider_id}", error
            ) from error

    # -- 鉴权 ---------------------------------------------------------------

    async def _check_provider_auth(
        self,
        provider: Provider,
        credential: Credential | None,
        signal: AbortSignal,
    ) -> AuthCheck | None:
        if credential is not None and credential.get("type") == "oauth":
            return {"source": "OAuth", "type": "oauth"} if provider.auth.oauth else None
        api_key = provider.auth.api_key
        if api_key is None:
            return None
        stored: ApiKeyCredential | None = (
            cast("ApiKeyCredential", credential)
            if credential is not None and credential.get("type") == "api_key"
            else None
        )
        if api_key.check is not None:
            try:
                check_input: AuthCheckInput = {
                    "ctx": self._auth_context,
                    "signal": signal,
                }
                if stored is not None:
                    check_input["credential"] = stored
                return await api_key.check(check_input)
            except Exception as error:
                raise ModelsError(
                    "auth",
                    f"API key auth check failed for provider {provider.id}",
                    error,
                ) from error

        resolution = await resolve_provider_auth(
            provider, self._credentials, self._auth_context, {"signal": signal}
        )
        return (
            {"source": resolution.get("source", ""), "type": "api_key"}
            if resolution is not None
            else None
        )

    async def check_auth(
        self, provider_id: str, options: AuthOperationOptions | None = None
    ) -> AuthCheck | None:
        """检查指定 provider 的鉴权状态."""
        signal = operation_signal((options or {}).get("signal"))

        async def check() -> AuthCheck | None:
            signal.throw_if_aborted()
            provider = self._providers.get(provider_id)
            if provider is None:
                return None
            return await self._check_provider_auth(
                provider, await self._read_credential(provider_id, signal), signal
            )

        return await race_with_abort_signal(check(), signal)

    async def _get_authenticated_providers(
        self, provider_id: str | None, signal: AbortSignal
    ) -> list[tuple[Provider, Credential | None]]:
        signal.throw_if_aborted()
        if provider_id is not None:
            provider = self._providers.get(provider_id)
            providers = [provider] if provider is not None else []
        else:
            providers = self.get_providers()

        checks = await asyncio.gather(
            *[self._check_availability(provider, signal) for provider in providers]
        )
        return [entry for entry in checks if entry is not None]

    async def _check_availability(
        self, provider: Provider, signal: AbortSignal
    ) -> tuple[Provider, Credential | None] | None:
        credential = await self._read_credential(provider.id, signal)
        auth = await self._check_provider_auth(provider, credential, signal)
        return (provider, credential) if auth is not None else None

    async def get_available(
        self,
        provider_id: str | None = None,
        options: AuthOperationOptions | None = None,
    ) -> list[Model[Api]]:
        """取当前可用模型；未指定 provider 时遍历全部已鉴权的."""
        signal = operation_signal((options or {}).get("signal"))

        async def available() -> list[Model[Api]]:
            providers = await self._get_authenticated_providers(provider_id, signal)
            models: list[Model[Api]] = []
            for provider, credential in providers:
                provider_models = provider.get_models()
                models.extend(
                    provider.filter_models(provider_models, credential)
                    if provider.filter_models
                    else provider_models
                )
            return models

        return await race_with_abort_signal(available(), signal)

    async def get_available_of_type(
        self,
        type: ModelType,
        provider_id: str | None = None,
        options: AuthOperationOptions | None = None,
    ) -> list[AnyModel]:
        """按类型取可用模型."""
        return [
            model
            for model in await self.get_all_available(provider_id, options)
            if is_model_type(model, type)
        ]

    async def get_all_available(
        self,
        provider_id: str | None = None,
        options: AuthOperationOptions | None = None,
    ) -> list[AnyModel]:
        """汇总所有 provider 的可用模型."""
        signal = operation_signal((options or {}).get("signal"))

        async def available() -> list[AnyModel]:
            providers = await self._get_authenticated_providers(provider_id, signal)
            models: list[AnyModel] = []
            for provider, credential in providers:
                provider_models = (
                    provider.get_all_models()
                    if provider.get_all_models
                    else provider.get_models()
                )
                if provider.filter_all_models is not None:
                    models.extend(
                        provider.filter_all_models(provider_models, credential)
                    )
                    continue
                if provider.filter_models is None:
                    models.extend(provider_models)
                    continue
                available_chat_ids = {
                    model["id"]
                    for model in provider.filter_models(
                        provider.get_models(), credential
                    )
                }
                models.extend(
                    model
                    for model in provider_models
                    if not is_model_type(model, "chat")
                    or model["id"] in available_chat_ids
                )
            return models

        return await race_with_abort_signal(available(), signal)

    async def get_auth(
        self,
        provider_or_model: str | AnyModel,
        overrides: AuthResolutionOverrides | None = None,
    ) -> AuthResult | None:
        """解析该模型或 provider 的鉴权信息，供请求使用."""
        overrides = overrides or {}
        signal = operation_signal(overrides.get("signal"))
        provider_id = (
            provider_or_model
            if isinstance(provider_or_model, str)
            else provider_or_model["provider"]
        )
        provider = self._providers.get(provider_id)
        if provider is None:
            return None
        result = await resolve_provider_auth(
            provider,
            self._credentials,
            self._auth_context,
            {**overrides, "signal": signal},
        )
        if result is None:
            return None
        model_headers = (
            None
            if isinstance(provider_or_model, str)
            else cast("ProviderHeaders", provider_or_model.get("headers"))
        )
        if provider.headers is None and not model_headers:
            return result
        return cast(
            "AuthResult",
            {
                **result,
                "auth": {
                    **result["auth"],
                    "headers": merge_headers(
                        merge_headers(result["auth"].get("headers"), provider.headers),
                        model_headers,
                    ),
                },
            },
        )

    async def login(
        self,
        provider_id: str,
        type: AuthType,
        interaction: AuthInteraction,
        options: LoginOptions | None = None,
    ) -> Credential:
        """执行指定方式的登录."""
        signal = operation_signal(interaction.signal)
        signal.throw_if_aborted()
        provider = self._providers.get(provider_id)
        if provider is None:
            raise ModelsError("provider", f"Unknown provider: {provider_id}")
        provider_interaction = ProviderAuthInteraction(
            signal=signal, prompt=interaction.prompt, notify=interaction.notify
        )
        login_operation: Awaitable[Credential]
        if type == "oauth":
            oauth = provider.auth.oauth
            if oauth is None or oauth.login is None:
                raise ModelsError(
                    "auth", f"{provider.name} does not support oauth login"
                )
            login_operation = cast(
                "Awaitable[Credential]", oauth.login(provider_interaction, options)
            )
        else:
            api_key = provider.auth.api_key
            if api_key is None or api_key.login is None:
                raise ModelsError(
                    "auth", f"{provider.name} does not support api_key login"
                )
            login_operation = cast(
                "Awaitable[Credential]", api_key.login(provider_interaction)
            )

        credential = await race_with_abort_signal(login_operation, signal)
        mutation_started: dict[str, bool] = {"value": False}
        started = asyncio.get_running_loop().create_future()

        async def apply(_current: Credential | None) -> Credential:
            mutation_started["value"] = True
            if not started.done():
                started.set_result(None)
            return credential

        mutation = asyncio.ensure_future(
            self._credentials.modify(provider_id, apply, {"signal": signal})
        )
        mutation.add_done_callback(_consume_exception)
        try:
            await race_with_abort_signal(_first_completed(started, mutation), signal)
            await mutation
        except Exception as error:
            signal.throw_if_aborted()
            if not mutation_started["value"]:
                raise ModelsError(
                    "auth", f"Credential store modify failed for {provider_id}", error
                ) from error
            raise
        return credential

    async def logout(
        self, provider_id: str, options: AuthOperationOptions | None = None
    ) -> None:
        """退出登录并清掉该 provider 的凭据."""
        signal = operation_signal((options or {}).get("signal"))
        signal.throw_if_aborted()
        try:
            await self._credentials.delete(provider_id, {"signal": signal})
        except Exception as error:
            signal.throw_if_aborted()
            raise ModelsError(
                "auth", f"Credential store delete failed for {provider_id}", error
            ) from error

    # -- 请求分发 -----------------------------------------------------------

    def _require_provider(self, model: AnyModel) -> Provider:
        provider = self._providers.get(model["provider"])
        if provider is None:
            raise ModelsError("provider", f"Unknown provider: {model['provider']}")
        return provider

    def _require_chat_provider(self, model: Model[Api]) -> Provider:
        assert_chat_model(model)
        return self._require_provider(model)

    async def _apply_auth(
        self, model: AnyModel, options: Any
    ) -> tuple[AnyModel, dict[str, Any]]:
        self._require_provider(model)
        options = options or {}
        resolution = await self.get_auth(
            model,
            cast(
                "AuthResolutionOverrides",
                {
                    "apiKey": options.get("apiKey"),
                    "env": options.get("env"),
                    "signal": options.get("signal"),
                },
            ),
        )
        if resolution is None:
            raise ModelsError(
                "auth", f"Provider is not configured: {model['provider']}"
            )
        auth = resolution["auth"]

        # 显式请求选项按字段优先；仅 Models 的转换最后运行。
        api_key = options.get("apiKey")
        if api_key is None:
            api_key = auth.get("apiKey")
        headers = merge_headers(auth.get("headers"), options.get("headers"))
        transform_headers = options.get("transformHeaders")
        if transform_headers is not None:
            headers = await _maybe_await(transform_headers(headers or {}))
        resolution_env = resolution.get("env")
        options_env = options.get("env")
        env = (
            {**(resolution_env or {}), **(options_env or {})}
            if resolution_env or options_env
            else None
        )
        base_url_value = auth.get("baseUrl")
        request_model: AnyModel = (
            cast("AnyModel", {**model, "baseUrl": base_url_value})
            if base_url_value
            else model
        )
        request_options = {
            key: value for key, value in options.items() if key != "transformHeaders"
        }
        request_options.update({"apiKey": api_key, "headers": headers, "env": env})
        return request_model, request_options

    def stream(
        self,
        model: Model[Api],
        context: Context,
        options: ModelsApiStreamOptions | dict[str, Any] | None = None,
    ) -> AssistantMessageEventStream:
        """发起流式调用，内部先解析鉴权再交给实现模块."""
        transcript = normalize_context(context)
        stream_options = cast("dict[str, Any] | None", options)

        async def setup() -> Any:
            provider = self._require_chat_provider(model)
            request_model, request_options = await self._apply_auth(
                model, stream_options
            )
            return provider.stream(
                cast("Model[Api]", request_model),
                transcript,
                cast("StreamOptions", request_options),
            )

        return lazy_stream(model, setup)

    async def complete(
        self,
        model: Model[Api],
        context: Context,
        options: ModelsApiStreamOptions | dict[str, Any] | None = None,
    ) -> AssistantMessage:
        """发起非流式调用，拿到完整结果."""
        return await self.stream(model, context, options).result()

    def stream_simple(
        self,
        model: Model[Api],
        context: Context,
        options: ModelsSimpleStreamOptions | dict[str, Any] | None = None,
    ) -> AssistantMessageEventStream:
        """按简单选项发起流式调用."""
        transcript = normalize_context(context)
        stream_options = cast("dict[str, Any] | None", options)

        async def setup() -> Any:
            provider = self._require_chat_provider(model)
            request_model, request_options = await self._apply_auth(
                model, stream_options
            )
            return provider.stream_simple(
                cast("Model[Api]", request_model),
                transcript,
                cast("SimpleStreamOptions", request_options),
            )

        return lazy_stream(model, setup)

    async def complete_simple(
        self,
        model: Model[Api],
        context: Context,
        options: ModelsSimpleStreamOptions | dict[str, Any] | None = None,
    ) -> AssistantMessage:
        """按简单选项发起非流式调用."""
        return await self.stream_simple(model, context, options).result()

    def dispatch_stream(
        self,
        model: Model[Api],
        context: Context,
        options: ModelsApiStreamOptions | dict[str, Any] | None = None,
    ) -> AssistantMessageEventStream:
        """不做 auth 解析，直接把请求交给 provider.

        调用方已在 ``options`` 中提供 ``apiKey``/``headers``/``env``（例如
        coding_agent 自己的 ``AuthStorage``）；provider 未知时同步抛
        ``ModelsError``。
        """
        transcript = normalize_context(context)
        provider = self._require_chat_provider(model)
        return provider.stream(model, transcript, cast("StreamOptions", options))

    def dispatch_stream_simple(
        self,
        model: Model[Api],
        context: Context,
        options: ModelsSimpleStreamOptions | dict[str, Any] | None = None,
    ) -> AssistantMessageEventStream:
        """``stream_simple`` 的免 auth 版本；鉴权选项由调用方提供."""
        transcript = normalize_context(context)
        provider = self._require_chat_provider(model)
        return provider.stream_simple(
            model, transcript, cast("SimpleStreamOptions", options)
        )

    def stream_deferred(
        self,
        model: Model[Api],
        handle: DeferredHandle,
        options: ModelsDeferredFetchOptions | dict[str, Any] | None = None,
    ) -> AssistantMessageEventStream:
        """发起延迟流式调用，返回可稍后取回的句柄."""
        def_options = cast("dict[str, Any] | None", options)

        async def setup() -> Any:
            provider = self._require_chat_provider(model)
            if provider.fetch_deferred is None:
                raise ModelsError(
                    "provider",
                    f"Provider {model['provider']} does not support deferred responses",
                )
            request_model, request_options = await self._apply_auth(model, def_options)
            return provider.fetch_deferred(
                cast("Model[Api]", request_model), handle, request_options
            )

        return lazy_stream(model, setup)

    async def fetch_deferred(
        self,
        model: Model[Api],
        handle: DeferredHandle,
        options: ModelsDeferredFetchOptions | dict[str, Any] | None = None,
    ) -> AssistantMessage:
        """取回延迟调用的结果."""
        return await self.stream_deferred(model, handle, options).result()

    async def cancel_deferred(
        self,
        model: Model[Api],
        handle: DeferredHandle,
        options: ModelsDeferredCancelOptions | dict[str, Any] | None = None,
    ) -> None:
        """取消延迟调用."""
        provider = self._require_chat_provider(model)
        if provider.cancel_deferred is None:
            raise ModelsError(
                "provider",
                f"Provider {model['provider']} does not support deferred responses",
            )
        request_model, request_options = await self._apply_auth(model, options)
        await provider.cancel_deferred(
            cast("Model[Api]", request_model), handle, request_options
        )

    # -- 一次性操作 ----------------------------------------------------------

    async def generate_images(
        self,
        model: ImageModel[ImageApi],
        context: ImagesContext,
        options: ModelsImagesOptions | dict[str, Any] | None = None,
    ) -> AssistantImages:
        """调用图像生成实现."""
        try:
            assert_image_model(model)
            provider = self._require_provider(model)
            if provider.generate_images is None:
                raise ModelsError(
                    "provider",
                    f"Provider {model['provider']} does not support image generation",
                )
            request_model, request_options = await self._apply_auth(model, options)
            return await provider.generate_images(
                cast("ImageModel[ImageApi]", request_model), context, request_options
            )
        except Exception as error:  # noqa: BLE001 - 操作结果会携带失败信息
            signal = (options or {}).get("signal")
            return image_error_result(
                model, error, aborted=bool(signal is not None and signal.aborted)
            )

    async def classify(
        self,
        model: ClassifierModel[ClassifierApi],
        context: ClassifierContext,
        options: ModelsClassifierOptions | dict[str, Any] | None = None,
    ) -> ClassifierResult:
        """调用分类器实现."""
        try:
            assert_classifier_model(model)
            provider = self._require_provider(model)
            if provider.classify is None:
                raise ModelsError(
                    "provider",
                    f"Provider {model['provider']} does not support classification",
                )
            request_model, request_options = await self._apply_auth(model, options)
            return await provider.classify(
                cast("ClassifierModel[ClassifierApi]", request_model),
                context,
                request_options,
            )
        except Exception as error:  # noqa: BLE001 - 操作结果会携带失败信息
            signal = (options or {}).get("signal")
            return classifier_error_result(
                model, error, aborted=bool(signal is not None and signal.aborted)
            )


_UNSET = object()


async def _resolved() -> None:
    return None


async def _first_completed(
    started: asyncio.Future[None], mutation: asyncio.Future[Any]
) -> None:
    await asyncio.wait({started, mutation}, return_when=asyncio.FIRST_COMPLETED)


def _consume_exception(task: asyncio.Future[Any]) -> None:
    if task.cancelled():
        return
    # 错误由等待点上报。
    with suppress(Exception):
        task.exception()


def create_models(options: CreateModelsOptions | None = None) -> Models:
    return Models(options)


@dataclass
class CreateProviderOptions:
    """最近已知的 chat 模型。抛异常的 provider 返回空模型列表."""

    id: str
    auth: ProviderAuth
    models: Sequence[AnyModel]
    name: str | None = None
    base_url: str | None = None
    headers: ProviderHeaders | None = None
    fetch_models: (
        Callable[[RefreshModelsContext], Awaitable[Sequence[AnyModel]]] | None
    ) = None
    filter_models: (
        Callable[[Sequence[Model[Api]], Credential | None], Sequence[Model[Api]]] | None
    ) = None
    filter_all_models: (
        Callable[[Sequence[AnyModel], Credential | None], Sequence[AnyModel]] | None
    ) = None
    # 用于所有 chat 模型的单个 ``ProviderStreams``，或按 ``model.api`` 键控的映射。
    api: ProviderStreams | dict[str, ProviderStreams] | None = None
    images: dict[str, ProviderImages] | None = None
    classifiers: dict[str, ProviderClassifier] | None = None


def create_provider(input: CreateProviderOptions) -> Provider:
    """provider 工厂的组成部分."""
    api_module = input.api
    single: ProviderStreams | None = (
        api_module
        if api_module is not None
        and not isinstance(api_module, dict)
        and getattr(api_module, "stream", None) is not None
        else None
    )
    by_api: dict[str, ProviderStreams] | None = (
        None
        if single is not None or api_module is None
        else cast("dict[str, ProviderStreams]", api_module)
    )
    images = input.images
    classifiers = input.classifiers
    streams = (
        [single]
        if single is not None
        else [entry for entry in (by_api or {}).values() if entry is not None]
    )
    image_implementations = [
        entry for entry in (images or {}).values() if entry is not None
    ]
    classifier_implementations = [
        entry for entry in (classifiers or {}).values() if entry is not None
    ]
    if not streams and not image_implementations and not classifier_implementations:
        raise RuntimeError(
            f'Provider {input.id}: at least one of "api", "images", or "classifiers" is required.'
        )

    baseline_models = list(input.models)
    dynamic_models: list[AnyModel] = []
    fetch_models = input.fetch_models

    def current_models() -> list[AnyModel]:
        merged = list(baseline_models)
        positions = {
            (get_model_type(model), model["id"]): index
            for index, model in enumerate(merged)
        }
        for model in dynamic_models:
            key = (get_model_type(model), model["id"])
            index = positions.get(key)
            if index is None:
                positions[key] = len(merged)
                merged.append(model)
            else:
                merged[index] = model
        return merged

    def api_for(model: Model[Api]) -> ProviderStreams | None:
        if single is not None:
            return single
        return (by_api or {}).get(model["api"])

    def dispatch(
        model: Model[Api],
        run: Callable[[ProviderStreams], AssistantMessageEventStream],
    ) -> AssistantMessageEventStream:
        implementation = api_for(model)
        if implementation is None:

            async def fail() -> Any:
                raise ModelsError(
                    "stream",
                    f'Provider {input.id} has no API implementation for "{model["api"]}"',
                )

            return lazy_stream(model, fail)
        return run(implementation)

    async def refresh_models(context: RefreshModelsContext) -> None:
        if fetch_models is None:
            return
        stored = context.get("stored")
        if stored is not None:
            restored: list[AnyModel] = [
                model for model in stored["models"] if model["provider"] == input.id
            ]

            def update_restored() -> None:
                nonlocal dynamic_models
                dynamic_models = restored

            published = await context["publish"]({"update": update_restored})
            if not published:
                return
        if not context.get("allowNetwork") or context["signal"].aborted:
            return
        fetched = await fetch_models(context)
        if context["signal"].aborted:
            return
        refreshed = [model for model in fetched if has_known_model_type(model)]

        def update_fetched() -> None:
            nonlocal dynamic_models
            dynamic_models = refreshed

        await context["publish"](
            {
                "persist": {
                    "models": cast("list[Any]", refreshed),
                    "checkedAt": int(time.time() * 1000),
                },
                "update": update_fetched,
            }
        )

    provider = Provider(
        id=input.id,
        name=input.name or input.id,
        base_url=input.base_url,
        headers=input.headers,
        auth=input.auth,
        get_models=lambda: [
            cast("Model[Api]", model)
            for model in current_models()
            if is_model_type(model, "chat")
        ],
        get_all_models=current_models,
        refresh_models=refresh_models if fetch_models is not None else None,
        filter_models=input.filter_models,
        filter_all_models=input.filter_all_models,
        stream=lambda model, context, options: dispatch(
            model,
            lambda streams: streams.stream(model, context, options),
        ),
        stream_simple=lambda model, context, options: dispatch(
            model,
            lambda streams: streams.stream_simple(model, context, options),
        ),
    )

    if any(getattr(entry, "fetch_deferred", None) is not None for entry in streams):

        def fetch_deferred(
            model: Model[Api], handle: DeferredHandle, options: Any = None
        ) -> AssistantMessageEventStream:
            async def setup() -> Any:
                implementation = api_for(model)
                implementation_fetch = getattr(implementation, "fetch_deferred", None)
                if implementation_fetch is None:
                    raise ModelsError(
                        "provider",
                        f'Provider {input.id} does not support deferred responses for "{model["api"]}"',
                    )
                return implementation_fetch(model, handle, options)

            return lazy_stream(model, setup)

        provider.fetch_deferred = fetch_deferred

    if any(getattr(entry, "cancel_deferred", None) is not None for entry in streams):

        async def cancel_deferred(
            model: Model[Api], handle: DeferredHandle, options: Any = None
        ) -> None:
            implementation = api_for(model)
            implementation_cancel = getattr(implementation, "cancel_deferred", None)
            if implementation_cancel is None:
                raise ModelsError(
                    "provider",
                    f'Provider {input.id} cannot cancel deferred responses for "{model["api"]}"',
                )
            await implementation_cancel(model, handle, options)

        provider.cancel_deferred = cancel_deferred

    if images and image_implementations:

        async def generate_images(
            model: ImageModel[ImageApi],
            context: ImagesContext,
            options: ImagesOptions | None = None,
        ) -> AssistantImages:
            implementation = (images or {}).get(model["api"])
            if implementation is None:
                return image_error_result(
                    model,
                    ModelsError(
                        "provider",
                        f'Provider {input.id} has no image generation implementation for "{model["api"]}"',
                    ),
                )
            return await implementation.generate_images(model, context, options)

        provider.generate_images = generate_images

    if classifiers and classifier_implementations:

        async def classify(
            model: ClassifierModel[ClassifierApi],
            context: ClassifierContext,
            options: ClassifierOptions | None = None,
        ) -> ClassifierResult:
            implementation = (classifiers or {}).get(model["api"])
            if implementation is None:
                return classifier_error_result(
                    model,
                    ModelsError(
                        "provider",
                        f'Provider {input.id} has no classifier implementation for "{model["api"]}"',
                    ),
                )
            return await implementation.classify(model, context, options)

        provider.classify = classify

    return provider


def has_api(model: AnyModel, api: Api) -> bool:
    """从各部分构建 provider，按 ``model.api`` 分发操作."""
    return is_model_type(model, "chat") and model["api"] == api
