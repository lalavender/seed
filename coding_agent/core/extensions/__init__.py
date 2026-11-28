"""Extension system for lifecycle events and custom tools."""

# 故意先导入：utils 包会急切地重新导出 ``changelog``，
# 而 changelog 又会导入 ``coding_agent.config``，因此在 utils 包之前导入 config 模块
# （或任何会触及它的模块，如 ``slash_commands``/``keybindings``）会触发这个既有的导入循环。
from ...utils import paths as _utils_paths  # noqa: F401
from ..slash_commands import SlashCommandInfo, SlashCommandSource
from ..source_info import SourceInfo
from .loader import (
    create_extension_runtime,
    discover_and_load_extensions,
    load_extension_from_factory,
    load_extensions,
)
from .runner import (
    ExtensionErrorListener,
    ExtensionRunner,
    ForkHandler,
    NavigateTreeHandler,
    NewSessionHandler,
    ShutdownHandler,
    SwitchSessionHandler,
)
from .types import *  # noqa: F403 - 重新导出扩展类型
from .types import (
    __all__ as _types_all,
)
from .wrapper import wrap_registered_tool, wrap_registered_tools

__all__ = [  # noqa: PLE0604 - star-unpacked string list; ruff cannot verify members
    # slash-commands / source-info 重新导出
    "SlashCommandInfo",
    "SlashCommandSource",
    "SourceInfo",
    # loader
    "create_extension_runtime",
    "discover_and_load_extensions",
    "load_extension_from_factory",
    "load_extensions",
    # runner
    "ExtensionErrorListener",
    "ExtensionRunner",
    "ForkHandler",
    "NavigateTreeHandler",
    "NewSessionHandler",
    "ShutdownHandler",
    "SwitchSessionHandler",
    # wrapper
    "wrap_registered_tool",
    "wrap_registered_tools",
    # types（含类型守卫与 ``defineTool``）
    *_types_all,
]
