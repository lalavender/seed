"""扩展 OAuth 类型定义."""

from collections.abc import Awaitable
from typing import NotRequired, Protocol, TypedDict

from ..utils.abort import AbortSignal


class OAuthPrompt(TypedDict, total=False):
    """旧版扩展 OAuth 提示."""

    message: str
    placeholder: str
    allowEmpty: bool


class OAuthAuthInfo(TypedDict, total=False):
    """旧版扩展 OAuth 授权链接."""

    url: str
    instructions: str


class OAuthDeviceCodeInfo(TypedDict):
    """旧版扩展 OAuth 设备码通知."""

    userCode: str
    verificationUri: str
    # 在用户确认时提供尽力而为的浏览器打开。默认 true。
    openBrowserOnConfirm: NotRequired[bool]
    # 在用户确认时提供复制 userCode。默认 true。
    copyCodeOnConfirm: NotRequired[bool]
    intervalSeconds: NotRequired[float]
    expiresInSeconds: NotRequired[float]


class OAuthSelectOption(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    id: str
    label: str


class OAuthSelectPrompt(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    message: str
    options: list[OAuthSelectOption]


class OAuthLoginCallbacks(Protocol):
    """仅为 coding-agent 扩展兼容性保留的回调接口."""

    signal: AbortSignal | None

    def on_auth(self, info: OAuthAuthInfo) -> None:
        """告知调用方已拿到鉴权信息."""

    def on_device_code(self, info: OAuthDeviceCodeInfo) -> None:
        """告知调用方展示设备码与验证地址."""

    def on_prompt(self, prompt: OAuthPrompt) -> Awaitable[str]:
        """请求调用方输入一段文本."""

    def on_progress(self, message: str) -> None:
        """告知调用方当前进度."""

    def on_manual_code_input(self) -> Awaitable[str]:
        """请求调用方手工粘贴授权码，用于无法起回调服务器的场景."""

    def on_select(self, prompt: OAuthSelectPrompt) -> Awaitable[str | None]:
        """请求调用方从候选中选一项；返回 None 表示放弃."""
