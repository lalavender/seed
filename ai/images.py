"""图像生成公共入口。"""

from .images_api_registry import ImagesApiProviderInternal, get_images_api_provider
from .providers.images import register_builtins as _register_builtins  # noqa: F401 - registers providers
from .types import (
    AssistantImages,
    ImageApi,
    ImageModel,
    ImagesContext,
    ProviderImagesOptions,
)


def _resolve_images_api_provider(api: ImageApi) -> ImagesApiProviderInternal:
    provider = get_images_api_provider(api)
    if provider is None:
        raise RuntimeError(f"No API provider registered for api: {api}")
    return provider


async def generate_images(
    model: ImageModel[ImageApi],
    context: ImagesContext,
    options: ProviderImagesOptions | None = None,
) -> AssistantImages:
    provider = _resolve_images_api_provider(model["api"])
    return await provider.generate_images(model, context, options)
