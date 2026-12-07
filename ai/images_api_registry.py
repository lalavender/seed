"""图像 API 注册表."""

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, cast

from .types import AssistantImages, ImageApi, ImageModel, ImagesContext, ImagesOptions

type ImagesApiFunction = Callable[
    [ImageModel[ImageApi], ImagesContext, ImagesOptions | None],
    Awaitable[AssistantImages],
]


class ImagesApiProvider[
    TProviderApi: ImageApi = ImageApi,
    TOptions: ImagesOptions = ImagesOptions,
](Protocol):
    """一个图片 API 实现，按其 ``api`` 标识注册."""

    api: TProviderApi

    def generate_images(
        self,
        model: ImageModel[ImageApi],
        context: ImagesContext,
        options: TOptions | None = None,
    ) -> Awaitable[AssistantImages]: ...


class ImagesApiProviderInternal:
    """注册表内部条目：把 api 标识与生图函数绑在一起，供 provider 转发."""

    __slots__ = ("api", "generate_images")

    def __init__(self, api: ImageApi, generate_images: ImagesApiFunction) -> None:
        self.api = api
        self.generate_images = generate_images


class _RegisteredImagesApiProvider:
    __slots__ = ("provider", "source_id")

    def __init__(
        self, provider: ImagesApiProviderInternal, source_id: str | None = None
    ) -> None:
        self.provider = provider
        self.source_id = source_id


images_api_provider_registry: dict[str, _RegisteredImagesApiProvider] = {}


def wrap_generate_images(
    api: ImageApi, generate_images: Callable[..., Any]
) -> ImagesApiFunction:
    """包装实现，使其拒绝其他 API 的模型."""

    def wrapped(
        model: ImageModel[ImageApi],
        context: ImagesContext,
        options: ImagesOptions | None = None,
    ) -> Awaitable[AssistantImages]:
        if model["api"] != api:
            raise ValueError(f"Mismatched api: {model['api']} expected {api}")
        return cast(
            "Awaitable[AssistantImages]", generate_images(model, context, options)
        )

    return wrapped


def register_images_api_provider(
    provider: ImagesApiProvider[Any, Any], source_id: str | None = None
) -> None:
    images_api_provider_registry[provider.api] = _RegisteredImagesApiProvider(
        ImagesApiProviderInternal(
            provider.api, wrap_generate_images(provider.api, provider.generate_images)
        ),
        source_id,
    )


def get_images_api_provider(api: ImageApi) -> ImagesApiProviderInternal | None:
    registered = images_api_provider_registry.get(api)
    return registered.provider if registered is not None else None
