"""供应商与协议适配器（Anthropic、OpenAI、Google、Bedrock 等）；共享协议辅助见 :mod:`ai.api` 根模块."""

from types import ModuleType
from typing import cast

from ..types import ProviderStreams


def as_streams(module: ModuleType) -> ProviderStreams:
    """把实现模块按约定视为 ``ProviderStreams``.

    实现模块的 ``stream``/``stream_simple`` 按各自 api 收窄 model 与 options，
    Protocol 无法表达这种参数窄化，因此在此集中转换。
    """
    return cast("ProviderStreams", module)
