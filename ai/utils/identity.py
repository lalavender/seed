"""客户端身份信息。"""

import platform
import sys
from typing import Any, Literal, NotRequired, TypedDict
from urllib.parse import urlsplit

from .version import SEED_AI_VERSION


class CustomUserAgent(TypedDict):
    custom: str


# "detailed" 模式：`seed/<version> (<platform>; <runtime>/<runtime version>; <arch>)`；
# "short"：`seed`；`{custom}`：给定值。
type UserAgentMode = Literal["short", "detailed"] | CustomUserAgent


class ClientAttribution(TypedDict):
    """请求署名给谁。``getAttributionHeaders()`` 把字段映射到各 provider 的请求头。"""

    # 应用名：OpenRouter 应用标题、NVIDIA invoke origin（首字母大写）、OpenCode 客户端。
    name: str
    # 应用 URL：OpenRouter `HTTP-Referer`，应用在 OpenRouter 排名中的身份，按 origin 分组。
    url: str
    # 应用类别，例如 ``["cli-agent"]``：OpenRouter `X-OpenRouter-Categories`，逗号分隔。
    categories: NotRequired[list[str]]


class ClientIdentity(TypedDict, total=False):
    """pi-ai 如何向 provider 标识调用方应用。

    每个字段都是可选的；缺失字段使用 pi-ai 默认值：带 pi-ai 版本的详细 ``User-Agent``，且不带署名请求头。纯 JSON，因此可以持久化。
    """

    # 默认值："detailed"。
    userAgent: UserAgentMode
    # Provider 署名请求头。缺失或 None：不添加；None 也会关闭
    # 合并身份设置的署名。
    attribution: ClientAttribution | None
    # detailed `User-Agent` 中的版本。默认：pi-ai 版本。
    version: str


class ClientIdentityTarget(TypedDict):
    """请求发往的 provider 和端点。"""

    provider: str
    baseUrl: str


NVIDIA_NIM_HOST = "integrate.api.nvidia.com"
OPENCODE_HOST = "opencode.ai"


def get_client_version(identity: ClientIdentity | None = None) -> str:
    """detailed ``User-Agent`` 中的版本。"""
    return (identity or {}).get("version") or SEED_AI_VERSION


def _runtime_description() -> str | None:
    """detailed ``User-Agent`` 的 runtime 部分。

    上游报告 ``node/<version>`` 或 ``bun/<version>``；此移植运行在 Python runtime 上，因此改为报告它。
    """
    return f"cpython/{platform.python_version()}"


def format_user_agent(identity: ClientIdentity | None = None) -> str:
    """身份的 ``User-Agent`` 值。"""
    mode: Any = (identity or {}).get("userAgent") or "detailed"
    if isinstance(mode, dict):
        return str(mode["custom"])
    if mode == "short":
        return "seed"
    product = f"seed/{get_client_version(identity)}"
    runtime = _runtime_description()
    if not runtime:
        return f"{product} (browser)"
    return f"{product} ({_platform()}; {runtime}; {_machine()})"


def _matches_host(base_url: str, expected_host: str) -> bool:
    try:
        return urlsplit(base_url).hostname == expected_host
    except ValueError:
        return False


def _is_open_router(target: ClientIdentityTarget) -> bool:
    return target["provider"] == "openrouter" or "openrouter.ai" in target["baseUrl"]


def _is_nvidia_nim(target: ClientIdentityTarget) -> bool:
    return target["provider"] == "nvidia" or _matches_host(
        target["baseUrl"], NVIDIA_NIM_HOST
    )


def _is_open_code(target: ClientIdentityTarget) -> bool:
    return target["provider"] in ("opencode", "opencode-go") or _matches_host(
        target["baseUrl"], OPENCODE_HOST
    )


def get_attribution_headers(
    target: ClientIdentityTarget, identity: ClientIdentity | None = None
) -> dict[str, str]:
    """身份对请求目标的 provider 署名请求头；署名为关闭时为空。"""
    attribution = (identity or {}).get("attribution")
    if not attribution:
        return {}
    name = attribution["name"]
    url = attribution["url"]
    categories = attribution.get("categories")
    if _is_open_router(target):
        headers = {"HTTP-Referer": url, "X-OpenRouter-Title": name}
        if categories:
            headers["X-OpenRouter-Categories"] = ",".join(categories)
        return headers
    # NVIDIA 期望首字母大写的 origin，例如 `Seed`。
    if _is_nvidia_nim(target):
        return {"X-BILLING-INVOKE-ORIGIN": name[:1].upper() + name[1:]}
    if _is_open_code(target):
        return {"x-opencode-client": name}
    return {}


def get_identity_headers(
    target: ClientIdentityTarget, identity: ClientIdentity | None = None
) -> dict[str, str]:
    """身份为请求添加的默认请求头：``User-Agent`` 和 provider 署名。

    API 会把它们应用在模型、provider 和请求头之下，因此配置的请求头会覆盖它们，``None`` 请求头会移除它们。
    """
    return {
        "User-Agent": format_user_agent(identity),
        **get_attribution_headers(target, identity),
    }


# ``withClientIdentity()`` 包装 ``Models`` 实例，随
# ``ai/model/models.py`` 一起移植，但该文件尚不存在。它只在
# 每个 options 对象中重新赋值 ``identity``，因此模块中其他代码不依赖它。


def _platform() -> str:
    return sys.platform


def _machine() -> str:
    return platform.machine() or "unknown"
