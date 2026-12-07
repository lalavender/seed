"""四个 InteractiveMode 文件共用的词汇，不含任何模式逻辑。"""

import os
import re
import sys
from collections.abc import Callable
from typing import (
    TYPE_CHECKING,
    Literal,
    Protocol,
    TypedDict,
    TypeGuard,
)

from agent.harness.session import (
    SessionManager,
)
from ai.providers.all import get_builtin_providers
from ai.types import ImageContent
from coding_agent.app_config import (
    APP_NAME,
)
from coding_agent.core.model_access import BUILT_IN_PROVIDER_DISPLAY_NAMES
from coding_agent.core.model_resolution import default_model_per_provider
from coding_agent.core.workspace import (
    uses_default_session_dir,
)
from ui.tui import (
    Component,
    Text,
)

if TYPE_CHECKING:
    from ai.types import Model


class Expandable(Component, Protocol):
    """可切换展开状态的 TUI 组件协议。"""

    def setExpanded(self, expanded: bool) -> None:  # noqa: N802 - TUI 组件协议方法
        """设置展开状态。"""
        ...


def is_expandable(obj: object) -> TypeGuard[Expandable]:
    """判断对象是否支持展开状态。

    扩展提供的组件在静态类型上未知，因此这里按约定检查
    ``setExpanded`` 是否存在；该检查同时收窄类型。
    """
    return callable(getattr(obj, "setExpanded", None))


class ExpandableText(Text):
    """``Text`` that swaps between collapsed and expanded content."""

    def __init__(
        self,
        get_collapsed_text: Callable[[], str],
        get_expanded_text: Callable[[], str],
        expanded: bool = False,
        padding_x: int = 0,
        padding_y: int = 0,
    ) -> None:
        super().__init__(
            get_expanded_text() if expanded else get_collapsed_text(),
            padding_x,
            padding_y,
        )
        self.get_collapsed_text = get_collapsed_text
        self.get_expanded_text = get_expanded_text
        self.expanded = expanded

    def setExpanded(self, expanded: bool) -> None:  # noqa: N802 - TUI 组件协议方法
        self.expanded = expanded
        self.set_text(
            self.get_expanded_text() if expanded else self.get_collapsed_text()
        )

    def handle_click(self, _x: int, _y: int, _width: int) -> bool:
        """Toggle the text body when the header is clicked."""
        self.setExpanded(not self.expanded)
        return True


class CompactionQueuedMessage(TypedDict):
    """等待压缩结束后再发送的队列消息。"""

    text: str
    mode: Literal["steer", "followUp"]


ANTHROPIC_SUBSCRIPTION_AUTH_WARNING = (
    "Anthropic subscription auth is active. Third-party harness usage draws from extra usage and billed per token, "
    "not your Claude plan limits. Manage extra usage at https://claude.ai/settings/usage."
)


def is_anthropic_subscription_auth_key(api_key: str | None) -> bool:
    """判断 API key 是否为 Anthropic 订阅认证 key。"""
    return api_key is not None and api_key.startswith("sk-ant-oat")


def is_unknown_model(model: Model | None) -> bool:
    """判断模型占位符是否仍处于 unknown 状态。"""
    return (
        model is not None
        and model["provider"] == "unknown"
        and model["id"] == "unknown"
        and model["api"] == "unknown"
    )


def quote_if_needed(value: str) -> str:
    """仅当 shell 参数含特殊字符时才加单引号。"""
    if value and not re.search(r"[^a-zA-Z0-9_\-./~:@]", value):
        return value
    return "'" + value.replace("'", "'\\''") + "'"


def format_resume_command(session_manager: SessionManager) -> str | None:
    """构造恢复当前持久化会话的命令；不适用时返回 None。"""
    if not sys.stdout.isatty():
        return None
    if not session_manager.is_persisted():
        return None

    session_file = session_manager.get_session_file()
    if not session_file or not os.path.exists(session_file):
        return None

    args = [APP_NAME]
    if not uses_default_session_dir(session_manager):
        args.append("--session-dir")
        args.append(quote_if_needed(session_manager.get_session_dir()))
    args.append("--session")
    args.append(session_manager.get_session_id())
    return " ".join(args)


def has_default_model_provider(provider_id: str) -> bool:
    """判断 provider 是否有默认模型。"""
    return provider_id in default_model_per_provider


BEDROCK_PROVIDER_ID = "amazon-bedrock"

BUILT_IN_MODEL_PROVIDERS = set(get_builtin_providers())


def is_api_key_login_provider(
    provider_id: str,
    oauth_provider_ids: set[str] | frozenset[str],
    built_in_provider_ids: set[str] | frozenset[str] = BUILT_IN_MODEL_PROVIDERS,
) -> bool:
    """判断 provider 是否支持 API key 登录。"""
    if BUILT_IN_PROVIDER_DISPLAY_NAMES.get(provider_id):
        return True
    if provider_id in built_in_provider_ids:
        return False
    return provider_id not in oauth_provider_ids


class InteractiveModeOptions(TypedDict, total=False):
    """Options for InteractiveMode initialization."""

    modelFallbackMessage: str | None
    """Warning message if session model couldn't be restored."""

    autoTrustOnReloadCwd: str | None
    """Cwd to trust after reload if it gained a .seed directory during this implicitly trusted session."""

    initialMessage: str | None
    """Initial message to send on startup (can include @file content)."""

    initialImages: list[ImageContent] | None
    """Images to attach to the initial message."""

    initialMessages: list[str]
    """Additional messages to send after the initial message."""

    verbose: bool | None
    """Force verbose startup (overrides quietStartup setting)."""


__all__ = [
    "ANTHROPIC_SUBSCRIPTION_AUTH_WARNING",
    "BEDROCK_PROVIDER_ID",
    "BUILT_IN_MODEL_PROVIDERS",
    "CompactionQueuedMessage",
    "Expandable",
    "ExpandableText",
    "InteractiveModeOptions",
    "format_resume_command",
    "has_default_model_provider",
    "is_anthropic_subscription_auth_key",
    "is_api_key_login_provider",
    "is_expandable",
    "is_unknown_model",
    "quote_if_needed",
]
