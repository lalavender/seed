"""扩展 OAuth 类型定义。"""

from collections.abc import Awaitable
from typing import NotRequired, Protocol, TypedDict

from ..utils.abort_signal import AbortSignal


class OAuthPrompt(TypedDict, total=False):
    """旧版扩展 OAuth 提示。"""

    message: str
    placeholder: str
    allowEmpty: bool


class OAuthAuthInfo(TypedDict, total=False):
    """旧版扩展 OAuth 授权链接。"""

    url: str
    instructions: str


class OAuthDeviceCodeInfo(TypedDict):
    """旧版扩展 OAuth 设备码通知。"""

    userCode: str
    verificationUri: str
    # 在用户确认时提供尽力而为的浏览器打开。默认 true。
    openBrowserOnConfirm: NotRequired[bool]
    # 在用户确认时提供复制 userCode。默认 true。
    copyCodeOnConfirm: NotRequired[bool]
    intervalSeconds: NotRequired[float]
    expiresInSeconds: NotRequired[float]


class OAuthSelectOption(TypedDict):
    id: str
    label: str


class OAuthSelectPrompt(TypedDict):
    message: str
    options: list[OAuthSelectOption]


class OAuthLoginCallbacks(Protocol):
    """仅为 coding-agent 扩展兼容性保留的回调接口。"""

    signal: AbortSignal | None

    def on_auth(self, info: OAuthAuthInfo) -> None: ...

    def on_device_code(self, info: OAuthDeviceCodeInfo) -> None: ...

    def on_prompt(self, prompt: OAuthPrompt) -> Awaitable[str]: ...

    def on_progress(self, message: str) -> None: ...

    def on_manual_code_input(self) -> Awaitable[str]: ...

    def on_select(self, prompt: OAuthSelectPrompt) -> Awaitable[str | None]: ...
