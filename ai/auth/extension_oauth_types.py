"""扩展 OAuth 类型定义。"""

from collections.abc import Awaitable
from typing import NotRequired, Protocol, TypedDict

from ..utils.abort_signal import AbortSignal


class OAuthPrompt(TypedDict, total=False):
    """Legacy extension OAuth prompt."""

    message: str
    placeholder: str
    allowEmpty: bool


class OAuthAuthInfo(TypedDict, total=False):
    """Legacy extension OAuth authorization link."""

    url: str
    instructions: str


class OAuthDeviceCodeInfo(TypedDict):
    """Legacy extension OAuth device-code notification."""

    userCode: str
    verificationUri: str
    # Offer best-effort browser opening on user confirmation. Defaults to true.
    openBrowserOnConfirm: NotRequired[bool]
    # Offer copying of userCode on user confirmation. Defaults to true.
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
    """Callback surface retained only for coding-agent extension compatibility."""

    signal: AbortSignal | None

    def on_auth(self, info: OAuthAuthInfo) -> None: ...

    def on_device_code(self, info: OAuthDeviceCodeInfo) -> None: ...

    def on_prompt(self, prompt: OAuthPrompt) -> Awaitable[str]: ...

    def on_progress(self, message: str) -> None: ...

    def on_manual_code_input(self) -> Awaitable[str]: ...

    def on_select(self, prompt: OAuthSelectPrompt) -> Awaitable[str | None]: ...
