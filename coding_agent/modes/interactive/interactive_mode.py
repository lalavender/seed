"""交互式 TUI 模式：输入、渲染、快捷键与扩展 UI。"""

import asyncio
import json
import math
import os
import posixpath
import re
import signal as signal_module
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from types import TracebackType
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    Never,
    NoReturn,
    Protocol,
    TypedDict,
    TypeGuard,
    cast,
)

import httpx

from agent.agent import Agent
from agent.harness.session import (
    SessionManager,
    list_sessions_for_cwd,
    list_sessions_from_dir,
)
from ai.providers.all import get_builtin_providers
from ai.types import AssistantMessage, ImageContent, Message
from ai.utils.clock import iso_now
from coding_agent.config import (
    APP_NAME,
    APP_TITLE,
    CONFIG_DIR_NAME,
    VERSION,
    get_agent_dir,
    get_auth_path,
    get_debug_log_path,
    get_docs_path,
    get_share_viewer_url,
)
from coding_agent.core.agent_session import AgentSession, parse_skill_block
from coding_agent.core.agent_session_runtime import (
    AgentSessionRuntime,
    SessionImportFileNotFoundError,
)
from coding_agent.core.extensions import (
    AutocompleteProviderFactory,
    EditorFactory,
    ExtensionContext,
    ExtensionRunner,
    ExtensionShortcut,
    ExtensionUIContext,
    ExtensionUIDialogOptions,
    ExtensionWidgetOptions,
    ProjectTrustContext,
)
from coding_agent.core.footer_data_provider import FooterDataProvider
from coding_agent.core.http_dispatcher import format_http_idle_timeout_ms
from coding_agent.core.keybindings import AppKeybinding, KeybindingsManager
from coding_agent.core.messages import create_compaction_summary_message
from coding_agent.core.model_resolver import (
    default_model_per_provider,
    find_exact_model_reference_match,
    resolve_model_scope,
)
from coding_agent.core.package_manager import DefaultPackageManager
from coding_agent.core.provider_display_names import BUILT_IN_PROVIDER_DISPLAY_NAMES
from coding_agent.core.resource_loader import ResourceDiagnostic
from coding_agent.core.session_cwd import (
    MissingSessionCwdError,
    format_missing_session_cwd_prompt,
)
from coding_agent.core.session_paths import get_sessions_dir, uses_default_session_dir
from coding_agent.core.settings_manager import SettingsManager
from coding_agent.core.slash_commands import BUILTIN_SLASH_COMMANDS
from coding_agent.core.source_info import SourceInfo
from coding_agent.core.telemetry import is_install_telemetry_enabled
from coding_agent.core.trust_manager import (
    ProjectTrustStore,
    has_trust_requiring_project_resources,
)
from coding_agent.env import offline_mode_enabled
from coding_agent.utils.ansi import BRACKETED_PASTE_END, BRACKETED_PASTE_START, chalk
from coding_agent.utils.changelog import (
    get_changelog_path,
    get_new_entries,
    normalize_changelog_links,
    parse_changelog,
)
from coding_agent.utils.clipboard import copy_to_clipboard
from coding_agent.utils.clipboard_image import (
    extension_for_image_mime_type,
    read_clipboard_image,
)
from coding_agent.utils.git import parse_git_url
from coding_agent.utils.paths import get_cwd_relative_path
from coding_agent.utils.seed_user_agent import get_seed_user_agent
from coding_agent.utils.shell import kill_tracked_detached_children
from coding_agent.utils.tools_manager import ensure_tool
from coding_agent.utils.version_check import LatestRelease, check_for_new_release
from ui.tui import (
    TUI,
    AutocompleteItem,
    AutocompleteProvider,
    CombinedAutocompleteProvider,
    Component,
    Container,
    DefaultTextStyle,
    EditorOptions,
    Loader,
    LoaderIndicatorOptions,
    Markdown,
    MarkdownTheme,
    OverlayOptions,
    ProcessTerminal,
    SlashCommand,
    Spacer,
    Text,
    TruncatedText,
    fuzzy_filter,
    get_capabilities,
    hyperlink,
    matches_key,
    set_keybindings,
    visible_width,
)

from .components.armin import ArminComponent
from .components.assistant_message import AssistantMessageComponent
from .components.bash_execution import BashExecutionComponent
from .components.bordered_loader import BorderedLoader
from .components.branch_summary_message import BranchSummaryMessageComponent
from .components.compaction_summary_message import CompactionSummaryMessageComponent
from .components.countdown_timer import CountdownTimer
from .components.custom_editor import CustomEditor
from .components.custom_message import CustomMessageComponent
from .components.daxnuts import DaxnutsComponent
from .components.dynamic_border import DynamicBorder
from .components.earendil_announcement import EarendilAnnouncementComponent
from .components.extension_editor import ExtensionEditorComponent
from .components.extension_input import ExtensionInputComponent
from .components.extension_selector import ExtensionSelectorComponent
from .components.footer import FooterComponent
from .components.keybinding_hints import (
    format_key_text,
    key_display_text,
    key_hint,
    key_text,
    raw_key_hint,
)
from .components.login_dialog import LoginDialogComponent
from .components.model_selector import ModelSelectorComponent
from .components.oauth_selector import AuthSelectorProvider, OAuthSelectorComponent
from .components.scoped_models_selector import ScopedModelsSelectorComponent
from .components.session_selector import SessionSelectorComponent
from .components.settings_selector import SettingsSelectorComponent
from .components.skill_invocation_message import SkillInvocationMessageComponent
from .components.tool_execution import (
    ToolExecutionComponent,
    ToolExecutionOptions,
    get_tool_call_display_args,
)
from .components.tree_selector import FilterMode, TreeSelectorComponent
from .components.trust_selector import TrustSelectorComponent
from .components.user_message import UserMessageComponent
from .components.user_message_selector import UserMessageSelectorComponent
from .model_search import ModelSearchItem, get_model_search_text
from .theme.theme import (
    Theme,
    ThemeColor,
    get_available_themes,
    get_available_themes_with_paths,
    get_editor_theme,
    get_markdown_theme,
    get_theme_by_name,
    on_theme_change,
    set_registered_themes,
    stop_theme_watcher,
    theme,
)
from .theme.theme_controller import InteractiveThemeController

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


class InteractiveMode:
    """Interactive TUI mode: renders chat, editor, footer, and overlays."""

    def __init__(
        self,
        runtime_host: AgentSessionRuntime,
        options: InteractiveModeOptions | None = None,
    ) -> None:
        """初始化交互模式并挂接运行时回调。"""
        self.runtime_host = runtime_host
        self.options: InteractiveModeOptions = options or {}
        self.auto_trust_on_reload_cwd = self.options.get("autoTrustOnReloadCwd")
        self.runtime_host.set_before_session_invalidate(
            lambda: self.reset_extension_ui()
        )
        self.runtime_host.set_rebind_session(self._on_runtime_rebind)
        self.version = VERSION
        self.ui = TUI(
            ProcessTerminal(), self.settings_manager.get_show_hardware_cursor()
        )
        self.ui.set_clear_on_shrink(self.settings_manager.get_clear_on_shrink())
        self.header_container = Container()
        self.chat_container = Container()
        self.pending_messages_container = Container()
        self.status_container = Container()
        self.widget_container_above = Container()
        self.widget_container_below = Container()
        self.keybindings = KeybindingsManager.create()
        set_keybindings(self.keybindings)
        editor_padding_x = self.settings_manager.get_editor_padding_x()
        autocomplete_max_visible = self.settings_manager.get_autocomplete_max_visible()
        self.default_editor = CustomEditor(
            self.ui,
            get_editor_theme(),
            self.keybindings,
            EditorOptions(
                padding_x=editor_padding_x,
                autocomplete_max_visible=autocomplete_max_visible,
            ),
        )
        self.editor: Any = self.default_editor
        self.editor_component_factory: EditorFactory | None = None
        self.autocomplete_provider: AutocompleteProvider | None = None
        self.autocomplete_provider_wrappers: list[AutocompleteProviderFactory] = []
        self.fd_path: str | None = None
        self.editor_container = Container()
        self.editor_container.add_child(self.editor)
        self.footer_data_provider = FooterDataProvider(self.session_manager.get_cwd())
        self.footer = FooterComponent(self.session, self.footer_data_provider)
        self.footer.set_auto_compact_enabled(self.session.autoCompactionEnabled)

        # Load hide thinking block setting
        self.hide_thinking_block = self.settings_manager.get_hide_thinking_block()

        # Register themes from resource loader and initialize
        set_registered_themes(self.session.resourceLoader.get_themes()["themes"])
        self.theme_controller = InteractiveThemeController(
            self.ui,
            self.settings_manager,
            lambda message: self.show_error(message),
            lambda: self.update_editor_border_color(),
        )

        self.is_initialized = False
        self.on_input_callback: Callable[[str | None], None] | None = None
        self.pending_user_inputs: list[str] = []
        self.loading_animation: Loader | None = None
        self.working_message: str | None = None
        self.working_visible = True
        self.working_indicator_options: LoaderIndicatorOptions | None = None
        self.default_working_message = "Working..."
        self.default_hidden_thinking_label = "Thinking..."
        self.hidden_thinking_label = self.default_hidden_thinking_label

        self.last_sigint_time = 0.0
        self.last_escape_time = 0.0
        self.changelog_markdown: str | None = None
        self.startup_notices_shown = False
        self.anthropic_subscription_warning_shown = False

        # Status line tracking (for mutating immediately-sequential status updates)
        self.last_status_spacer: Spacer | None = None
        self.last_status_text: Text | None = None

        # Streaming message tracking
        self.streaming_component: AssistantMessageComponent | None = None
        self.streaming_message: Any = None

        # Per-message thinking fold state, keyed by object identity + timestamp.
        self.thinking_fold_state: dict[tuple[int, int], dict[int, bool]] = {}

        # Tool execution tracking: toolCallId -> component
        self.pending_tools: dict[str, ToolExecutionComponent] = {}

        # Tool output expansion state
        self.tool_output_expanded = False

        # Thinking block visibility state (assigned above)

        # Skill commands: command name -> skill file path
        self.skill_commands: dict[str, str] = {}

        # Agent subscription unsubscribe function
        self.unsubscribe: Callable[[], None] | None = None
        self.signal_cleanup_handlers: list[Callable[[], None]] = []

        # Track if editor is in bash mode (text starts with !)
        self.is_bash_mode = False

        # Track current bash execution component
        self.bash_component: BashExecutionComponent | None = None

        # Track pending bash components (shown in pending area, moved to chat on submit)
        self.pending_bash_components: list[BashExecutionComponent] = []

        # Auto-compaction state
        self.auto_compaction_loader: Loader | None = None
        self.auto_compaction_escape_handler: Callable[[], None] | None = None

        # Auto-retry state
        self.retry_loader: Loader | None = None
        self.retry_countdown: CountdownTimer | None = None
        self.retry_escape_handler: Callable[[], None] | None = None

        # Messages queued while compaction is running
        self.compaction_queued_messages: list[CompactionQueuedMessage] = []

        # Shutdown state
        self.shutdown_requested = False

        # Extension UI state
        self.extension_selector: ExtensionSelectorComponent | None = None
        self.extension_input: ExtensionInputComponent | None = None
        self.extension_editor: ExtensionEditorComponent | None = None
        self.extension_terminal_input_unsubscribers: set[Callable[[], None]] = set()

        # Extension widgets (components rendered above/below the editor)
        self.extension_widgets_above: dict[str, Component] = {}
        self.extension_widgets_below: dict[str, Component] = {}

        # Custom footer from extension (None = use built-in footer)
        self.custom_footer: Component | None = None

        # Built-in header (logo + keybinding hints + changelog)
        self.built_in_header: Component | None = None

        # Custom header from extension (None = use built-in header)
        self.custom_header: Component | None = None

        self.is_shutting_down = False

    async def _on_runtime_rebind(self, session: AgentSession | None = None) -> None:
        await self.rebind_current_session({"renderBeforeBind": True})

    # Convenience accessors
    @property
    def session(self) -> AgentSession:
        return self.runtime_host.session

    @property
    def agent(self) -> Agent:
        """当前会话持有的 agent。"""
        return self.session.agent

    @property
    def session_manager(self) -> SessionManager:
        return self.session.sessionManager

    @property
    def settings_manager(self) -> SettingsManager:
        return self.session.settingsManager

    def get_autocomplete_source_tag(
        self,
        source_info: SourceInfo | None = None,
    ) -> str | None:
        if not source_info:
            return None

        scope = source_info.get("scope")
        scope_prefix = "u" if scope == "user" else "p" if scope == "project" else "t"
        source = (source_info.get("source") or "").strip()

        if source in ("auto", "local", "cli"):
            return scope_prefix

        if source.startswith("npm:"):
            return f"{scope_prefix}:{source}"

        git_source = parse_git_url(source)
        if git_source:
            ref = f"@{git_source.get('ref')}" if git_source.get("ref") else ""
            return f"{scope_prefix}:git:{git_source['host']}/{git_source['path']}{ref}"

        return scope_prefix

    def prefix_autocomplete_description(
        self,
        description: str | None,
        source_info: SourceInfo | None = None,
    ) -> str | None:
        source_tag = self.get_autocomplete_source_tag(source_info)
        if not source_tag:
            return description
        return f"[{source_tag}] {description}" if description else f"[{source_tag}]"

    def get_built_in_command_conflict_diagnostics(
        self, extension_runner: ExtensionRunner
    ) -> list[ResourceDiagnostic]:
        builtin_names = {command["name"] for command in BUILTIN_SLASH_COMMANDS}
        diagnostics: list[ResourceDiagnostic] = []
        for command in extension_runner.get_registered_commands():
            if command["name"] not in builtin_names:
                continue
            invocation_name = command.get("invocationName") or ""
            if invocation_name == command["name"]:
                message = (
                    f"Extension command '/{command['name']}' conflicts with built-in interactive command. "
                    "Skipping in autocomplete."
                )
            else:
                message = (
                    f"Extension command '/{command['name']}' conflicts with built-in interactive command. "
                    f"Available as '/{invocation_name}'."
                )
            diagnostics.append(
                {
                    "type": "warning",
                    "message": message,
                    "path": (command.get("sourceInfo") or {}).get("path"),
                }
            )
        return diagnostics

    def create_base_autocomplete_provider(self) -> AutocompleteProvider:
        # Define commands for autocomplete
        slash_commands: list[SlashCommand] = [
            SlashCommand(name=command["name"], description=command["description"])
            for command in BUILTIN_SLASH_COMMANDS
        ]

        model_command = next(
            (command for command in slash_commands if command.name == "model"), None
        )
        if model_command is not None:

            def get_argument_completions(prefix: str) -> list[AutocompleteItem] | None:
                # Get available models (scoped or from registry)
                models = (
                    [scoped["model"] for scoped in self.session.scopedModels]
                    if self.session.scopedModels
                    else [
                        model
                        for model in self.session.modelRegistry.models
                        if self.session.modelRegistry.has_configured_auth(model)
                    ]
                )

                if not models:
                    return None

                # Create items with provider/id format
                items: list[ModelSearchItem] = [
                    {
                        "id": m["id"],
                        "provider": m["provider"],
                        "name": m.get("name") or "",
                        "label": f"{m['provider']}/{m['id']}",
                    }
                    for m in models
                ]

                # Fuzzy filter by model ID + provider in either order.
                filtered = fuzzy_filter(items, prefix, get_model_search_text)

                if not filtered:
                    return None

                return [
                    AutocompleteItem(
                        value=item["label"],
                        label=item["id"],
                        description=item["provider"],
                    )
                    for item in filtered
                ]

            model_command.get_argument_completions = get_argument_completions

        # Convert prompt templates to SlashCommand format for autocomplete
        template_commands: list[SlashCommand] = [
            SlashCommand(
                name=cmd["name"],
                description=self.prefix_autocomplete_description(
                    cmd.get("description"), cmd.get("sourceInfo")
                ),
                argument_hint=cmd.get("argumentHint"),
            )
            for cmd in self.session.promptTemplates
        ]

        # Convert extension commands to SlashCommand format
        builtin_command_names = {c.name for c in slash_commands}
        extension_commands: list[SlashCommand] = [
            SlashCommand(
                name=cmd.get("invocationName") or cmd["name"],
                description=self.prefix_autocomplete_description(
                    cmd.get("description"), cmd.get("sourceInfo")
                ),
                get_argument_completions=cmd.get("getArgumentCompletions"),
            )
            for cmd in self.session.extensionRunner.get_registered_commands()
            if cmd["name"] not in builtin_command_names
        ]

        # Build skill commands from session.skills (if enabled)
        self.skill_commands.clear()
        skill_command_list: list[SlashCommand] = []
        if self.settings_manager.get_enable_skill_commands():
            for skill in self.session.resourceLoader.get_skills()["skills"]:
                command_name = f"skill:{skill['name']}"
                self.skill_commands[command_name] = skill["filePath"]
                skill_command_list.append(
                    SlashCommand(
                        name=command_name,
                        description=self.prefix_autocomplete_description(
                            skill.get("description"), skill.get("sourceInfo")
                        ),
                    )
                )

        return CombinedAutocompleteProvider(
            [
                *slash_commands,
                *template_commands,
                *extension_commands,
                *skill_command_list,
            ],
            self.session_manager.get_cwd(),
            self.fd_path,
        )

    def setup_autocomplete_provider(self) -> None:
        provider = self.create_base_autocomplete_provider()
        trigger_characters: list[str] = []
        for wrap_provider in self.autocomplete_provider_wrappers:
            provider = wrap_provider(provider)
            trigger_characters.extend(
                getattr(provider, "trigger_characters", None) or []
            )
        if trigger_characters:
            cast("Any", provider).trigger_characters = list(
                dict.fromkeys(trigger_characters)
            )

        self.autocomplete_provider = provider
        self.default_editor.set_autocomplete_provider(provider)
        if self.editor is not self.default_editor:
            set_autocomplete_provider = getattr(
                self.editor, "set_autocomplete_provider", None
            )
            if set_autocomplete_provider is not None:
                set_autocomplete_provider(provider)

    def show_startup_notices_if_needed(self) -> None:
        if self.startup_notices_shown:
            return
        self.startup_notices_shown = True

        if not self.changelog_markdown:
            return

        if self.chat_container.children:
            self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(DynamicBorder())
        if self.settings_manager.get_collapse_changelog():
            version_match = re.search(
                r"##\s+\[?(\d+\.\d+\.\d+)\]?", self.changelog_markdown
            )
            latest_version = version_match.group(1) if version_match else self.version
            condensed_text = f"Updated to v{latest_version}. Use {theme.bold('/changelog')} to view full changelog."
            self.chat_container.add_child(Text(condensed_text, 1, 0))
        else:
            self.chat_container.add_child(
                Text(theme.bold(theme.fg("accent", "What's New")), 1, 0)
            )
            self.chat_container.add_child(Spacer(1))
            self.chat_container.add_child(
                Markdown(
                    self.changelog_markdown.strip(),
                    1,
                    0,
                    self.get_markdown_theme_with_settings(),
                )
            )
            self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(DynamicBorder())

    async def init(self) -> None:
        """初始化终端、工具与启动通知。"""
        if self.is_initialized:
            return

        self.register_signal_handlers()

        # Load changelog (only show new entries, skip for resumed sessions)
        self.changelog_markdown = self.get_changelog_for_display()

        # Ensure fd and rg are available (downloads if missing, adds to PATH via get_bin_dir)
        # Both are needed: fd for autocomplete, rg for grep tool and bash commands
        fd_path, _rg_path = await asyncio.gather(ensure_tool("fd"), ensure_tool("rg"))
        self.fd_path = fd_path

        if self.session.scopedModels and (
            self.options.get("verbose") or not self.settings_manager.get_quiet_startup()
        ):
            model_list = ", ".join(
                f"{sm['model']['id']}{':' + str(sm['thinkingLevel']) if sm.get('thinkingLevel') else ''}"
                for sm in self.session.scopedModels
            )
            cycle_keys = self.keybindings.get_keys("app.model.cycleForward")
            cycle_hint = (
                theme.fg(
                    "muted",
                    f" ({format_key_text('/'.join(cycle_keys), {'capitalize': True})} to cycle)",
                )
                if cycle_keys
                else ""
            )
            print(theme.fg("dim", f"Model scope: {model_list}{cycle_hint}"))

        # Add header container as first child. Populate it after detectThemeIfUnset.
        self.ui.add_child(self.header_container)

        self.ui.add_child(self.chat_container)
        self.ui.add_child(self.pending_messages_container)
        self.ui.add_child(self.status_container)
        self.render_widgets()  # Initialize with default spacer
        self.ui.add_child(self.widget_container_above)
        self.ui.add_child(self.editor_container)
        self.ui.add_child(self.widget_container_below)
        self.ui.add_child(self.footer)
        self.ui.set_focus(self.editor)

        self.setup_key_handlers()
        self.setup_editor_submit_handler()

        # 在初始化扩展程序之前启动用户界面，以便 session_start 处理程序可以使用交互式对话框。
        self.ui.start()
        self.is_initialized = True

        await self.theme_controller.apply_from_settings()

        # 添加包含配置中按键绑定的标头（除非设置quiet）
        if self.options.get("verbose") or not self.settings_manager.get_quiet_startup():
            logo = theme.bold(theme.fg("accent", APP_NAME)) + theme.fg(
                "dim", f" v{self.version}"
            )

            # 启动按键说明
            def hint(keybinding: AppKeybinding, description: str) -> str:
                return key_hint(keybinding, description)

            expanded_instructions = "\n".join(
                [
                    hint("app.interrupt", "to interrupt"),
                    hint("app.clear", "to clear"),
                    raw_key_hint(f"{key_text('app.clear')} twice", "to exit"),
                    hint("app.exit", "to exit (empty)"),
                    hint("app.suspend", "to suspend"),
                    key_hint("tui.editor.deleteToLineEnd", "to delete to end"),
                    hint("app.thinking.cycle", "to cycle thinking level"),
                    raw_key_hint(
                        f"{key_text('app.model.cycleForward')}/{key_text('app.model.cycleBackward')}",
                        "to cycle models",
                    ),
                    hint("app.model.select", "to select model"),
                    hint("app.tools.expand", "to expand tools"),
                    hint("app.thinking.toggle", "to expand thinking"),
                    hint("app.editor.external", "for external editor"),
                    raw_key_hint("/", "for commands"),
                    raw_key_hint("!", "to run bash"),
                    raw_key_hint("!!", "to run bash (no context)"),
                    hint("app.message.followUp", "to queue follow-up"),
                    hint("app.message.dequeue", "to edit all queued messages"),
                    hint("app.clipboard.pasteImage", "to paste image"),
                    raw_key_hint("drop files", "to attach"),
                ]
            )
            compact_instructions = theme.fg(
                "muted",
                " · ".join(
                    [
                        hint("app.interrupt", "interrupt"),
                        raw_key_hint(
                            f"{key_text('app.clear')}/{key_text('app.exit')}",
                            "clear/exit",
                        ),
                        raw_key_hint("/", "commands"),
                        raw_key_hint("!", "bash"),
                        hint("app.tools.expand", "more"),
                    ]
                ),
            )
            compact_onboarding = theme.fg(
                "dim",
                f"Press {key_text('app.tools.expand')} or click to show full startup help and loaded resources.",
            )
            onboarding = theme.fg(
                "dim",
                "Seed can explain its own features and look up its docs. Ask it how to use or extend Seed.",
            )
            self.built_in_header = ExpandableText(
                lambda: (
                    f"{logo}\n{compact_instructions}\n{compact_onboarding}\n\n{onboarding}"
                ),
                lambda: f"{logo}\n{expanded_instructions}\n\n{onboarding}",
                self.get_startup_expansion_state(),
                1,
                0,
            )

            # 启动页面布局
            self.header_container.add_child(Spacer(1))
            self.header_container.add_child(self.built_in_header)
            self.header_container.add_child(Spacer(1))
        else:
            # 设置quietStartUp 启动界面
            self.built_in_header = Text("", 0, 0)
            self.header_container.add_child(self.built_in_header)
        self.ui.request_render()

        # Initialize extensions first so resources are shown before messages
        await self.rebind_current_session()

        # Render initial messages AFTER showing loaded resources
        self.render_initial_messages()

        # Set up theme file watcher
        def handle_theme_change() -> None:
            self.ui.invalidate()
            self.update_editor_border_color()
            self.ui.request_render()

        on_theme_change(handle_theme_change)

        # 显示git 分支信息 (uses provider instead of footer)
        self.footer_data_provider.onBranchChange(lambda: self.ui.request_render())

        # 显示供应商信息
        await self.update_available_provider_count()

    def update_terminal_title(self) -> None:
        """Update terminal title with session name and cwd."""
        cwd_basename = os.path.basename(self.session_manager.get_cwd())
        session_name = self.session_manager.get_session_name()
        if session_name:
            self.ui.terminal.set_title(f"{APP_TITLE} - {session_name} - {cwd_basename}")
        else:
            self.ui.terminal.set_title(f"{APP_TITLE} - {cwd_basename}")

    # ── 交互主循环：get_user_input → session.prompt（阻塞，但 UI 靠事件异步刷新） ──
    async def run(self) -> None:
        """interactive mode运行入口"""
        await self.init()

        # 版本检查
        asyncio.ensure_future(self._run_version_check())

        # 包检查
        asyncio.ensure_future(self._run_package_update_check())

        # tmux 相关查询
        asyncio.ensure_future(self._run_tmux_keyboard_check())

        # Show startup warnings
        model_fallback_message = self.options.get("modelFallbackMessage")
        initial_message = self.options.get("initialMessage")
        initial_images = self.options.get("initialImages")
        initial_messages = self.options.get("initialMessages")

        models_json_error = self.session.modelRegistry.get_error()
        if models_json_error:
            self.show_error(f"models.json error: {models_json_error}")

        if model_fallback_message:
            self.show_warning(model_fallback_message)

        asyncio.ensure_future(self.maybe_warn_about_anthropic_subscription_auth())

        # 初始化消息
        if initial_message:
            try:
                await self.session.prompt(initial_message, {"images": initial_images})
            except Exception as error:  # noqa: BLE001 - mirrors the TS catch-all
                error_message = (
                    str(error)
                    if isinstance(error, Exception)
                    else "Unknown error occurred"
                )
                self.show_error(error_message)

        if initial_messages:
            for message in initial_messages:
                try:
                    await self.session.prompt(message)
                except Exception as error:  # noqa: BLE001
                    error_message = (
                        str(error)
                        if isinstance(error, Exception)
                        else "Unknown error occurred"
                    )
                    self.show_error(error_message)

        # 主要循环
        while True:
            user_input = await self.get_user_input()
            if user_input is None:
                return
            try:
                await self.session.prompt(user_input)
            except Exception as error:  # noqa: BLE001
                error_message = (
                    str(error)
                    if isinstance(error, Exception)
                    else "Unknown error occurred"
                )
                self.show_error(error_message)

    async def _run_version_check(self) -> None:
        try:
            new_release = await check_for_new_release(self.version)
        except Exception:  # noqa: BLE001 - mirrors the TS promise chain's implicit swallow
            return
        if new_release:
            self.show_new_version_notification(new_release)

    async def _run_package_update_check(self) -> None:
        try:
            updates = await self.check_for_package_updates()
        except Exception:  # noqa: BLE001
            return
        if updates:
            self.show_package_update_notification(updates)

    async def _run_tmux_keyboard_check(self) -> None:
        try:
            warning = await self.check_tmux_keyboard_setup()
        except Exception:  # noqa: BLE001
            return
        if warning:
            self.show_warning(warning)

    async def check_for_package_updates(self) -> list[str]:
        if offline_mode_enabled():
            return []

        try:
            package_manager = DefaultPackageManager(
                {
                    "cwd": self.session_manager.get_cwd(),
                    "agentDir": get_agent_dir(),
                    "settingsManager": self.settings_manager,
                }
            )
            updates = await package_manager.check_for_available_updates()
            return [update["displayName"] for update in updates]
        except Exception:  # noqa: BLE001 - TS catch returns []
            return []

    async def check_tmux_keyboard_setup(self) -> str | None:
        if not os.environ.get("TMUX"):
            return None

        async def run_tmux_show(option: str) -> str | None:
            proc = await asyncio.create_subprocess_exec(
                "tmux",
                "show",
                "-gv",
                option,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=2.0)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    proc.kill()
                return None
            except OSError:
                return None
            if proc.returncode != 0:
                return None
            return stdout.decode("utf-8", "replace").strip()

        extended_keys, extended_keys_format = await asyncio.gather(
            run_tmux_show("extended-keys"),
            run_tmux_show("extended-keys-format"),
        )

        # If we couldn't query tmux (timeout, sandbox, etc.), don't warn
        if extended_keys is None:
            return None

        if extended_keys not in ("on", "always"):
            return (
                "tmux extended-keys is off. Modified Enter keys may not work. "
                "Add `set -g extended-keys on` to ~/.tmux.conf and restart tmux."
            )

        if extended_keys_format == "xterm":
            return (
                "tmux extended-keys-format is xterm. Seed works best with csi-u. "
                "Add `set -g extended-keys-format csi-u` to ~/.tmux.conf and restart tmux."
            )

        return None

    def get_changelog_for_display(self) -> str | None:
        """Get changelog entries to display on startup.

        Only shows new entries since last seen version, skips for resumed sessions.
        """
        # Skip changelog for resumed/continued sessions (already have messages)
        if self.session.state.messages:
            return None

        last_version = self.settings_manager.get_last_changelog_version()
        changelog_path = get_changelog_path()
        entries = parse_changelog(changelog_path)

        if not last_version:
            # Fresh install - record the version, send telemetry, don't show changelog
            self.settings_manager.set_last_changelog_version(VERSION)
            self.report_install_telemetry(VERSION)
            return None

        new_entries = get_new_entries(entries, last_version)
        if new_entries:
            self.settings_manager.set_last_changelog_version(VERSION)
            self.report_install_telemetry(VERSION)
            return "\n\n".join(
                normalize_changelog_links(e.get("content") or "", e)
                for e in new_entries
            )

        return None

    def report_install_telemetry(self, version: str) -> None:
        if offline_mode_enabled():
            return

        if not is_install_telemetry_enabled(self.settings_manager):
            return

        async def send() -> None:
            try:
                async with httpx.AsyncClient() as client:
                    await client.get(
                        "https://pi.dev/api/report-install",
                        params={"version": version},
                        headers={"User-Agent": get_seed_user_agent(version)},
                        timeout=5.0,
                    )
            except Exception:  # noqa: BLE001 - telemetry never fails the session
                return

        asyncio.ensure_future(send())

    def get_markdown_theme_with_settings(self) -> MarkdownTheme:
        base = get_markdown_theme()
        return MarkdownTheme(
            heading=base.heading,
            link=base.link,
            link_url=base.link_url,
            code=base.code,
            code_block=base.code_block,
            code_block_border=base.code_block_border,
            quote=base.quote,
            quote_border=base.quote_border,
            hr=base.hr,
            list_bullet=base.list_bullet,
            bold=base.bold,
            italic=base.italic,
            strikethrough=base.strikethrough,
            underline=base.underline,
            highlight_code=base.highlight_code,
            code_block_indent=self.settings_manager.get_code_block_indent(),
        )

    # =========================================================================
    # Extension System
    # =========================================================================

    def format_display_path(self, p: str) -> str:
        home = os.path.expanduser("~")
        result = p

        # Replace home directory with ~
        if result.startswith(home):
            result = "~" + result[len(home) :]

        return result

    def format_extension_display_path(self, path: str) -> str:
        return re.sub(r"/index\.py$", "", self.format_display_path(path))

    def format_context_path(self, p: str) -> str:
        cwd = os.path.abspath(self.session_manager.get_cwd())
        absolute_path = (
            os.path.abspath(p)
            if os.path.isabs(p)
            else os.path.abspath(os.path.join(cwd, p))
        )
        relative_path = get_cwd_relative_path(absolute_path, cwd)
        if relative_path is not None:
            return relative_path

        return self.format_display_path(absolute_path)

    def get_startup_expansion_state(self) -> bool:
        return bool(self.options.get("verbose")) or self.tool_output_expanded

    def get_short_path(
        self, full_path: str, source_info: SourceInfo | None = None
    ) -> str:
        """Get a short path relative to the package root for display."""
        base_dir = (source_info or {}).get("baseDir")
        if base_dir and self.is_package_source(source_info):
            relative_path = os.path.relpath(
                os.path.abspath(full_path), os.path.abspath(base_dir)
            )
            if (
                relative_path
                and relative_path != "."
                and not relative_path.startswith("..")
                and not relative_path.startswith(".." + os.sep)
                and not os.path.isabs(relative_path)
            ):
                return relative_path.replace("\\", "/")

        source = (source_info or {}).get("source") or ""
        npm_match = re.search(r"node_modules/(@?[^/]+(?:/[^/]+)?)/(.*)", full_path)
        if npm_match and source.startswith("npm:"):
            return npm_match.group(2)

        git_match = re.search(r"git/[^/]+/[^/]+/(.*)", full_path)
        if git_match and source.startswith("git:"):
            return git_match.group(1)

        return self.format_display_path(full_path)

    def get_compact_path_label(
        self,
        resource_path: str,
        source_info: SourceInfo | None = None,
    ) -> str:
        short_path = self.get_short_path(resource_path, source_info)
        normalized_path = short_path.replace("\\", "/")
        segments = [
            segment
            for segment in normalized_path.split("/")
            if segment and segment != "~"
        ]
        if segments:
            return segments[-1]
        return short_path

    def get_compact_package_source_label(
        self, source_info: SourceInfo | None = None
    ) -> str:
        source = (source_info or {}).get("source") or ""
        if source.startswith("npm:"):
            return source[len("npm:") :] or source

        git_source = parse_git_url(source)
        if git_source:
            return git_source.get("path") or source

        return source

    def get_compact_extension_label(
        self,
        resource_path: str,
        source_info: SourceInfo | None = None,
    ) -> str:
        if not self.is_package_source(source_info):
            return self.get_compact_path_label(resource_path, source_info)

        source_label = self.get_compact_package_source_label(source_info)
        if not source_label:
            return self.get_compact_path_label(resource_path, source_info)

        short_path = self.get_short_path(resource_path, source_info).replace("\\", "/")
        package_path = short_path.removeprefix("extensions/")
        parsed_dir = posixpath.dirname(package_path)
        parsed_name = posixpath.basename(package_path)

        if parsed_name == "index":
            return (
                source_label
                if not parsed_dir or parsed_dir == "."
                else f"{source_label}:{parsed_dir}"
            )

        return f"{source_label}:{package_path}"

    def get_compact_display_path_segments(self, resource_path: str) -> list[str]:
        display_path = self.format_display_path(resource_path).replace("\\", "/")
        return [
            segment for segment in display_path.split("/") if segment and segment != "~"
        ]

    def get_compact_non_package_extension_label(
        self,
        resource_path: str,
        index: int,
        all_paths: list[dict[str, Any]],
    ) -> str:
        segments = all_paths[index]["segments"] if index < len(all_paths) else None
        if not segments:
            return self.get_compact_path_label(resource_path)

        for segment_count in range(1, len(segments) + 1):
            candidate = "/".join(segments[-segment_count:])
            is_unique = all(
                item_index == index
                or "/".join(item["segments"][-segment_count:]) != candidate
                for item_index, item in enumerate(all_paths)
            )

            if is_unique:
                return candidate

        return "/".join(segments)

    def get_compact_extension_labels(
        self, extensions: list[dict[str, Any]]
    ) -> list[str]:
        non_package_extensions: list[dict[str, Any]] = []
        for extension in extensions:
            segments = self.get_compact_display_path_segments(extension["path"])
            last_segment = segments[-1] if segments else None
            if len(segments) > 1 and last_segment == "index.py":
                segments.pop()
            non_package_extensions.append(
                {
                    "path": extension["path"],
                    "sourceInfo": extension.get("sourceInfo"),
                    "segments": segments,
                }
            )

        non_package_extensions = [
            extension
            for extension in non_package_extensions
            if not self.is_package_source(extension["sourceInfo"])
        ]

        labels: list[str] = []
        for extension in extensions:
            if self.is_package_source(extension.get("sourceInfo")):
                labels.append(
                    self.get_compact_extension_label(
                        extension["path"], extension.get("sourceInfo")
                    )
                )
                continue

            non_package_index = next(
                (
                    index
                    for index, item in enumerate(non_package_extensions)
                    if item["path"] == extension["path"]
                ),
                -1,
            )
            if non_package_index == -1:
                labels.append(
                    self.get_compact_path_label(
                        extension["path"], extension.get("sourceInfo")
                    )
                )
                continue

            labels.append(
                self.get_compact_non_package_extension_label(
                    extension["path"], non_package_index, non_package_extensions
                )
            )
        return labels

    def get_display_source_info(
        self,
        source_info: SourceInfo | None = None,
    ) -> dict[str, Any]:
        source = (source_info or {}).get("source") or "local"
        scope = (source_info or {}).get("scope") or "project"
        if source == "local":
            if scope == "user":
                return {"label": "user", "color": "muted"}
            if scope == "project":
                return {"label": "project", "color": "muted"}
            if scope == "temporary":
                return {"label": "path", "scopeLabel": "temp", "color": "muted"}
            return {"label": "path", "color": "muted"}

        if source == "cli":
            return {
                "label": "path",
                "scopeLabel": "temp" if scope == "temporary" else None,
                "color": "muted",
            }

        scope_label = (
            "user"
            if scope == "user"
            else "project"
            if scope == "project"
            else "temp"
            if scope == "temporary"
            else None
        )
        return {"label": source, "scopeLabel": scope_label, "color": "accent"}

    def get_scope_group(
        self,
        source_info: SourceInfo | None = None,
    ) -> Literal["user", "project", "path"]:
        source = (source_info or {}).get("source") or "local"
        scope = (source_info or {}).get("scope") or "project"
        if source == "cli" or scope == "temporary":
            return "path"
        if scope == "user":
            return "user"
        if scope == "project":
            return "project"
        return "path"

    def is_package_source(self, source_info: SourceInfo | None = None) -> bool:
        source = (source_info or {}).get("source") or ""
        return source.startswith(("npm:", "git:"))

    def build_scope_groups(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {
            "user": {"scope": "user", "paths": [], "packages": {}},
            "project": {"scope": "project", "paths": [], "packages": {}},
            "path": {"scope": "path", "paths": [], "packages": {}},
        }

        for item in items:
            group_key = self.get_scope_group(item.get("sourceInfo"))
            group = groups[group_key]
            source = (item.get("sourceInfo") or {}).get("source") or "local"

            if self.is_package_source(item.get("sourceInfo")):
                group["packages"].setdefault(source, []).append(item)
            else:
                group["paths"].append(item)

        return [
            group
            for group in (groups["project"], groups["user"], groups["path"])
            if group["paths"] or group["packages"]
        ]

    def format_scope_groups(
        self, groups: list[dict[str, Any]], options: dict[str, Any]
    ) -> str:
        lines: list[str] = []
        format_path: Callable[[dict[str, Any]], str] = options["formatPath"]
        format_package_path: Callable[[dict[str, Any], str], str] = options[
            "format_packagePath"
        ]

        for group in groups:
            lines.append(f"  {theme.fg('accent', group['scope'])}")

            for item in sorted(group["paths"], key=lambda item: item["path"]):
                lines.append(theme.fg("dim", f"    {format_path(item)}"))

            for source, items in sorted(
                group["packages"].items(), key=lambda entry: entry[0]
            ):
                lines.append(f"    {theme.fg('mdLink', source)}")
                for item in sorted(items, key=lambda item: item["path"]):
                    lines.append(
                        theme.fg("dim", f"      {format_package_path(item, source)}")
                    )

        return "\n".join(lines)

    def find_source_info_for_path(
        self, p: str, source_infos: dict[str, SourceInfo]
    ) -> SourceInfo | None:
        exact = source_infos.get(p)
        if exact:
            return exact

        current = p
        while "/" in current:
            current = current[: current.rfind("/")]
            parent = source_infos.get(current)
            if parent:
                return parent

        return None

    def format_path_with_source(
        self, p: str, source_info: SourceInfo | None = None
    ) -> str:
        if source_info:
            short_path = self.get_short_path(p, source_info)
            display = self.get_display_source_info(source_info)
            label_text = (
                f"{display['label']} ({display['scopeLabel']})"
                if display.get("scopeLabel")
                else display["label"]
            )
            return f"{label_text} {short_path}"
        return self.format_display_path(p)

    def format_diagnostics(
        self, diagnostics: list[ResourceDiagnostic], source_infos: dict[str, SourceInfo]
    ) -> str:
        lines: list[str] = []

        # Group collision diagnostics by name
        collisions: dict[str, list[ResourceDiagnostic]] = {}
        other_diagnostics: list[ResourceDiagnostic] = []

        for d in diagnostics:
            if d.get("type") == "collision" and d.get("collision"):
                collisions.setdefault(d["collision"]["name"], []).append(d)
            else:
                other_diagnostics.append(d)

        # Format collision diagnostics grouped by name
        for name, collision_list in collisions.items():
            first = collision_list[0].get("collision")
            if not first:
                continue
            lines.append(theme.fg("warning", f'  "{name}" collision:'))
            lines.append(
                theme.fg(
                    "dim",
                    f"    {theme.fg('success', '✓')} "
                    f"{self.format_path_with_source(first['winnerPath'], self.find_source_info_for_path(first['winnerPath'], source_infos))}",
                )
            )
            for d in collision_list:
                collision = d.get("collision")
                if collision:
                    lines.append(
                        theme.fg(
                            "dim",
                            f"    {theme.fg('warning', '✗')} "
                            f"{self.format_path_with_source(collision['loserPath'], self.find_source_info_for_path(collision['loserPath'], source_infos))} (skipped)",
                        )
                    )

        for d in other_diagnostics:
            color: ThemeColor = "error" if d.get("type") == "error" else "warning"
            if d.get("path"):
                diagnostic_path = cast("str", d["path"])
                formatted_path = self.format_path_with_source(
                    diagnostic_path,
                    self.find_source_info_for_path(diagnostic_path, source_infos),
                )
                lines.append(theme.fg(color, f"  {formatted_path}"))
                lines.append(theme.fg(color, f"    {d['message']}"))
            else:
                lines.append(theme.fg(color, f"  {d['message']}"))

        return "\n".join(lines)

    def show_loaded_resources(self, options: dict[str, Any] | None = None) -> None:
        """在聊天区展示已加载资源与诊断信息。"""
        options = options or {}
        show_listing = (
            bool(options.get("force"))
            or bool(self.options.get("verbose"))
            or not self.settings_manager.get_quiet_startup()
        )
        show_diagnostics = (
            show_listing or options.get("showDiagnosticsWhenQuiet") is True
        )
        if not show_listing and not show_diagnostics:
            return

        skills_result = self.session.resourceLoader.get_skills()
        prompts_result = self.session.resourceLoader.get_prompts()
        themes_result = self.session.resourceLoader.get_themes()
        extensions = options.get("extensions")
        if extensions is None:
            extensions = [
                {"path": extension["path"], "sourceInfo": extension.get("sourceInfo")}
                for extension in self.session.resourceLoader.get_extensions()[
                    "extensions"
                ]
            ]
        source_infos = self._collect_resource_source_infos(
            skills_result, prompts_result, themes_result, extensions
        )

        if show_listing:
            self._render_loaded_resource_listing(
                skills_result, prompts_result, themes_result, extensions
            )
        if show_diagnostics:
            self._render_resource_diagnostics(
                skills_result, prompts_result, themes_result, source_infos
            )

    def _collect_resource_source_infos(
        self,
        skills_result: dict[str, Any],
        prompts_result: dict[str, Any],
        themes_result: dict[str, Any],
        extensions: list[dict[str, Any]],
    ) -> dict[str, SourceInfo]:
        """汇总各资源路径对应的来源信息。"""
        source_infos: dict[str, SourceInfo] = {}
        for extension in extensions:
            if extension.get("sourceInfo"):
                source_infos[extension["path"]] = extension["sourceInfo"]
        for skill in skills_result["skills"]:
            if skill.get("sourceInfo"):
                source_infos[skill["filePath"]] = skill["sourceInfo"]
        for prompt in prompts_result["prompts"]:
            if prompt.get("sourceInfo"):
                source_infos[prompt.get("filePath") or ""] = prompt["sourceInfo"]
        for loaded_theme in themes_result["themes"]:
            if loaded_theme.sourcePath and loaded_theme.sourceInfo:
                source_infos[loaded_theme.sourcePath] = loaded_theme.sourceInfo
        return source_infos

    def _section_header(self, name: str, color: ThemeColor = "mdHeading") -> str:
        return theme.fg(color, f"[{name}]")

    def _format_compact_list(
        self,
        items: list[str],
        list_options: dict[str, Any] | None = None,
    ) -> str:
        labels = [item.strip() for item in items if item.strip()]
        if not list_options or list_options.get("sort") is not False:
            labels.sort()
        return theme.fg("dim", f"  {', '.join(labels)}")

    def _add_loaded_section(
        self,
        name: str,
        collapsed_body: str,
        expanded_body: str | None = None,
        color: ThemeColor = "mdHeading",
    ) -> None:
        section = ExpandableText(
            lambda: f"{self._section_header(name, color)}\n{collapsed_body}",
            lambda: (
                f"{self._section_header(name, color)}\n"
                f"{expanded_body if expanded_body is not None else collapsed_body}"
            ),
            self.get_startup_expansion_state(),
            0,
            0,
        )
        self.chat_container.add_child(section)
        self.chat_container.add_child(Spacer(1))

    def _render_loaded_resource_listing(
        self,
        skills_result: dict[str, Any],
        prompts_result: dict[str, Any],
        themes_result: dict[str, Any],
        extensions: list[dict[str, Any]],
    ) -> None:
        """渲染上下文、技能、提示词、扩展与主题的加载列表。"""
        context_files = self.session.resourceLoader.get_agents_files()["agentsFiles"]
        if context_files:
            self.chat_container.add_child(Spacer(1))
            context_list = "\n".join(
                theme.fg("dim", f"  {self.format_display_path(f['path'])}")
                for f in context_files
            )
            context_compact_list = self._format_compact_list(
                [
                    self.format_context_path(context_file["path"])
                    for context_file in context_files
                ],
                {"sort": False},
            )
            self._add_loaded_section("Context", context_compact_list, context_list)

        skills = skills_result["skills"]
        if skills:
            groups = self.build_scope_groups(
                [
                    {"path": skill["filePath"], "sourceInfo": skill.get("sourceInfo")}
                    for skill in skills
                ]
            )
            skill_list = self.format_scope_groups(
                groups,
                {
                    "formatPath": lambda item: self.format_display_path(item["path"]),
                    "format_packagePath": lambda item, **source: self.get_short_path(
                        item["path"], item.get("sourceInfo")
                    ),
                },
            )
            skill_compact_list = self._format_compact_list(
                [skill["name"] for skill in skills]
            )
            self._add_loaded_section("Skills", skill_compact_list, skill_list)

        templates = self.session.promptTemplates
        if templates:
            groups = self.build_scope_groups(
                [
                    {
                        "path": template.get("filePath") or "",
                        "sourceInfo": template.get("sourceInfo"),
                    }
                    for template in templates
                ]
            )
            template_by_path = {(t.get("filePath") or ""): t for t in templates}

            def format_template_path(item: dict[str, Any]) -> str:
                template = template_by_path.get(item["path"])
                return (
                    f"/{template['name']}"
                    if template
                    else self.format_display_path(item["path"])
                )

            template_list = self.format_scope_groups(
                groups,
                {
                    "formatPath": format_template_path,
                    "format_packagePath": lambda item, **source: format_template_path(
                        item
                    ),
                },
            )
            prompt_compact_list = self._format_compact_list(
                [f"/{template['name']}" for template in templates]
            )
            self._add_loaded_section("Prompts", prompt_compact_list, template_list)

        if extensions:
            groups = self.build_scope_groups(extensions)
            ext_list = self.format_scope_groups(
                groups,
                {
                    "formatPath": lambda item: self.format_extension_display_path(
                        item["path"]
                    ),
                    "format_packagePath": lambda item, **source: (
                        self.format_extension_display_path(
                            self.get_short_path(item["path"], item.get("sourceInfo"))
                        )
                    ),
                },
            )
            extension_compact_list = self._format_compact_list(
                self.get_compact_extension_labels(extensions)
            )
            self._add_loaded_section(
                "Extensions", extension_compact_list, ext_list, "mdHeading"
            )

        # Show loaded themes (excluding built-in)
        custom_themes = [t for t in themes_result["themes"] if t.sourcePath]
        if custom_themes:
            groups = self.build_scope_groups(
                [
                    {
                        "path": loaded_theme.sourcePath,
                        "sourceInfo": loaded_theme.sourceInfo,
                    }
                    for loaded_theme in custom_themes
                ]
            )
            theme_list = self.format_scope_groups(
                groups,
                {
                    "formatPath": lambda item: self.format_display_path(item["path"]),
                    "format_packagePath": lambda item, **source: self.get_short_path(
                        item["path"], item.get("sourceInfo")
                    ),
                },
            )
            theme_compact_list = self._format_compact_list(
                [
                    loaded_theme.name
                    or self.get_compact_path_label(
                        loaded_theme.sourcePath, loaded_theme.sourceInfo
                    )
                    for loaded_theme in custom_themes
                ]
            )
            self._add_loaded_section("Themes", theme_compact_list, theme_list)

    def _render_resource_diagnostics(
        self,
        skills_result: dict[str, Any],
        prompts_result: dict[str, Any],
        themes_result: dict[str, Any],
        source_infos: dict[str, SourceInfo],
    ) -> None:
        """渲染技能、提示词、扩展与主题的诊断信息。"""
        self._add_resource_diagnostics(
            "Skill conflicts", skills_result["diagnostics"], source_infos
        )
        self._add_resource_diagnostics(
            "Prompt conflicts", prompts_result["diagnostics"], source_infos
        )

        extension_diagnostics: list[ResourceDiagnostic] = []
        extension_errors = self.session.resourceLoader.get_extensions()["errors"]
        for error in extension_errors:
            extension_diagnostics.append(
                {"type": "error", "message": error["error"], "path": error["path"]}
            )

        command_diagnostics = self.session.extensionRunner.get_command_diagnostics()
        extension_diagnostics.extend(command_diagnostics)
        extension_diagnostics.extend(
            self.get_built_in_command_conflict_diagnostics(self.session.extensionRunner)
        )

        shortcut_diagnostics = self.session.extensionRunner.get_shortcut_diagnostics()
        extension_diagnostics.extend(shortcut_diagnostics)

        self._add_resource_diagnostics(
            "Extension issues", extension_diagnostics, source_infos
        )
        self._add_resource_diagnostics(
            "Theme conflicts", themes_result["diagnostics"], source_infos
        )

    def _add_resource_diagnostics(
        self,
        title: str,
        diagnostics: list[ResourceDiagnostic],
        source_infos: dict[str, SourceInfo],
    ) -> None:
        if not diagnostics:
            return
        warning_lines = self.format_diagnostics(diagnostics, source_infos)
        self.chat_container.add_child(
            Text(f"{theme.fg('warning', f'[{title}]')}\n{warning_lines}", 0, 0)
        )
        self.chat_container.add_child(Spacer(1))

    async def bind_current_session_extensions(self) -> None:
        """Initialize the extension system with TUI-based UI context."""
        ui_context = self.create_extension_ui_context()
        await self.session.bindExtensions(
            {
                "uiContext": ui_context,
                "mode": "tui",
                "abortHandler": lambda: self.restore_queued_messages_to_editor(
                    {"abort": True}
                ),
                "commandContextActions": {
                    "waitForIdle": lambda: self.session.agent.wait_for_idle(),
                    "newSession": self._extension_new_session,
                    "fork": self._extension_fork,
                    "navigateTree": self._extension_navigate_tree,
                    "switchSession": lambda session_path, options=None: (
                        self.handle_resume_session(session_path, options)
                    ),
                    "reload": lambda: self.handle_reload_command(),
                },
                "shutdownHandler": self._extension_shutdown,
                "onError": lambda error: self.show_extension_error(
                    cast("str", error.get("extensionPath")),
                    cast("str", error.get("error")),
                    error.get("stack"),
                ),
            }
        )

        set_registered_themes(self.session.resourceLoader.get_themes()["themes"])
        self.setup_autocomplete_provider()

        extension_runner = self.session.extensionRunner
        self.setup_extension_shortcuts(extension_runner)
        self.show_loaded_resources({"force": False, "showDiagnosticsWhenQuiet": True})
        self.show_startup_notices_if_needed()

    async def _extension_new_session(self, options: Any = None) -> dict[str, bool]:
        if self.loading_animation:
            self.loading_animation.stop()
            self.loading_animation = None
        self.status_container.clear()
        try:
            return await self.runtime_host.new_session(options)
        except Exception as error:  # noqa: BLE001
            await self.handle_fatal_runtime_error("Failed to create session", error)

    async def _extension_fork(
        self,
        entry_id: str,
        options: Any = None,
    ) -> dict[str, bool]:
        try:
            result = await self.runtime_host.fork(entry_id, options)
            if not result.get("cancelled"):
                self.editor.set_text(result.get("selectedText") or "")
                self.show_status("Forked to new session")
            return {"cancelled": bool(result.get("cancelled"))}
        except Exception as error:  # noqa: BLE001
            await self.handle_fatal_runtime_error("Failed to fork session", error)

    async def _extension_navigate_tree(
        self,
        target_id: str,
        options: Any = None,
    ) -> dict[str, bool]:
        options = options or {}
        result = await self.session.navigateTree(
            target_id,
            {
                "summarize": options.get("summarize"),
                "customInstructions": options.get("customInstructions"),
                "replaceInstructions": options.get("replaceInstructions"),
                "label": options.get("label"),
            },
        )
        if result.get("cancelled"):
            return {"cancelled": True}

        self.chat_container.clear()
        self.render_initial_messages()
        if result.get("editorText") and not self.editor.get_text().strip():
            self.editor.set_text(result["editorText"])
        self.show_status("Navigated to selected point")
        asyncio.ensure_future(self.flush_compaction_queue({"willRetry": False}))
        return {"cancelled": False}

    def _extension_shutdown(self) -> None:
        self.shutdown_requested = True
        if not self.session.isStreaming:
            asyncio.ensure_future(self.shutdown())

    def apply_runtime_settings(self) -> None:
        self.footer.set_session(self.session)
        self.footer.set_auto_compact_enabled(self.session.autoCompactionEnabled)
        self.footer_data_provider.set_cwd(self.session_manager.get_cwd())
        self.hide_thinking_block = self.settings_manager.get_hide_thinking_block()
        self.ui.set_show_hardware_cursor(
            self.settings_manager.get_show_hardware_cursor()
        )
        self.ui.set_clear_on_shrink(self.settings_manager.get_clear_on_shrink())
        editor_padding_x = self.settings_manager.get_editor_padding_x()
        autocomplete_max_visible = self.settings_manager.get_autocomplete_max_visible()
        self.default_editor.set_padding_x(editor_padding_x)
        self.default_editor.set_autocomplete_max_visible(autocomplete_max_visible)
        if self.editor is not self.default_editor:
            set_padding_x = getattr(self.editor, "set_padding_x", None)
            if set_padding_x is not None:
                set_padding_x(editor_padding_x)
            set_autocomplete_max_visible = getattr(
                self.editor, "set_autocomplete_max_visible", None
            )
            if set_autocomplete_max_visible is not None:
                set_autocomplete_max_visible(autocomplete_max_visible)

    async def rebind_current_session(
        self, options: dict[str, Any] | None = None
    ) -> None:
        options = options or {}
        if self.unsubscribe is not None:
            self.unsubscribe()
            self.unsubscribe = None
        self.apply_runtime_settings()
        if options.get("renderBeforeBind"):
            self.render_current_session_state()
            self.subscribe_to_agent()
            await self.bind_current_session_extensions()
        else:
            await self.bind_current_session_extensions()
            self.subscribe_to_agent()
        await self.update_available_provider_count()
        self.update_editor_border_color()
        self.update_terminal_title()

    async def handle_fatal_runtime_error(self, prefix: str, error: Any) -> NoReturn:
        message = str(error)
        self.show_error(f"{prefix}: {message}")
        stop_theme_watcher()
        self.stop()
        raise SystemExit(1)

    def render_current_session_state(self) -> None:
        self.chat_container.clear()
        self.pending_messages_container.clear()
        self.compaction_queued_messages = []
        self.streaming_component = None
        self.streaming_message = None
        self.pending_tools.clear()
        self.render_initial_messages()

    def _tool_execution_options(self) -> ToolExecutionOptions:
        """构造工具组件使用的图片显示选项。"""
        return {
            "show_images": self.settings_manager.get_show_images(),
            "image_width_cells": self.settings_manager.get_image_width_cells(),
        }

    def get_registered_tool_definition(self, tool_name: str) -> Any:
        """Get a registered tool definition by name (for custom rendering)."""
        return self.session.getToolDefinition(tool_name)

    def setup_extension_shortcuts(self, extension_runner: ExtensionRunner) -> None:
        """Set up keyboard shortcuts registered by extensions."""
        shortcuts = extension_runner.get_shortcuts(
            self.keybindings.get_effective_config()
        )
        if not shortcuts:
            return

        # Create a context for shortcut handlers
        def create_context() -> ExtensionContext:
            return self.session.extensionRunner.create_context()

        def on_extension_shortcut(data: str) -> bool:
            for shortcut_str, shortcut in shortcuts.items():
                # Extension shortcuts use the same format as KeyId
                if matches_key(data, shortcut_str):
                    # Run handler async, don't block input
                    async def run_handler(
                        shortcut: ExtensionShortcut = shortcut,
                    ) -> None:
                        try:
                            await shortcut["handler"](create_context())
                        except Exception as err:  # noqa: BLE001
                            message = str(err)
                            self.show_error(f"Shortcut handler error: {message}")

                    asyncio.ensure_future(run_handler())
                    return True
            return False

        # Set up the extension shortcut handler on the default editor
        self.default_editor.onExtensionShortcut = on_extension_shortcut

    def set_extension_status(self, key: str, text: str | None) -> None:
        """Set extension status text in the footer."""
        self.footer_data_provider.set_extension_status(key, text)
        self.ui.request_render()

    def get_working_loader_message(self) -> str:
        return (
            self.working_message
            if self.working_message is not None
            else self.default_working_message
        )

    def create_working_loader(self) -> Loader:
        return Loader(
            self.ui,
            lambda spinner: theme.fg("accent", spinner),
            lambda text: theme.fg("muted", text),
            self.get_working_loader_message(),
            self.working_indicator_options,
        )

    def stop_working_loader(self) -> None:
        if self.loading_animation:
            self.loading_animation.stop()
            self.loading_animation = None
        self.status_container.clear()

    def set_working_visible(self, visible: bool) -> None:
        self.working_visible = visible
        if not visible:
            self.stop_working_loader()
            self.ui.request_render()
            return
        if self.session.isStreaming and not self.loading_animation:
            self.status_container.clear()
            self.loading_animation = self.create_working_loader()
            self.status_container.add_child(self.loading_animation)
        self.ui.request_render()

    def set_working_indicator(
        self, options: LoaderIndicatorOptions | None = None
    ) -> None:
        self.working_indicator_options = options
        if self.loading_animation:
            self.loading_animation.set_indicator(options)
        self.ui.request_render()

    def set_hidden_thinking_label(self, label: str | None = None) -> None:
        self.hidden_thinking_label = (
            label if label is not None else self.default_hidden_thinking_label
        )
        for child in self.chat_container.children:
            if isinstance(child, AssistantMessageComponent):
                child.set_hidden_thinking_label(self.hidden_thinking_label)
        if self.streaming_component:
            self.streaming_component.set_hidden_thinking_label(
                self.hidden_thinking_label
            )
        self.ui.request_render()

    def set_extension_widget(
        self,
        key: str,
        content: Any,
        options: ExtensionWidgetOptions | None = None,
    ) -> None:
        """Set an extension widget (string array or custom component)."""
        placement = (options or {}).get("placement") or "aboveEditor"

        def remove_existing(map: dict[str, Component]) -> None:
            self._dispose_component(map.get(key))
            map.pop(key, None)

        remove_existing(self.extension_widgets_above)
        remove_existing(self.extension_widgets_below)

        if content is None:
            self.render_widgets()
            return

        if isinstance(content, (list, tuple)):
            # Wrap string array in a Container with Text components
            container = Container()
            for line in list(content)[: InteractiveMode.MAX_WIDGET_LINES]:
                container.add_child(Text(line, 1, 0))
            if len(content) > InteractiveMode.MAX_WIDGET_LINES:
                container.add_child(
                    Text(theme.fg("muted", "... (widget truncated)"), 1, 0)
                )
            component: Component = container
        else:
            # Factory function - create component
            component = content(self.ui, theme)

        target_map = (
            self.extension_widgets_below
            if placement == "belowEditor"
            else self.extension_widgets_above
        )
        target_map[key] = component
        self.render_widgets()

    def clear_extension_widgets(self) -> None:
        for widget in self.extension_widgets_above.values():
            self._dispose_component(widget)
        for widget in self.extension_widgets_below.values():
            self._dispose_component(widget)
        self.extension_widgets_above.clear()
        self.extension_widgets_below.clear()
        self.render_widgets()

    def reset_extension_ui(self) -> None:
        if self.extension_selector:
            self.hide_extension_selector()
        if self.extension_input:
            self.hide_extension_input()
        if self.extension_editor:
            self.hide_extension_editor()
        self.ui.hide_overlay()
        self.clear_extension_terminal_input_listeners()
        self.set_extension_footer(None)
        self.set_extension_header(None)
        self.clear_extension_widgets()
        self.footer_data_provider.clear_extension_statuses()
        self.footer.invalidate()
        self.autocomplete_provider_wrappers = []
        self.set_custom_editor_component(None)
        self.setup_autocomplete_provider()
        self.default_editor.onExtensionShortcut = None
        self.update_terminal_title()
        self.working_message = None
        self.working_visible = True
        self.set_working_indicator()
        if self.loading_animation:
            self.loading_animation.set_message(
                f"{self.default_working_message} ({key_text('app.interrupt')} to interrupt)"
            )
        self.set_hidden_thinking_label()

    # Maximum total widget lines to prevent viewport overflow
    MAX_WIDGET_LINES = 10

    def render_widgets(self) -> None:
        """Render all extension widgets to the widget container."""
        if not self.widget_container_above or not self.widget_container_below:
            return
        self.render_widget_container(
            self.widget_container_above, self.extension_widgets_above, True, True
        )
        self.render_widget_container(
            self.widget_container_below, self.extension_widgets_below, False, False
        )
        self.ui.request_render()

    def render_widget_container(
        self,
        container: Container,
        widgets: dict[str, Component],
        spacer_when_empty: bool,
        leading_spacer: bool,
    ) -> None:
        container.clear()

        if not widgets:
            if spacer_when_empty:
                container.add_child(Spacer(1))
            return

        if leading_spacer:
            container.add_child(Spacer(1))
        for component in widgets.values():
            container.add_child(component)

    def _dispose_component(self, component: Component | None) -> None:
        """释放组件资源；``Component`` 协议未声明 ``dispose``，按约定探测。"""
        dispose = getattr(component, "dispose", None)
        if dispose is not None:
            dispose()

    def set_extension_footer(self, factory: Callable[..., Any] | None) -> None:
        """Set a custom footer component, or restore the built-in footer."""
        self._dispose_component(self.custom_footer)

        # Remove current footer from UI
        if self.custom_footer:
            self.ui.remove_child(self.custom_footer)
        else:
            self.ui.remove_child(self.footer)

        if factory:
            # Create and add custom footer, passing the data provider
            custom_footer = factory(self.ui, theme, self.footer_data_provider)
            self.custom_footer = custom_footer
            self.ui.add_child(custom_footer)
        else:
            # Restore built-in footer
            self.custom_footer = None
            self.ui.add_child(self.footer)

        self.ui.request_render()

    def set_extension_header(self, factory: Callable[..., Any] | None) -> None:
        """Set a custom header component, or restore the built-in header."""
        # Header may not be initialized yet if called during early initialization
        if not self.built_in_header:
            return

        # Dispose existing custom header
        self._dispose_component(self.custom_header)

        # Find the index of the current header in the header container
        current_header = self.custom_header or self.built_in_header
        children = self.header_container.children
        index = children.index(current_header) if current_header in children else -1

        if factory:
            # Create and add custom header
            custom_header = factory(self.ui, theme)
            self.custom_header = custom_header
            if is_expandable(custom_header):
                custom_header.setExpanded(self.tool_output_expanded)
            if index != -1:
                children[index] = custom_header
            else:
                # If not found (e.g. built_in_header was never added), add at the top
                children.insert(0, custom_header)
        else:
            # Restore built-in header
            self.custom_header = None
            if is_expandable(self.built_in_header):
                self.built_in_header.setExpanded(self.tool_output_expanded)
            if index != -1:
                children[index] = self.built_in_header

        self.ui.request_render()

    def add_extension_terminal_input_listener(
        self, handler: Callable[[str], Any]
    ) -> Callable[[], None]:
        unsubscribe = self.ui.add_input_listener(handler)
        self.extension_terminal_input_unsubscribers.add(unsubscribe)

        def remove() -> None:
            unsubscribe()
            self.extension_terminal_input_unsubscribers.discard(unsubscribe)

        return remove

    def clear_extension_terminal_input_listeners(self) -> None:
        for unsubscribe in list(self.extension_terminal_input_unsubscribers):
            unsubscribe()
        self.extension_terminal_input_unsubscribers.clear()

    def create_project_trust_context(self, cwd: str) -> ProjectTrustContext:
        """Create the ExtensionUIContext for extensions."""
        ui = self.create_extension_ui_context()
        return {
            "cwd": cwd,
            "mode": "tui",
            "hasUI": True,
            "ui": {
                "select": ui.select,
                "confirm": ui.confirm,
                "input": ui.input,
                "notify": ui.notify,
            },
        }

    def create_extension_ui_context(self) -> ExtensionUIContext:
        return cast("ExtensionUIContext", ExtensionUIContextImpl(self))

    def show_extension_selector(
        self,
        title: str,
        options: list[str],
        opts: ExtensionUIDialogOptions | None = None,
    ) -> Awaitable[str | None]:
        """Show a selector for extensions."""

        async def run() -> str | None:
            return await self._show_extension_selector_async(title, options, opts)

        return run()

    async def _show_extension_selector_async(
        self,
        title: str,
        options: list[str],
        opts: ExtensionUIDialogOptions | None,
    ) -> str | None:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str | None] = loop.create_future()
        signal = (opts or {}).get("signal")

        if signal is not None and getattr(signal, "aborted", False):
            return None

        def on_abort() -> None:
            self.hide_extension_selector()
            if not future.done():
                future.set_result(None)

        remove_abort = add_abort_listener(signal, on_abort)

        def on_select(option: str) -> None:
            remove_abort()
            self.hide_extension_selector()
            if not future.done():
                future.set_result(option)

        def on_cancel() -> None:
            remove_abort()
            self.hide_extension_selector()
            if not future.done():
                future.set_result(None)

        self.extension_selector = ExtensionSelectorComponent(
            title,
            options,
            on_select,
            on_cancel,
            {
                "tui": self.ui,
                "timeout": (opts or {}).get("timeout"),
                "onToggleToolsExpanded": lambda: self.toggle_tool_output_expansion(),
            },
        )

        self.editor_container.clear()
        self.editor_container.add_child(self.extension_selector)
        self.ui.set_focus(self.extension_selector)
        self.ui.request_render()
        return await future

    def hide_extension_selector(self) -> None:
        """Hide the extension selector."""
        self._dispose_component(self.extension_selector)
        self.editor_container.clear()
        self.editor_container.add_child(self.editor)
        self.extension_selector = None
        self.ui.set_focus(self.editor)
        self.ui.request_render()

    async def show_extension_confirm(
        self,
        title: str,
        message: str,
        opts: ExtensionUIDialogOptions | None = None,
    ) -> bool:
        """Show a confirmation dialog for extensions."""
        result = await self.show_extension_selector(
            f"{title}\n{message}", ["Yes", "No"], opts
        )
        return result == "Yes"

    async def prompt_for_missing_session_cwd(
        self, error: MissingSessionCwdError
    ) -> str | None:
        confirmed = await self.show_extension_confirm(
            "Session cwd not found", format_missing_session_cwd_prompt(error.issue)
        )
        return error.issue.get("fallbackCwd") if confirmed else None

    def show_extension_input(
        self,
        title: str,
        placeholder: str | None = None,
        opts: ExtensionUIDialogOptions | None = None,
    ) -> Awaitable[str | None]:
        """Show a text input for extensions."""
        return self._show_extension_input_async(title, placeholder, opts)

    async def _show_extension_input_async(
        self,
        title: str,
        placeholder: str | None,
        opts: ExtensionUIDialogOptions | None,
    ) -> str | None:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str | None] = loop.create_future()
        signal = (opts or {}).get("signal")

        if signal is not None and getattr(signal, "aborted", False):
            return None

        def on_abort() -> None:
            self.hide_extension_input()
            if not future.done():
                future.set_result(None)

        remove_abort = add_abort_listener(signal, on_abort)

        def on_submit(value: str) -> None:
            remove_abort()
            self.hide_extension_input()
            if not future.done():
                future.set_result(value)

        def on_cancel() -> None:
            remove_abort()
            self.hide_extension_input()
            if not future.done():
                future.set_result(None)

        self.extension_input = ExtensionInputComponent(
            title,
            placeholder,
            on_submit,
            on_cancel,
            {"tui": self.ui, "timeout": (opts or {}).get("timeout")},
        )

        self.editor_container.clear()
        self.editor_container.add_child(self.extension_input)
        self.ui.set_focus(self.extension_input)
        self.ui.request_render()
        return await future

    def hide_extension_input(self) -> None:
        """Hide the extension input."""
        self._dispose_component(self.extension_input)
        self.editor_container.clear()
        self.editor_container.add_child(self.editor)
        self.extension_input = None
        self.ui.set_focus(self.editor)
        self.ui.request_render()

    def show_extension_editor(
        self, title: str, prefill: str | None = None
    ) -> Awaitable[str | None]:
        """Show a multi-line editor for extensions (with Ctrl+G support)."""
        return self._show_extension_editor_async(title, prefill)

    async def _show_extension_editor_async(
        self, title: str, prefill: str | None
    ) -> str | None:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str | None] = loop.create_future()

        def on_submit(value: str) -> None:
            self.hide_extension_editor()
            if not future.done():
                future.set_result(value)

        def on_cancel() -> None:
            self.hide_extension_editor()
            if not future.done():
                future.set_result(None)

        self.extension_editor = ExtensionEditorComponent(
            self.ui,
            self.keybindings,
            title,
            prefill,
            on_submit,
            on_cancel,
        )

        self.editor_container.clear()
        self.editor_container.add_child(self.extension_editor)
        self.ui.set_focus(self.extension_editor)
        self.ui.request_render()
        return await future

    def hide_extension_editor(self) -> None:
        """Hide the extension editor."""
        self.editor_container.clear()
        self.editor_container.add_child(self.editor)
        self.extension_editor = None
        self.ui.set_focus(self.editor)
        self.ui.request_render()

    def set_custom_editor_component(self, factory: EditorFactory | None) -> None:
        """Set a custom editor component from an extension. Pass None to restore the default editor."""
        self.editor_component_factory = factory

        # Save text from current editor before switching
        current_text = self.editor.get_text()

        self.editor_container.clear()

        if factory:
            # Create the custom editor with tui, theme, and keybindings
            new_editor = factory(self.ui, get_editor_theme(), self.keybindings)
            editor_obj = cast("Any", new_editor)

            # Wire up callbacks from the default editor
            editor_obj.on_submit = self.default_editor.on_submit
            editor_obj.on_change = self.default_editor.on_change

            # Copy text from previous editor
            editor_obj.set_text(current_text)

            # Copy appearance settings if supported
            if getattr(editor_obj, "border_color", None) is not None:
                editor_obj.border_color = self.default_editor.border_color
            set_padding_x = getattr(editor_obj, "set_padding_x", None)
            if set_padding_x is not None:
                set_padding_x(self.default_editor.get_padding_x())

            # Set autocomplete if supported
            set_autocomplete_provider = getattr(
                editor_obj, "set_autocomplete_provider", None
            )
            if set_autocomplete_provider is not None and self.autocomplete_provider:
                set_autocomplete_provider(self.autocomplete_provider)

            # If extending CustomEditor, copy app-level handlers
            if isinstance(getattr(editor_obj, "actionHandlers", None), dict):
                if not getattr(editor_obj, "on_escape", None):
                    editor_obj.on_escape = lambda: (
                        self.default_editor.on_escape()
                        if self.default_editor.on_escape
                        else None
                    )
                if not getattr(editor_obj, "onCtrlD", None):
                    editor_obj.onCtrlD = lambda: (
                        self.default_editor.onCtrlD()
                        if self.default_editor.onCtrlD
                        else None
                    )
                if not getattr(editor_obj, "onPasteImage", None):
                    editor_obj.onPasteImage = lambda: (
                        self.default_editor.onPasteImage()
                        if self.default_editor.onPasteImage
                        else None
                    )
                if not getattr(editor_obj, "onExtensionShortcut", None):
                    editor_obj.onExtensionShortcut = lambda data: (
                        self.default_editor.onExtensionShortcut(data)
                        if self.default_editor.onExtensionShortcut
                        else False
                    )
                # Copy action handlers (clear, suspend, model switching, etc.)
                for action, handler in self.default_editor.actionHandlers.items():
                    editor_obj.actionHandlers[action] = handler

            self.editor = new_editor
        else:
            # Restore default editor with text from custom editor
            self.default_editor.set_text(current_text)
            self.editor = self.default_editor

        self.editor_container.add_child(self.editor)
        self.ui.set_focus(self.editor)
        self.ui.request_render()

    def show_extension_notify(self, message: str, type: str | None = None) -> None:
        """Show a notification for extensions."""
        if type == "error":
            self.show_error(message)
        elif type == "warning":
            self.show_warning(message)
        else:
            self.show_status(message)

    async def show_extension_custom(
        self,
        factory: Callable[..., Any],
        options: dict[str, Any] | None = None,
    ) -> Any:
        """Show a custom component with keyboard focus. Overlay mode renders on top of existing content."""
        options = options or {}
        saved_text = self.editor.get_text()
        is_overlay = bool(options.get("overlay"))

        def restore_editor() -> None:
            self.editor_container.clear()
            self.editor_container.add_child(self.editor)
            self.editor.set_text(saved_text)
            self.ui.set_focus(self.editor)
            self.ui.request_render()

        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        state: dict[str, Any] = {"component": None, "closed": False}

        def close(result: Any) -> None:
            if state["closed"]:
                return
            state["closed"] = True
            if is_overlay:
                self.ui.hide_overlay()
            else:
                restore_editor()
            # Note: both branches above already call requestRender
            if not future.done():
                future.set_result(result)
            try:
                dispose = getattr(state["component"], "dispose", None)
                if dispose is not None:
                    dispose()
            except Exception:  # noqa: BLE001, S110 - ignore dispose errors
                pass

        async def mount() -> None:
            try:
                component = await factory(self.ui, theme, self.keybindings, close)
            except Exception as err:  # noqa: BLE001
                if state["closed"]:
                    return
                if not is_overlay:
                    restore_editor()
                if not future.done():
                    future.set_exception(err)
                return
            if state["closed"]:
                return
            state["component"] = component
            if is_overlay:
                # Resolve overlay options - can be static or dynamic function
                def resolve_options() -> OverlayOptions | None:
                    overlay_options = options.get("overlayOptions")
                    if overlay_options is not None:
                        return cast(
                            "OverlayOptions",
                            overlay_options()
                            if callable(overlay_options)
                            else overlay_options,
                        )
                    # Fallback: use component's width property if available
                    width = getattr(component, "width", None)
                    if not width:
                        return None
                    return cast("OverlayOptions", {"width": width})

                handle = self.ui.show_overlay(component, resolve_options())
                # Expose handle to caller for visibility control
                on_handle = options.get("onHandle")
                if on_handle is not None:
                    on_handle(handle)
            else:
                self.editor_container.clear()
                self.editor_container.add_child(component)
                self.ui.set_focus(component)
                self.ui.request_render()

        asyncio.ensure_future(mount())
        return await future

    def show_extension_error(
        self,
        extension_path: str,
        error: str,
        stack: str | None = None,
    ) -> None:
        """Show an extension error in the UI."""
        error_msg = f'Extension "{extension_path}" error: {error}'
        error_text = Text(theme.fg("error", error_msg), 1, 0)
        self.chat_container.add_child(error_text)
        if stack:
            # Show stack trace in dim color, indented
            stack_lines = "\n".join(
                theme.fg("dim", f"  {line.strip()}") for line in stack.split("\n")[1:]
            )
            if stack_lines:
                self.chat_container.add_child(Text(stack_lines, 1, 0))
        self.ui.request_render()

    # =========================================================================
    # Key Handlers
    # =========================================================================

    def setup_key_handlers(self) -> None:
        # Set up handlers on default_editor - they use this.editor for text access
        # so they work correctly regardless of which editor is active
        def on_escape() -> None:
            if self.session.isStreaming:
                self.restore_queued_messages_to_editor({"abort": True})
            elif self.session.isBashRunning:
                self.session.abortBash()
            elif self.is_bash_mode:
                self.editor.set_text("")
                self.is_bash_mode = False
                self.update_editor_border_color()
            elif not self.editor.get_text().strip():
                # Double-escape with empty editor triggers /tree, /fork, or nothing based on setting
                action = self.settings_manager.get_double_escape_action()
                if action != "none":
                    now = time.time() * 1000
                    if now - self.last_escape_time < 500:
                        if action == "tree":
                            self.show_tree_selector()
                        else:
                            self.show_user_message_selector()
                        self.last_escape_time = 0.0
                    else:
                        self.last_escape_time = now

        self.default_editor.on_escape = on_escape

        # Register app action handlers
        self.default_editor.on_action("app.clear", lambda: self.handle_ctrl_c())
        self.default_editor.onCtrlD = lambda: self.handle_ctrl_d()
        self.default_editor.on_action("app.suspend", lambda: self.handle_ctrl_z())
        self.default_editor.on_action(
            "app.thinking.cycle", lambda: self.cycle_thinking_level()
        )
        self.default_editor.on_action(
            "app.model.cycleForward", lambda: self._start_cycle_model("forward")
        )
        self.default_editor.on_action(
            "app.model.cycleBackward", lambda: self._start_cycle_model("backward")
        )

        # Global debug handler on TUI (works regardless of focus)
        self.ui.on_debug = lambda: self.handle_debug_command()
        self.default_editor.on_action(
            "app.model.select", lambda: self.show_model_selector()
        )
        self.default_editor.on_action(
            "app.tools.expand", lambda: self.toggle_tool_output_expansion()
        )
        self.default_editor.on_action(
            "app.thinking.toggle", lambda: self.toggle_thinking_block_visibility()
        )
        self.default_editor.on_action(
            "app.editor.external", lambda: self._start_open_external_editor()
        )
        self.default_editor.on_action(
            "app.message.followUp", lambda: self._start_follow_up()
        )
        self.default_editor.on_action(
            "app.message.dequeue", lambda: self.handle_dequeue()
        )
        self.default_editor.on_action(
            "app.session.new", lambda: self._start_clear_command()
        )
        self.default_editor.on_action(
            "app.session.tree", lambda: self.show_tree_selector()
        )
        self.default_editor.on_action(
            "app.session.fork", lambda: self.show_user_message_selector()
        )
        self.default_editor.on_action(
            "app.session.resume", lambda: self.show_session_selector()
        )

        def on_change(text: str) -> None:
            was_bash_mode = self.is_bash_mode
            self.is_bash_mode = text.lstrip().startswith("!")
            if was_bash_mode != self.is_bash_mode:
                self.update_editor_border_color()

        self.default_editor.on_change = on_change

        # Handle clipboard image paste (triggered on Ctrl+V)
        def on_paste_image() -> None:
            asyncio.ensure_future(self.handle_clipboard_image_paste())

        self.default_editor.onPasteImage = on_paste_image

    def _start_cycle_model(self, direction: Literal["forward", "backward"]) -> None:
        asyncio.ensure_future(self.cycle_model(direction))

    def _start_open_external_editor(self) -> None:
        asyncio.ensure_future(self.open_external_editor())

    def _start_follow_up(self) -> None:
        asyncio.ensure_future(self.handle_follow_up())

    def _start_clear_command(self) -> None:
        asyncio.ensure_future(self.handle_clear_command())

    async def handle_clipboard_image_paste(self) -> None:
        try:
            image = await read_clipboard_image()
            if not image:
                return

            # Write to temp file
            tmp_dir = tempfile.gettempdir()
            ext = extension_for_image_mime_type(image["mimeType"]) or "png"
            file_name = f"seed-clipboard-{uuid.uuid4()}.{ext}"
            file_path = os.path.join(tmp_dir, file_name)
            await asyncio.to_thread(Path(file_path).write_bytes, image["bytes"])

            # Insert file path directly
            insert_text_at_cursor = getattr(self.editor, "insert_text_at_cursor", None)
            if insert_text_at_cursor is not None:
                insert_text_at_cursor(file_path)
            self.ui.request_render()
        except Exception:  # noqa: BLE001, S110
            # Silently ignore clipboard errors (may not have permission, etc.)
            pass

    def setup_editor_submit_handler(self) -> None:
        self.default_editor.on_submit = self._on_editor_submit

    def _on_editor_submit(self, text: str) -> None:
        asyncio.ensure_future(self.handle_editor_submit(text))

    async def _handle_slash_command(self, text: str) -> bool:
        """执行内置斜杠命令；未匹配时返回 False 以便继续作为普通输入处理。"""
        if text == "/settings":
            self.show_settings_selector()
            self.editor.set_text("")
            return True
        if text == "/scoped-models":
            self.editor.set_text("")
            await self.show_models_selector()
            return True
        if text == "/model" or text.startswith("/model "):
            search_term = text[7:].strip() if text.startswith("/model ") else None
            self.editor.set_text("")
            await self.handle_model_command(search_term)
            return True
        if text == "/export" or text.startswith("/export "):
            await self.handle_export_command(text)
            self.editor.set_text("")
            return True
        if text == "/import" or text.startswith("/import "):
            await self.handle_import_command(text)
            self.editor.set_text("")
            return True
        if text == "/share":
            await self.handle_share_command()
            self.editor.set_text("")
            return True
        if text == "/copy":
            await self.handle_copy_command()
            self.editor.set_text("")
            return True
        if text == "/name" or text.startswith("/name "):
            self.handle_name_command(text)
            self.editor.set_text("")
            return True
        if text == "/session":
            self.handle_session_command()
            self.editor.set_text("")
            return True
        if text == "/changelog":
            self.handle_changelog_command()
            self.editor.set_text("")
            return True
        if text == "/hotkeys":
            self.handle_hotkeys_command()
            self.editor.set_text("")
            return True
        if text == "/fork":
            self.show_user_message_selector()
            self.editor.set_text("")
            return True
        if text == "/clone":
            self.editor.set_text("")
            await self.handle_clone_command()
            return True
        if text == "/tree":
            self.show_tree_selector()
            self.editor.set_text("")
            return True
        if text == "/trust":
            self.show_trust_selector()
            self.editor.set_text("")
            return True
        if text == "/login":
            asyncio.ensure_future(self.show_o_auth_selector("login"))
            self.editor.set_text("")
            return True
        if text == "/logout":
            asyncio.ensure_future(self.show_o_auth_selector("logout"))
            self.editor.set_text("")
            return True
        if text == "/new":
            self.editor.set_text("")
            await self.handle_clear_command()
            return True
        if text == "/compact" or text.startswith("/compact "):
            custom_instructions = (
                text[9:].strip() if text.startswith("/compact ") else None
            )
            self.editor.set_text("")
            await self.handle_compact_command(custom_instructions)
            return True
        if text == "/reload":
            self.editor.set_text("")
            await self.handle_reload_command()
            return True
        if text == "/debug":
            self.handle_debug_command()
            self.editor.set_text("")
            return True
        if text == "/arminsayshi":
            self.handle_armin_says_hi()
            self.editor.set_text("")
            return True
        if text == "/dementedelves":
            self.handle_demented_delves()
            self.editor.set_text("")
            return True
        if text == "/resume":
            self.show_session_selector()
            self.editor.set_text("")
            return True
        if text == "/quit":
            self.editor.set_text("")
            await self.shutdown()
            return True

        return False

    async def handle_editor_submit(self, text: str) -> None:
        """处理编辑器提交，分发斜杠命令或发送提示。"""
        text = text.strip()
        if not text:
            return

        if text.startswith("/") and await self._handle_slash_command(text):
            return

        # Handle bash command (! for normal, !! for excluded from context)
        if text.startswith("!"):
            is_excluded = text.startswith("!!")
            command = text[2:].strip() if is_excluded else text[1:].strip()
            if command:
                if self.session.isBashRunning:
                    self.show_warning(
                        "A bash command is already running. Press Esc to cancel it first."
                    )
                    self.editor.set_text(text)
                    return
                self._add_to_history(text)
                await self.handle_bash_command(command, is_excluded)
                self.is_bash_mode = False
                self.update_editor_border_color()
                return

        # Queue input during compaction (extension commands execute immediately)
        if self.session.isCompacting:
            if self.is_extension_command(text):
                self._add_to_history(text)
                self.editor.set_text("")
                await self.session.prompt(text)
            else:
                self.queue_compaction_message(text, "steer")
            return

        # If streaming, use prompt() with steer behavior
        # This handles extension commands (execute immediately), prompt template expansion, and queueing
        if self.session.isStreaming:
            self._add_to_history(text)
            self.editor.set_text("")
            await self.session.prompt(text, {"streamingBehavior": "steer"})
            self.update_pending_messages_display()
            self.ui.request_render()
            return

        # Normal message submission
        # First, move any pending bash components to chat
        self.flush_pending_bash_components()

        if self.on_input_callback:
            self.on_input_callback(text)
        else:
            self.pending_user_inputs.append(text)
        self._add_to_history(text)

    def _add_to_history(self, text: str) -> None:
        """把文本写入编辑器历史（自定义编辑器可能不提供该能力）。"""
        add_to_history = getattr(self.editor, "add_to_history", None)
        if add_to_history is not None:
            add_to_history(text)

    def subscribe_to_agent(self) -> None:
        async def on_event(event: Any) -> None:
            await self.handle_event(event)

        self.unsubscribe = self.session.subscribe(
            lambda event: asyncio.ensure_future(on_event(event))
        )

    async def handle_event(self, event: Any) -> None:
        """分发会话事件到对应的 UI 处理器。"""
        if not self.is_initialized:
            await self.init()

        self.footer.invalidate()

        event_type = event.get("type")
        if event_type == "agent_start":
            self._handle_agent_start_event(event)
        elif event_type == "queue_update":
            self.update_pending_messages_display()
            self.ui.request_render()
        elif event_type == "session_info_changed":
            self.update_terminal_title()
            self.footer.invalidate()
            self.ui.request_render()
        elif event_type == "thinking_level_changed":
            self.footer.invalidate()
            self.update_editor_border_color()
        elif event_type == "message_start":
            self._handle_message_start_event(event)
        elif event_type == "message_update":
            self._handle_message_update_event(event)
        elif event_type == "message_end":
            self._handle_message_end_event(event)
        elif event_type == "tool_execution_start":
            self._handle_tool_execution_start_event(event)
        elif event_type == "tool_execution_update":
            self._handle_tool_execution_update_event(event)
        elif event_type == "tool_execution_end":
            self._handle_tool_execution_end_event(event)
        elif event_type == "agent_end":
            await self._handle_agent_end_event(event)
        elif event_type == "compaction_start":
            self._handle_compaction_start_event(event)
        elif event_type == "compaction_end":
            self._handle_compaction_end_event(event)
        elif event_type == "auto_retry_start":
            self._handle_auto_retry_start_event(event)
        elif event_type == "auto_retry_end":
            self._handle_auto_retry_end_event(event)

    def _handle_agent_start_event(self, event: Any) -> None:
        self.pending_tools.clear()
        if self.settings_manager.get_show_terminal_progress():
            self.ui.terminal.set_progress(True)
        # Restore main escape handler if retry handler is still active
        # (retry success event fires later, but we need main handler now)
        if self.retry_escape_handler:
            self.default_editor.on_escape = self.retry_escape_handler
            self.retry_escape_handler = None
        if self.retry_countdown:
            self.retry_countdown.dispose()
            self.retry_countdown = None
        if self.retry_loader:
            self.retry_loader.stop()
            self.retry_loader = None
        self.stop_working_loader()
        if self.working_visible:
            self.loading_animation = self.create_working_loader()
            self.status_container.add_child(self.loading_animation)
        self.ui.request_render()

    def _handle_message_start_event(self, event: Any) -> None:
        message = event.get("message") or {}
        if message.get("role") == "custom":
            self.add_message_to_chat(message)
            self.ui.request_render()
        elif message.get("role") == "user":
            self.add_message_to_chat(message)
            self.update_pending_messages_display()
            self.ui.request_render()
        elif message.get("role") == "assistant":
            self.streaming_component = AssistantMessageComponent(
                None,
                self.hide_thinking_block,
                self.get_markdown_theme_with_settings(),
                self.hidden_thinking_label,
                self.get_thinking_fold_state(cast("AssistantMessage", message)),
            )
            self.streaming_message = message
            self.chat_container.add_child(self.streaming_component)
            self.streaming_component.update_content(
                cast("AssistantMessage", self.streaming_message)
            )
            self.ui.request_render()

    def _handle_message_update_event(self, event: Any) -> None:
        message = event.get("message") or {}
        if self.streaming_component is None or message.get("role") != "assistant":
            return

        self.streaming_message = message
        self.streaming_component.update_content(
            cast("AssistantMessage", self.streaming_message)
        )

        for content in self.streaming_message.get("content") or []:
            if content.get("type") != "toolCall":
                continue
            if content["id"] not in self.pending_tools:
                component = ToolExecutionComponent(
                    content["name"],
                    content["id"],
                    get_tool_call_display_args(content),
                    self._tool_execution_options(),
                    self.get_registered_tool_definition(content["name"]),
                    self.ui,
                    self.session_manager.get_cwd(),
                )
                component.set_expanded(self.tool_output_expanded)
                self.chat_container.add_child(component)
                self.pending_tools[content["id"]] = component
            else:
                pending_component = self.pending_tools.get(content["id"])
                if pending_component is not None:
                    pending_component.update_args(get_tool_call_display_args(content))
        self.ui.request_render()

    def _handle_message_end_event(self, event: Any) -> None:
        message = event.get("message") or {}
        if self.streaming_component is not None and message.get("role") == "assistant":
            self.streaming_message = message
            error_message: str | None = None
            if self.streaming_message.get("stopReason") == "aborted":
                retry_attempt = self.session.retryAttempt
                error_message = (
                    f"Aborted after {retry_attempt} retry attempt{'s' if retry_attempt > 1 else ''}"
                    if retry_attempt > 0
                    else "Operation aborted"
                )
                self.streaming_message["errorMessage"] = error_message
            self.streaming_component.update_content(
                cast("AssistantMessage", self.streaming_message)
            )

            for content in self.streaming_message.get("content") or []:
                if content.get("type") == "toolCall":
                    component = self.pending_tools.get(content.get("id") or "")
                    if component is not None:
                        component.update_args(get_tool_call_display_args(content))

            if self.streaming_message.get("stopReason") in ("aborted", "error"):
                error_text = (
                    error_message
                    or self.streaming_message.get("errorMessage")
                    or "Error"
                )
                for component in self.pending_tools.values():
                    component.update_result(
                        {
                            "content": [{"type": "text", "text": error_text}],
                            "isError": True,
                        }
                    )
                self.pending_tools.clear()
            else:
                # Args are now complete - trigger diff computation for edit tools
                for component in self.pending_tools.values():
                    component.set_args_complete()
            self.streaming_component = None
            self.streaming_message = None
            self.footer.invalidate()
        self.ui.request_render()

    def _handle_tool_execution_start_event(self, event: Any) -> None:
        component = self.pending_tools.get(event.get("toolCallId") or "")
        if component is None:
            component = ToolExecutionComponent(
                event.get("toolName"),
                event.get("toolCallId"),
                event.get("args"),
                self._tool_execution_options(),
                self.get_registered_tool_definition(event.get("toolName")),
                self.ui,
                self.session_manager.get_cwd(),
            )
            component.set_expanded(self.tool_output_expanded)
            self.chat_container.add_child(component)
            self.pending_tools[event.get("toolCallId") or ""] = component
        else:
            event_args = event.get("args")
            if isinstance(event_args, dict) and event_args:
                component.update_args(event_args)
        component.mark_execution_started()
        self.ui.request_render()

    def _handle_tool_execution_update_event(self, event: Any) -> None:
        component = self.pending_tools.get(event.get("toolCallId") or "")
        if component is not None:
            component.update_result(
                {**event.get("partialResult", {}), "isError": False},
                True,
            )
            self.ui.request_render()

    def _handle_tool_execution_end_event(self, event: Any) -> None:
        component = self.pending_tools.get(event.get("toolCallId") or "")
        if component is not None:
            component.update_result(
                {**event.get("result", {}), "isError": event.get("isError")}
            )
            del self.pending_tools[event.get("toolCallId") or ""]
            self.ui.request_render()

    async def _handle_agent_end_event(self, event: Any) -> None:
        if self.settings_manager.get_show_terminal_progress():
            self.ui.terminal.set_progress(False)
        if self.loading_animation:
            self.loading_animation.stop()
            self.loading_animation = None
            self.status_container.clear()
        if self.streaming_component:
            self.chat_container.remove_child(self.streaming_component)
            self.streaming_component = None
            self.streaming_message = None
        self.pending_tools.clear()

        await self.check_shutdown_requested()

        self.ui.request_render()

    def _handle_compaction_start_event(self, event: Any) -> None:
        if self.settings_manager.get_show_terminal_progress():
            self.ui.terminal.set_progress(True)
        # Keep editor active; submissions are queued during compaction.
        self.auto_compaction_escape_handler = self.default_editor.on_escape
        self.default_editor.on_escape = lambda: self.session.abortCompaction()
        self.status_container.clear()
        cancel_hint = f"({key_text('app.interrupt')} to cancel)"
        label = (
            f"Compacting context... {cancel_hint}"
            if event.get("reason") == "manual"
            else f"{'Context overflow detected, ' if event.get('reason') == 'overflow' else ''}"
            f"Auto-compacting... {cancel_hint}"
        )
        self.auto_compaction_loader = Loader(
            self.ui,
            lambda spinner: theme.fg("accent", spinner),
            lambda text: theme.fg("muted", text),
            label,
        )
        self.status_container.add_child(self.auto_compaction_loader)
        self.ui.request_render()

    def _handle_compaction_end_event(self, event: Any) -> None:
        if self.settings_manager.get_show_terminal_progress():
            self.ui.terminal.set_progress(False)
        if self.auto_compaction_escape_handler:
            self.default_editor.on_escape = self.auto_compaction_escape_handler
            self.auto_compaction_escape_handler = None
        if self.auto_compaction_loader:
            self.auto_compaction_loader.stop()
            self.auto_compaction_loader = None
            self.status_container.clear()
        if event.get("aborted"):
            if event.get("reason") == "manual":
                self.show_error("Compaction cancelled")
            else:
                self.show_status("Auto-compaction cancelled")
        elif event.get("result"):
            self.chat_container.clear()
            self.rebuild_chat_from_messages()
            result = event["result"]
            self.add_message_to_chat(
                create_compaction_summary_message(
                    result["summary"], result["tokensBefore"], iso_now()
                )
            )
            self.footer.invalidate()
        elif event.get("errorMessage"):
            if event.get("reason") == "manual":
                self.show_error(event["errorMessage"])
            else:
                self.chat_container.add_child(Spacer(1))
                self.chat_container.add_child(
                    Text(theme.fg("error", event["errorMessage"]), 1, 0)
                )
        asyncio.ensure_future(
            self.flush_compaction_queue({"willRetry": event.get("willRetry")})
        )
        self.ui.request_render()

    def _handle_auto_retry_start_event(self, event: Any) -> None:
        # Set up escape to abort retry
        self.retry_escape_handler = self.default_editor.on_escape
        self.default_editor.on_escape = lambda: self.session.abortRetry()
        # Show retry indicator
        self.status_container.clear()
        if self.retry_countdown:
            self.retry_countdown.dispose()
        attempt = event.get("attempt")
        max_attempts = event.get("maxAttempts")
        delay_ms = event.get("delayMs") or 0

        def retry_message(seconds: int) -> str:
            return (
                f"Retrying ({attempt}/{max_attempts}) in {seconds}s... "
                f"({key_text('app.interrupt')} to cancel)"
            )

        self.retry_loader = Loader(
            self.ui,
            lambda spinner: theme.fg("warning", spinner),
            lambda text: theme.fg("muted", text),
            retry_message(math.ceil(delay_ms / 1000)),
        )

        def on_tick(seconds: int) -> None:
            if self.retry_loader:
                self.retry_loader.set_message(retry_message(seconds))

        def on_expire() -> None:
            self.retry_countdown = None

        self.retry_countdown = CountdownTimer(delay_ms, self.ui, on_tick, on_expire)
        self.status_container.add_child(self.retry_loader)
        self.ui.request_render()

    def _handle_auto_retry_end_event(self, event: Any) -> None:
        # Restore escape handler
        if self.retry_escape_handler:
            self.default_editor.on_escape = self.retry_escape_handler
            self.retry_escape_handler = None
        if self.retry_countdown:
            self.retry_countdown.dispose()
            self.retry_countdown = None
        # Stop loader
        if self.retry_loader:
            self.retry_loader.stop()
            self.retry_loader = None
            self.status_container.clear()
        # Show error only on final failure (success shows normal response)
        if not event.get("success"):
            self.show_error(
                f"Retry failed after {event.get('attempt')} attempts: "
                f"{event.get('finalError') or 'Unknown error'}"
            )
        self.ui.request_render()

    def get_user_message_text(self, message: Message) -> str:
        """Extract text content from a user message."""
        if message.get("role") != "user":
            return ""
        content = message.get("content")
        text_blocks = (
            [{"type": "text", "text": content}]
            if isinstance(content, str)
            else [c for c in content if c.get("type") == "text"]
        )
        return "".join(c.get("text") or "" for c in text_blocks)

    def show_status(self, message: str) -> None:
        """Show a status message in the chat.

        If multiple status messages are emitted back-to-back (without anything else being added to the chat),
        we update the previous status line instead of appending new ones to avoid log spam.
        """
        children = self.chat_container.children
        last = children[-1] if children else None
        second_last = children[-2] if len(children) > 1 else None

        if (
            last is not None
            and second_last is not None
            and last is self.last_status_text
            and second_last is self.last_status_spacer
        ):
            self.last_status_text.set_text(theme.fg("dim", message))
            self.ui.request_render()
            return

        spacer = Spacer(1)
        text = Text(theme.fg("dim", message), 1, 0)
        self.chat_container.add_child(spacer)
        self.chat_container.add_child(text)
        self.last_status_spacer = spacer
        self.last_status_text = text
        self.ui.request_render()

    def add_message_to_chat(
        self, message: Any, options: dict[str, Any] | None = None
    ) -> None:
        role = message.get("role")

        if role == "bashExecution":
            component = BashExecutionComponent(
                message["command"], self.ui, message.get("excludeFromContext", False)
            )
            if message.get("output"):
                component.append_output(message["output"])
            component.set_complete(
                message.get("exitCode"),
                message.get("cancelled"),
                {"truncated": True} if message.get("truncated") else None,
                message.get("fullOutputPath"),
            )
            self.chat_container.add_child(component)

        elif role == "custom":
            if message.get("display"):
                renderer = self.session.extensionRunner.get_message_renderer(
                    message.get("customType")
                )
                component = CustomMessageComponent(
                    message, renderer, self.get_markdown_theme_with_settings()
                )
                component.setExpanded(self.tool_output_expanded)
                self.chat_container.add_child(component)

        elif role == "compactionSummary":
            self.chat_container.add_child(Spacer(1))
            component = CompactionSummaryMessageComponent(
                message, self.get_markdown_theme_with_settings()
            )
            component.setExpanded(self.tool_output_expanded)
            self.chat_container.add_child(component)

        elif role == "branchSummary":
            self.chat_container.add_child(Spacer(1))
            component = BranchSummaryMessageComponent(
                message, self.get_markdown_theme_with_settings()
            )
            component.setExpanded(self.tool_output_expanded)
            self.chat_container.add_child(component)

        elif role == "user":
            text_content = self.get_user_message_text(message)
            if text_content:
                if self.chat_container.children:
                    self.chat_container.add_child(Spacer(1))
                skill_block = parse_skill_block(text_content)
                if skill_block:
                    # Render skill block (collapsible)
                    component = SkillInvocationMessageComponent(
                        skill_block, self.get_markdown_theme_with_settings()
                    )
                    component.setExpanded(self.tool_output_expanded)
                    self.chat_container.add_child(component)
                    # Render user message separately if present
                    user_message = skill_block.get("userMessage")
                    if user_message:
                        self.chat_container.add_child(Spacer(1))
                        user_component = UserMessageComponent(
                            user_message,
                            self.get_markdown_theme_with_settings(),
                        )
                        self.chat_container.add_child(user_component)
                else:
                    user_component = UserMessageComponent(
                        text_content, self.get_markdown_theme_with_settings()
                    )
                    self.chat_container.add_child(user_component)
                if options is not None and options.get("populateHistory"):
                    self._add_to_history(text_content)

        elif role == "assistant":
            assistant_component = AssistantMessageComponent(
                message,
                self.hide_thinking_block,
                self.get_markdown_theme_with_settings(),
                self.hidden_thinking_label,
                self.get_thinking_fold_state(message),
            )
            self.chat_container.add_child(assistant_component)

        elif role == "toolResult":
            # Tool results are rendered inline with tool calls, handled separately
            pass

    def render_session_context(
        self,
        session_context: Any,
        options: dict[str, Any] | None = None,
    ) -> None:
        """Render session context to chat. Used for initial load and rebuild after compaction."""
        options = options or {}
        self.pending_tools.clear()
        rendered_pending_tools: dict[str, ToolExecutionComponent] = {}

        if options.get("updateFooter"):
            self.footer.invalidate()
            self.update_editor_border_color()

        for message in session_context["messages"]:
            # Assistant messages need special handling for tool calls
            if message.get("role") == "assistant":
                self.add_message_to_chat(message)
                # Render tool call components
                for content in message.get("content") or []:
                    if content.get("type") == "toolCall":
                        component = ToolExecutionComponent(
                            content["name"],
                            content["id"],
                            get_tool_call_display_args(content),
                            self._tool_execution_options(),
                            self.get_registered_tool_definition(content["name"]),
                            self.ui,
                            self.session_manager.get_cwd(),
                        )
                        component.set_expanded(self.tool_output_expanded)
                        self.chat_container.add_child(component)

                        if message.get("stopReason") in ("aborted", "error"):
                            if message.get("stopReason") == "aborted":
                                retry_attempt = self.session.retryAttempt
                                error_message = (
                                    f"Aborted after {retry_attempt} retry attempt{'s' if retry_attempt > 1 else ''}"
                                    if retry_attempt > 0
                                    else "Operation aborted"
                                )
                            else:
                                error_message = message.get("errorMessage") or "Error"
                            component.update_result(
                                {
                                    "content": [
                                        {"type": "text", "text": error_message}
                                    ],
                                    "isError": True,
                                }
                            )
                        else:
                            rendered_pending_tools[content["id"]] = component
            elif message.get("role") == "toolResult":
                # Match tool results to pending tool components
                component = rendered_pending_tools.get(message.get("toolCallId"))
                if component is not None:
                    component.update_result(message)
                    del rendered_pending_tools[message.get("toolCallId")]
            else:
                # All other messages use standard rendering
                self.add_message_to_chat(message, options)

        for tool_call_id, component in rendered_pending_tools.items():
            self.pending_tools[tool_call_id] = component
        self.ui.request_render()

    def render_initial_messages(self) -> None:
        # Get aligned messages and entries from session context
        context = self.session_manager.build_session_context()
        self.render_session_context(
            context, {"updateFooter": True, "populateHistory": True}
        )
        self.render_project_trust_warning_if_needed()

        # Show compaction info if session was compacted
        all_entries = self.session_manager.get_entries()
        compaction_count = len(
            [e for e in all_entries if e.get("type") == "compaction"]
        )
        if compaction_count > 0:
            times = "1 time" if compaction_count == 1 else f"{compaction_count} times"
            self.show_status(f"Session compacted {times}")

    def render_project_trust_warning_if_needed(self) -> None:
        if (
            self.settings_manager.is_project_trusted()
            or not has_trust_requiring_project_resources(self.session_manager.get_cwd())
        ):
            return

        if self.chat_container.children:
            self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            Text(
                theme.fg(
                    "warning",
                    f"This project is not trusted. Project {CONFIG_DIR_NAME} resources and packages are ignored. "
                    "Use /trust to save a trust decision, then restart seed.",
                ),
                1,
                0,
            )
        )

    async def get_user_input(self) -> str | None:
        """等待下一次用户输入；停机关闭时返回 None。"""
        # Shutdown resolves the pending future with None; report it as "no input".
        if self.is_shutting_down:
            return None
        if self.pending_user_inputs:
            return self.pending_user_inputs.pop(0)

        loop = asyncio.get_running_loop()
        future: asyncio.Future[str | None] = loop.create_future()

        def callback(text: str | None) -> None:
            self.on_input_callback = None
            if not future.done():
                future.set_result(text)

        self.on_input_callback = callback
        return await future

    def rebuild_chat_from_messages(self) -> None:
        self.chat_container.clear()
        context = self.session_manager.build_session_context()
        self.render_session_context(context)

    def clear_editor(self) -> None:
        self.editor.set_text("")
        self.ui.request_render()

    def handle_ctrl_c(self) -> None:
        now = time.time() * 1000
        if now - self.last_sigint_time < 500:
            asyncio.ensure_future(self.shutdown())
        else:
            self.clear_editor()
            self.last_sigint_time = now

    def handle_ctrl_d(self) -> None:
        # Only called when editor is empty (enforced by CustomEditor)
        asyncio.ensure_future(self.shutdown())

    async def shutdown(self, options: dict[str, Any] | None = None) -> None:
        """Gracefully shutdown the agent.

        Stops the TUI before emitting shutdown events so extension UI cleanup cannot
        repaint the final frame while the process is exiting.
        """
        if self.is_shutting_down:
            return
        self.is_shutting_down = True

        if options is not None and options.get("fromSignal"):
            # Signal-triggered shutdown (SIGTERM/SIGHUP). Emit extension cleanup
            # (session_shutdown) BEFORE touching the terminal.
            await self.runtime_host.dispose()
            self.theme_controller.disable_auto_sync()
            await self.ui.terminal.drain_input(1000)
            self.stop()
            self._wake_input_loop()
            return

        # Interactive quit (Ctrl+D, Ctrl+C, /quit, extension shutdown()). Stop the
        # TUI before emitting shutdown events so extension UI cleanup cannot repaint
        # the final frame while the process is exiting.
        self.theme_controller.disable_auto_sync()
        await self.ui.terminal.drain_input(1000)

        self.stop()
        await self.runtime_host.dispose()

        resume_command = format_resume_command(self.session_manager)
        if resume_command:
            sys.stdout.write(
                f"{chalk.dim('To resume this session:')} {resume_command}\n"
            )

        # End ``run`` normally: raising SystemExit from a fire-and-forget shutdown
        # task printed "Task exception was never retrieved" on Ctrl+C / Ctrl+D.
        self._wake_input_loop()

    def _wake_input_loop(self) -> None:
        """Resolve the pending ``getUserInput`` future so ``run`` can return."""
        callback = self.on_input_callback
        if callback is not None:
            callback(None)

    def emergency_terminal_exit(self) -> Never:
        self.is_shutting_down = True
        self.unregister_signal_handlers()
        kill_tracked_detached_children()
        # The terminal is gone. Do not run normal shutdown because TUI and
        # extension cleanup can write restore sequences and re-trigger EIO.
        raise SystemExit(129)

    def uncaught_crash(
        self, error: BaseException, traceback_obj: TracebackType | None = None
    ) -> Never:
        """Last-resort handler for uncaught exceptions.

        The TUI puts stdin into raw mode and hides the cursor; without this handler,
        an uncaught throw from anywhere tears down the process while leaving the
        terminal in raw mode with no cursor.
        """
        if self.is_shutting_down:
            raise SystemExit(1)
        self.is_shutting_down = True
        with suppress(Exception):  # 退出清理阶段忽略错误
            self.unregister_signal_handlers()
        with suppress(Exception):  # 退出清理阶段忽略错误
            kill_tracked_detached_children()
        with suppress(Exception):  # 退出清理阶段忽略错误
            self.ui.stop()
        print("seed exiting due to uncaughtException:", file=sys.stderr)
        print(
            "".join(traceback.format_exception(type(error), error, traceback_obj)),
            file=sys.stderr,
        )
        raise SystemExit(1)

    async def check_shutdown_requested(self) -> None:
        """Check if shutdown was requested and perform shutdown if so."""
        if not self.shutdown_requested:
            return
        await self.shutdown()

    def register_signal_handlers(self) -> None:
        self.unregister_signal_handlers()

        signals = [signal_module.SIGTERM]
        if sys.platform != "win32":
            signals.append(signal_module.SIGHUP)

        loop = self._signal_loop()
        if loop is None:
            return
        for sig in signals:

            def handler(*_args: Any, _sig: Any = sig) -> None:
                # SIGHUP no longer hard-exits: graceful shutdown emits session_shutdown
                # first, then attempts terminal restore.
                kill_tracked_detached_children()
                asyncio.ensure_future(self.shutdown({"fromSignal": True}))

            try:
                loop.add_signal_handler(sig, handler)
            except NotImplementedError, RuntimeError, AttributeError:
                try:
                    signal_module.signal(sig, lambda *_args, _h=handler: _h())
                except OSError, ValueError:
                    continue
            self.signal_cleanup_handlers.append(
                lambda _sig=sig: self._remove_signal_handler(loop, _sig)
            )

        # Restore the terminal before the process dies on any uncaught throw.
        def uncaught_exception_handler(
            exc_type: type[BaseException], error: BaseException, exc_traceback: Any
        ) -> None:
            self.uncaught_crash(error, exc_traceback)

        previous_excepthook = sys.excepthook

        def restore_excepthook() -> None:
            sys.excepthook = previous_excepthook

        self._previous_excepthook = previous_excepthook
        self.signal_cleanup_handlers.append(restore_excepthook)
        sys.excepthook = uncaught_exception_handler

    def _signal_loop(self) -> asyncio.AbstractEventLoop | None:
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return None

    def _remove_signal_handler(
        self, loop: asyncio.AbstractEventLoop | None, sig: int
    ) -> None:
        if loop is not None:
            try:
                loop.remove_signal_handler(sig)
            except NotImplementedError, RuntimeError:
                pass
            else:
                return
        with suppress(OSError, ValueError):
            signal_module.signal(sig, signal_module.SIG_DFL)

    def unregister_signal_handlers(self) -> None:
        for cleanup in self.signal_cleanup_handlers:
            cleanup()
        self.signal_cleanup_handlers = []
        previous_excepthook = getattr(self, "_previous_excepthook", None)
        if previous_excepthook is not None:
            sys.excepthook = previous_excepthook
            self._previous_excepthook = None

    def handle_ctrl_z(self) -> None:
        if sys.platform == "win32":
            self.show_status("Suspend to background is not supported on Windows")
            return

        # Ignore SIGINT while suspended so Ctrl+C in the terminal does not
        # kill the backgrounded process. The handler is removed on resume.

        def ignore_sigint(*_args: Any) -> None:
            return None

        previous_sigint = signal_module.getsignal(signal_module.SIGINT)
        signal_module.signal(signal_module.SIGINT, ignore_sigint)

        def on_resume(*_args: Any) -> None:
            signal_module.signal(signal_module.SIGINT, previous_sigint)
            self.ui.start()
            self.ui.request_render(True)

        previous_cont = signal_module.getsignal(signal_module.SIGCONT)
        signal_module.signal(signal_module.SIGCONT, on_resume)

        try:
            # Stop the TUI (restore terminal to normal mode)
            self.ui.stop()

            # Send SIGTSTP to process group (pid=0 means all processes in group)
            os.kill(0, signal_module.SIGTSTP)
        except Exception:
            signal_module.signal(signal_module.SIGINT, previous_sigint)
            signal_module.signal(signal_module.SIGCONT, previous_cont)
            raise

    async def handle_follow_up(self) -> None:
        text = self._get_expanded_editor_text().strip()
        if not text:
            return

        # Queue input during compaction (extension commands execute immediately)
        if self.session.isCompacting:
            if self.is_extension_command(text):
                self._add_to_history(text)
                self.editor.set_text("")
                await self.session.prompt(text)
            else:
                self.queue_compaction_message(text, "followUp")
            return

        # Alt+Enter queues a follow-up message (waits until agent finishes)
        # This handles extension commands (execute immediately), prompt template expansion, and queueing
        if self.session.isStreaming:
            self._add_to_history(text)
            self.editor.set_text("")
            await self.session.prompt(text, {"streamingBehavior": "followUp"})
            self.update_pending_messages_display()
            self.ui.request_render()
        # If not streaming, Alt+Enter acts like regular Enter (trigger onSubmit)
        elif self.editor.on_submit:
            self.editor.set_text("")
            self.editor.on_submit(text)

    def _get_expanded_editor_text(self) -> str:
        get_expanded_text = getattr(self.editor, "get_expanded_text", None)
        if get_expanded_text is not None:
            expanded = get_expanded_text()
            if expanded is not None:
                return expanded
        return self.editor.get_text()

    def handle_dequeue(self) -> None:
        restored = self.restore_queued_messages_to_editor()
        if restored == 0:
            self.show_status("No queued messages to restore")
        else:
            self.show_status(
                f"Restored {restored} queued message{'s' if restored > 1 else ''} to editor"
            )

    def update_editor_border_color(self) -> None:
        if self.is_bash_mode:
            self.editor.border_color = theme.get_bash_mode_border_color()
        else:
            level = self.session.thinking_level or "off"
            self.editor.border_color = theme.get_thinking_border_color(level)
        self.ui.request_render()

    def cycle_thinking_level(self) -> None:
        new_level = self.session.cycleThinkingLevel()
        if new_level is None:
            self.show_status("Current model does not support thinking")
        else:
            self.footer.invalidate()
            self.update_editor_border_color()
            self.show_status(f"Thinking level: {new_level}")

    async def cycle_model(self, direction: Literal["forward", "backward"]) -> None:
        try:
            result = await self.session.cycleModel(direction)
            if result is None:
                msg = (
                    "Only one model in scope"
                    if self.session.scopedModels
                    else "Only one model available"
                )
                self.show_status(msg)
            else:
                self.footer.invalidate()
                self.update_editor_border_color()
                model = result["model"]
                thinking_str = (
                    f" (thinking: {result['thinkingLevel']})"
                    if getattr(model, "reasoning", False)
                    and result.get("thinkingLevel") != "off"
                    else ""
                )
                self.show_status(
                    f"Switched to {model['name'] or model['id']}{thinking_str}"
                )
                asyncio.ensure_future(
                    self.maybe_warn_about_anthropic_subscription_auth(model)
                )
        except Exception as error:  # noqa: BLE001
            self.show_error(str(error))

    def toggle_tool_output_expansion(self) -> None:
        self.set_tools_expanded(not self.tool_output_expanded)

    def get_thinking_fold_state(self, message: AssistantMessage) -> dict[int, bool]:
        """Return the persistent fold state for one assistant message."""
        key = (id(message), message.get("timestamp"))
        return self.thinking_fold_state.setdefault(key, {})

    def set_tools_expanded(self, expanded: bool) -> None:
        self.tool_output_expanded = expanded
        active_header = (
            self.custom_header
            if self.custom_header is not None
            else self.built_in_header
        )
        if is_expandable(active_header):
            active_header.setExpanded(expanded)
        for child in self.chat_container.children:
            if is_expandable(child):
                child.setExpanded(expanded)
        self.ui.request_render()

    def toggle_thinking_block_visibility(self) -> None:
        self.hide_thinking_block = not self.hide_thinking_block
        self.settings_manager.set_hide_thinking_block(self.hide_thinking_block)
        self.thinking_fold_state.clear()

        # Rebuild chat from session messages
        self.chat_container.clear()
        self.rebuild_chat_from_messages()

        # If streaming, re-add the streaming component with updated visibility and re-render
        if self.streaming_component and self.streaming_message:
            self.streaming_component.set_hide_thinking_block(self.hide_thinking_block)
            self.streaming_component.update_content(self.streaming_message)
            self.chat_container.add_child(self.streaming_component)

        self.show_status(
            f"Thinking blocks: {'hidden' if self.hide_thinking_block else 'visible'}"
        )

    async def open_external_editor(self) -> None:
        # Determine editor (respect $VISUAL, then $EDITOR)
        editor_cmd = os.environ.get("VISUAL") or os.environ.get("EDITOR")
        if not editor_cmd:
            self.show_warning(
                "No editor configured. Set $VISUAL or $EDITOR environment variable."
            )
            return

        current_text = self._get_expanded_editor_text()
        tmp_file = os.path.join(
            tempfile.gettempdir(), f"seed-editor-{int(time.time() * 1000)}.seed.md"
        )

        try:
            # Write current content to temp file
            await asyncio.to_thread(
                Path(tmp_file).write_text, current_text, encoding="utf-8"
            )

            # Stop TUI to release terminal
            self.ui.stop()

            # Split by space to support editor arguments (e.g., "code --wait")
            parts = editor_cmd.split(" ")
            editor = parts[0]
            editor_args = parts[1:]

            sys.stdout.write(
                f"Launching external editor: {editor_cmd}\nPi will resume when the editor exits.\n"
            )

            status: int | None
            try:
                proc = await asyncio.create_subprocess_exec(
                    editor,
                    *editor_args,
                    tmp_file,
                    stdin=None,
                    stdout=None,
                    stderr=None,
                )
                status = await proc.wait()
            except OSError:
                status = None

            # On successful exit (status 0), replace editor content
            if status == 0:
                new_content = await asyncio.to_thread(
                    Path(tmp_file).read_text, encoding="utf-8"
                )
                self.editor.set_text(re.sub(r"\n$", "", new_content))
            # On non-zero exit, keep original text (no action needed)
        finally:
            with suppress(OSError):
                os.unlink(tmp_file)

            # Restart TUI
            self.ui.start()
            # Force full re-render since external editor uses alternate screen
            self.ui.request_render(True)

    # =========================================================================
    # UI helpers
    # =========================================================================

    def show_error(self, error_message: str) -> None:
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            Text(theme.fg("error", f"Error: {error_message}"), 1, 0)
        )
        self.ui.request_render()

    def show_warning(self, warning_message: str) -> None:
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            Text(theme.fg("warning", f"Warning: {warning_message}"), 1, 0)
        )
        self.ui.request_render()

    def show_new_version_notification(self, release: LatestRelease) -> None:
        action = theme.fg("accent", f"{APP_NAME} update")
        update_instruction = (
            theme.fg("muted", f"New version {release['version']} is available. Run ")
            + action
        )
        release_url = (
            release.get("url") or "https://github.com/lalavender/seed/releases"
        )
        release_link = (
            hyperlink(theme.fg("accent", release_url), release_url)
            if get_capabilities().hyperlinks
            else theme.fg("accent", release_url)
        )
        changelog_line = theme.fg("muted", "Release: ") + release_link
        note = (release.get("note") or "").strip()

        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            DynamicBorder(lambda text: theme.fg("warning", text))
        )
        self.chat_container.add_child(
            Text(
                f"{theme.bold(theme.fg('warning', 'Update Available'))}\n{update_instruction}",
                1,
                0,
            )
        )
        if note:
            self.chat_container.add_child(Spacer(1))
            self.chat_container.add_child(
                Markdown(
                    note,
                    1,
                    0,
                    self.get_markdown_theme_with_settings(),
                    DefaultTextStyle(color=lambda text: theme.fg("muted", text)),
                )
            )
            self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(Text(changelog_line, 1, 0))
        self.chat_container.add_child(
            DynamicBorder(lambda text: theme.fg("warning", text))
        )
        self.ui.request_render()

    def show_package_update_notification(self, packages: list[str]) -> None:
        action = theme.fg("accent", f"{APP_NAME} update --extensions")
        update_instruction = (
            theme.fg("muted", "Package updates are available. Run ") + action
        )
        package_lines = "\n".join(f"- {pkg}" for pkg in packages)

        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            DynamicBorder(lambda text: theme.fg("warning", text))
        )
        self.chat_container.add_child(
            Text(
                f"{theme.bold(theme.fg('warning', 'Package Updates Available'))}\n{update_instruction}\n"
                f"{theme.fg('muted', 'Packages:')}\n{package_lines}",
                1,
                0,
            )
        )
        self.chat_container.add_child(
            DynamicBorder(lambda text: theme.fg("warning", text))
        )
        self.ui.request_render()

    def get_all_queued_messages(self) -> dict[str, Any]:
        """Get all queued messages (read-only). Combines session queue and compaction queue."""
        return {
            "steering": [
                *self.session.getSteeringMessages(),
                *[
                    msg["text"]
                    for msg in self.compaction_queued_messages
                    if msg["mode"] == "steer"
                ],
            ],
            "followUp": [
                *self.session.getFollowUpMessages(),
                *[
                    msg["text"]
                    for msg in self.compaction_queued_messages
                    if msg["mode"] == "followUp"
                ],
            ],
        }

    def clear_all_queues(self) -> dict[str, Any]:
        """Clear all queued messages and return their contents.

        Clears both session queue and compaction queue.
        """
        cleared = self.session.clearQueue()
        compaction_steering = [
            msg["text"]
            for msg in self.compaction_queued_messages
            if msg["mode"] == "steer"
        ]
        compaction_follow_up = [
            msg["text"]
            for msg in self.compaction_queued_messages
            if msg["mode"] == "followUp"
        ]
        self.compaction_queued_messages = []
        return {
            "steering": [*cleared["steering"], *compaction_steering],
            "followUp": [*cleared["followUp"], *compaction_follow_up],
        }

    def update_pending_messages_display(self) -> None:
        self.pending_messages_container.clear()
        # 恢复尚未搬到 chat 的 bash 执行块；clear() 不应把它们一并移除。
        for component in self.pending_bash_components:
            self.pending_messages_container.add_child(component)
        queued = self.get_all_queued_messages()
        if queued["steering"] or queued["followUp"]:
            self.pending_messages_container.add_child(Spacer(1))
            for message in queued["steering"]:
                text = theme.fg("dim", f"Steering: {message}")
                self.pending_messages_container.add_child(TruncatedText(text, 1, 0))
            for message in queued["followUp"]:
                text = theme.fg("dim", f"Follow-up: {message}")
                self.pending_messages_container.add_child(TruncatedText(text, 1, 0))
            dequeue_hint = self.get_app_key_display("app.message.dequeue")
            hint_text = theme.fg("dim", f"↳ {dequeue_hint} to edit all queued messages")
            self.pending_messages_container.add_child(TruncatedText(hint_text, 1, 0))

    def restore_queued_messages_to_editor(
        self, options: dict[str, Any] | None = None
    ) -> int:
        options = options or {}
        cleared = self.clear_all_queues()
        all_queued = [*cleared["steering"], *cleared["followUp"]]
        if not all_queued:
            self.update_pending_messages_display()
            if options.get("abort"):
                self.agent.abort()
            return 0
        queued_text = "\n\n".join(all_queued)
        current_text = options.get("currentText")
        if current_text is None:
            current_text = self.editor.get_text()
        combined_text = "\n\n".join(
            [t for t in (queued_text, current_text) if t.strip()]
        )
        self.editor.set_text(combined_text)
        self.update_pending_messages_display()
        if options.get("abort"):
            self.agent.abort()
        return len(all_queued)

    def queue_compaction_message(
        self, text: str, mode: Literal["steer", "followUp"]
    ) -> None:
        self.compaction_queued_messages.append({"text": text, "mode": mode})
        self._add_to_history(text)
        self.editor.set_text("")
        self.update_pending_messages_display()
        self.show_status("Queued message for after compaction")

    def is_extension_command(self, text: str) -> bool:
        if not text.startswith("/"):
            return False

        extension_runner = self.session.extensionRunner

        space_index = text.find(" ")
        command_name = text[1:] if space_index == -1 else text[1:space_index]
        return extension_runner.get_command(command_name) is not None

    async def flush_compaction_queue(
        self, options: dict[str, Any] | None = None
    ) -> None:
        options = options or {}
        if not self.compaction_queued_messages:
            return

        queued_messages = list(self.compaction_queued_messages)
        self.compaction_queued_messages = []
        self.update_pending_messages_display()

        def restore_queue(error: Any) -> None:
            self.session.clearQueue()
            self.compaction_queued_messages = queued_messages
            self.update_pending_messages_display()
            suffix = "s" if len(queued_messages) > 1 else ""
            self.show_error(f"Failed to send queued message{suffix}: {error}")

        try:
            if options.get("willRetry"):
                # When retry is pending, queue messages for the retry turn
                for message in queued_messages:
                    if self.is_extension_command(message["text"]):
                        await self.session.prompt(message["text"])
                    elif message["mode"] == "followUp":
                        await self.session.followUp(message["text"])
                    else:
                        await self.session.steer(message["text"])
                self.update_pending_messages_display()
                return

            # Find first non-extension-command message to use as prompt
            first_prompt_index = next(
                (
                    index
                    for index, message in enumerate(queued_messages)
                    if not self.is_extension_command(message["text"])
                ),
                -1,
            )
            if first_prompt_index == -1:
                # All extension commands - execute them all
                for message in queued_messages:
                    await self.session.prompt(message["text"])
                return

            # Execute any extension commands before the first prompt
            pre_commands = queued_messages[:first_prompt_index]
            first_prompt = queued_messages[first_prompt_index]
            rest = queued_messages[first_prompt_index + 1 :]

            for message in pre_commands:
                await self.session.prompt(message["text"])

            # Send first prompt (starts streaming)
            async def send_first_prompt() -> None:
                try:
                    await self.session.prompt(first_prompt["text"])
                except Exception as error:  # noqa: BLE001
                    restore_queue(error)

            prompt_task = asyncio.ensure_future(send_first_prompt())

            # Queue remaining messages
            for message in rest:
                if self.is_extension_command(message["text"]):
                    await self.session.prompt(message["text"])
                elif message["mode"] == "followUp":
                    await self.session.followUp(message["text"])
                else:
                    await self.session.steer(message["text"])
            self.update_pending_messages_display()
            del prompt_task
        except Exception as error:  # noqa: BLE001
            restore_queue(error)

    def flush_pending_bash_components(self) -> None:
        """Move pending bash components from pending area to chat."""
        for component in self.pending_bash_components:
            self.pending_messages_container.remove_child(component)
            self.chat_container.add_child(component)
        self.pending_bash_components = []

    # =========================================================================
    # Selectors
    # =========================================================================

    def show_selector(
        self, create: Callable[[Callable[[], None]], dict[str, Any]]
    ) -> None:
        """Shows a selector component in place of the editor.

        :param create: Factory that receives a ``done`` callback and returns the
            component and focus target.
        """

        def done() -> None:
            self.editor_container.clear()
            self.editor_container.add_child(self.editor)
            self.ui.set_focus(self.editor)

        result = create(done)
        self.editor_container.clear()
        self.editor_container.add_child(result["component"])
        self.ui.set_focus(result["focus"])
        self.ui.request_render()

    def show_settings_selector(self) -> None:
        def create(done: Callable[[], None]) -> dict[str, Any]:
            selector = SettingsSelectorComponent(
                {
                    "autoCompact": self.session.autoCompactionEnabled,
                    "showImages": self.settings_manager.get_show_images(),
                    "imageWidthCells": self.settings_manager.get_image_width_cells(),
                    "autoResizeImages": self.settings_manager.get_image_auto_resize(),
                    "blockImages": self.settings_manager.get_block_images(),
                    "enableSkillCommands": self.settings_manager.get_enable_skill_commands(),
                    "steeringMode": cast("Any", self.session.steeringMode),
                    "followUpMode": cast("Any", self.session.followUpMode),
                    "transport": cast("Any", self.settings_manager.get_transport()),
                    "httpIdleTimeoutMs": self.settings_manager.get_http_idle_timeout_ms(),
                    "thinkingLevel": self.session.thinking_level,
                    "availableThinkingLevels": self.session.getAvailableThinkingLevels(),
                    "currentTheme": self.settings_manager.get_theme_setting() or "dark",
                    "terminalTheme": self.theme_controller.get_terminal_theme(),
                    "availableThemes": get_available_themes(),
                    "hideThinkingBlock": self.hide_thinking_block,
                    "collapseChangelog": self.settings_manager.get_collapse_changelog(),
                    "enableInstallTelemetry": self.settings_manager.get_enable_install_telemetry(),
                    "doubleEscapeAction": self.settings_manager.get_double_escape_action(),
                    "treeFilterMode": cast(
                        "Any", self.settings_manager.get_tree_filter_mode()
                    ),
                    "showHardwareCursor": self.settings_manager.get_show_hardware_cursor(),
                    "defaultProjectTrust": self.settings_manager.get_default_project_trust(),
                    "editorPaddingX": self.settings_manager.get_editor_padding_x(),
                    "autocompleteMaxVisible": self.settings_manager.get_autocomplete_max_visible(),
                    "quietStartup": self.settings_manager.get_quiet_startup(),
                    "clearOnShrink": self.settings_manager.get_clear_on_shrink(),
                    "showTerminalProgress": self.settings_manager.get_show_terminal_progress(),
                    "warnings": self.settings_manager.get_warnings(),
                },
                {  # type: ignore[reportArgumentType] - 回调返回元组仅用于串联副作用
                    "onAutoCompactChange": lambda enabled: (
                        self.session.setAutoCompactionEnabled(enabled),
                        self.footer.set_auto_compact_enabled(enabled),
                    ),
                    "onShowImagesChange": lambda enabled: (
                        self.settings_manager.set_show_images(enabled),
                        [
                            child.set_show_images(enabled)
                            for child in self.chat_container.children
                            if isinstance(child, ToolExecutionComponent)
                        ],
                    ),
                    "onImageWidthCellsChange": lambda width: (
                        self.settings_manager.set_image_width_cells(width),
                        [
                            child.set_image_width_cells(width)
                            for child in self.chat_container.children
                            if isinstance(child, ToolExecutionComponent)
                        ],
                    ),
                    "onAutoResizeImagesChange": lambda enabled: (
                        self.settings_manager.set_image_auto_resize(enabled)
                    ),
                    "onBlockImagesChange": lambda blocked: (
                        self.settings_manager.set_block_images(blocked)
                    ),
                    "onEnableSkillCommandsChange": lambda enabled: (
                        self.settings_manager.set_enable_skill_commands(enabled),
                        self.setup_autocomplete_provider(),
                    ),
                    "onSteeringModeChange": lambda mode: self.session.setSteeringMode(
                        mode
                    ),
                    "onFollowUpModeChange": lambda mode: self.session.setFollowUpMode(
                        mode
                    ),
                    "onTransportChange": lambda transport: (
                        self.settings_manager.set_transport(transport),
                        setattr(self.session.agent, "transport", transport),
                    ),
                    "onHttpIdleTimeoutMsChange": lambda timeout_ms: (
                        self.settings_manager.set_http_idle_timeout_ms(timeout_ms),
                        self.show_status(
                            f"HTTP idle timeout: {format_http_idle_timeout_ms(timeout_ms)}"
                        ),
                    ),
                    "onThinkingLevelChange": lambda level: (
                        self.session.setThinkingLevel(level),
                        self.footer.invalidate(),
                        self.update_editor_border_color(),
                    ),
                    "onThemeChange": lambda theme_setting: (
                        self.settings_manager.set_theme(theme_setting),
                        asyncio.ensure_future(
                            self.theme_controller.apply_from_settings()
                        ),
                    ),
                    "on_theme_preview": lambda theme_name: (
                        self.theme_controller.preview(theme_name)
                    ),
                    "onHideThinkingBlockChange": lambda hidden: (
                        setattr(self, "hide_thinking_block", hidden),
                        self.settings_manager.set_hide_thinking_block(hidden),
                        [
                            child.set_hide_thinking_block(hidden)
                            for child in self.chat_container.children
                            if isinstance(child, AssistantMessageComponent)
                        ],
                        self.chat_container.clear(),
                        self.rebuild_chat_from_messages(),
                    ),
                    "onCollapseChangelogChange": lambda collapsed: (
                        self.settings_manager.set_collapse_changelog(collapsed)
                    ),
                    "onEnableInstallTelemetryChange": lambda enabled: (
                        self.settings_manager.set_enable_install_telemetry(enabled)
                    ),
                    "onQuietStartupChange": lambda enabled: (
                        self.settings_manager.set_quiet_startup(enabled)
                    ),
                    "onDefaultProjectTrustChange": lambda default_project_trust: (
                        self.settings_manager.set_default_project_trust(
                            default_project_trust
                        )
                    ),
                    "onDoubleEscapeActionChange": lambda action: (
                        self.settings_manager.set_double_escape_action(action)
                    ),
                    "onTreeFilterModeChange": lambda mode: (
                        self.settings_manager.set_tree_filter_mode(mode)
                    ),
                    "onShowHardwareCursorChange": lambda enabled: (
                        self.settings_manager.set_show_hardware_cursor(enabled),
                        self.ui.set_show_hardware_cursor(enabled),
                    ),
                    "onEditorPaddingXChange": lambda padding: (
                        self.settings_manager.set_editor_padding_x(padding),
                        self.default_editor.set_padding_x(padding),
                        self.editor.set_padding_x(padding)
                        if self.editor is not self.default_editor
                        and getattr(self.editor, "set_padding_x", None) is not None
                        else None,
                    ),
                    "onAutocompleteMaxVisibleChange": lambda max_visible: (
                        self.settings_manager.set_autocomplete_max_visible(max_visible),
                        self.default_editor.set_autocomplete_max_visible(max_visible),
                        self.editor.set_autocomplete_max_visible(max_visible)
                        if self.editor is not self.default_editor
                        and getattr(self.editor, "set_autocomplete_max_visible", None)
                        is not None
                        else None,
                    ),
                    "onClearOnShrinkChange": lambda enabled: (
                        self.settings_manager.set_clear_on_shrink(enabled),
                        self.ui.set_clear_on_shrink(enabled),
                    ),
                    "onShowTerminalProgressChange": lambda enabled: (
                        self.settings_manager.set_show_terminal_progress(enabled)
                    ),
                    "onWarningsChange": lambda warnings: (
                        self.settings_manager.set_warnings(warnings)
                    ),
                    "onCancel": lambda: (done(), self.ui.request_render()),
                },
            )
            return {"component": selector, "focus": selector.get_settings_list()}

        self.show_selector(create)

    async def handle_model_command(self, search_term: str | None = None) -> None:
        if not search_term:
            self.show_model_selector()
            return

        model = await self.find_exact_model_match(search_term)
        if model is not None:
            try:
                await self.session.setModel(model)
                self.footer.invalidate()
                self.update_editor_border_color()
                self.show_status(f"Model: {model['id']}")
                asyncio.ensure_future(
                    self.maybe_warn_about_anthropic_subscription_auth(model)
                )
                self.check_daxnuts_easter_egg(model)
            except Exception as error:  # noqa: BLE001
                self.show_error(str(error))
            return

        self.show_model_selector(search_term)

    async def find_exact_model_match(self, search_term: str) -> Any:
        models = await self.get_model_candidates()
        return find_exact_model_reference_match(search_term, models)

    async def get_model_candidates(self) -> list[Any]:
        if self.session.scopedModels:
            return [scoped["model"] for scoped in self.session.scopedModels]

        self.session.modelRegistry.refresh()
        try:
            return await self.session.modelRegistry.get_available()
        except Exception:  # noqa: BLE001
            return []

    async def update_available_provider_count(self) -> None:
        """Update the footer's available provider count from current model candidates."""
        models = await self.get_model_candidates()
        unique_providers = {model["provider"] for model in models}
        self.footer_data_provider.set_available_provider_count(len(unique_providers))

    async def maybe_warn_about_anthropic_subscription_auth(
        self, model: Any = None
    ) -> None:
        if model is None:
            model = self.session.model
        if (self.settings_manager.get_warnings() or {}).get(
            "anthropicExtraUsage"
        ) is False:
            return
        if self.anthropic_subscription_warning_shown:
            return
        if not model or model["provider"] != "anthropic":
            return

        stored_credential = self.session.modelRegistry.auth_storage.get("anthropic")
        if stored_credential is not None and stored_credential.get("type") == "oauth":
            self.anthropic_subscription_warning_shown = True
            self.show_warning(ANTHROPIC_SUBSCRIPTION_AUTH_WARNING)
            return

        try:
            api_key = await self.session.modelRegistry.get_api_key_for_provider(
                model["provider"]
            )
            if not is_anthropic_subscription_auth_key(api_key):
                return
            self.anthropic_subscription_warning_shown = True
            self.show_warning(ANTHROPIC_SUBSCRIPTION_AUTH_WARNING)
        except Exception:  # noqa: BLE001, S110
            # Ignore auth lookup failures for warning-only checks.
            pass

    def maybe_save_implicit_project_trust_after_reload(self) -> bool:
        cwd = self.session_manager.get_cwd()
        if self.auto_trust_on_reload_cwd != cwd:
            return False
        if (
            not self.settings_manager.is_project_trusted()
            or not has_trust_requiring_project_resources(cwd)
        ):
            return False

        trust_store = ProjectTrustStore(self.runtime_host.services["agentDir"])
        try:
            if trust_store.get(cwd) is not None:
                self.auto_trust_on_reload_cwd = None
                return False
            trust_store.set(cwd, True)
            self.auto_trust_on_reload_cwd = None
            return True
        except Exception as error:  # noqa: BLE001
            message = str(error)
            self.show_warning(f"Could not save project trust after reload: {message}")
            return False

    def show_trust_selector(self) -> None:
        cwd = self.session_manager.get_cwd()
        trust_store = ProjectTrustStore(self.runtime_host.services["agentDir"])
        saved_decision = trust_store.get_entry(cwd)

        def create(done: Callable[[], None]) -> dict[str, Any]:
            def on_select(selection: Any) -> None:
                trust_store.set_many(selection["updates"])
                done()
                self.show_status(
                    f"Saved trust decision: {'trusted' if selection['trusted'] else 'untrusted'}. "
                    "Restart seed for this to take effect."
                )

            def on_cancel() -> None:
                done()
                self.ui.request_render()

            selector = TrustSelectorComponent(
                {
                    "cwd": cwd,
                    "savedDecision": saved_decision,
                    "projectTrusted": self.settings_manager.is_project_trusted(),
                    "onSelect": on_select,
                    "onCancel": on_cancel,
                }
            )
            return {"component": selector, "focus": selector}

        self.show_selector(create)

    def show_model_selector(self, initial_search_input: str | None = None) -> None:
        def create(done: Callable[[], None]) -> dict[str, Any]:
            async def on_select(model: Any) -> None:
                try:
                    await self.session.setModel(model)
                    self.footer.invalidate()
                    self.update_editor_border_color()
                    done()
                    self.show_status(f"Model: {model['id']}")
                    asyncio.ensure_future(
                        self.maybe_warn_about_anthropic_subscription_auth(model)
                    )
                    self.check_daxnuts_easter_egg(model)
                except Exception as error:  # noqa: BLE001
                    done()
                    self.show_error(str(error))

            def on_cancel() -> None:
                done()
                self.ui.request_render()

            selector = ModelSelectorComponent(
                self.ui,
                self.session.model,
                self.settings_manager,
                self.session.modelRegistry,
                cast("Any", self.session.scopedModels),
                lambda model: asyncio.ensure_future(on_select(model)),
                on_cancel,
                initial_search_input,
            )
            return {"component": selector, "focus": selector}

        self.show_selector(create)

    async def show_models_selector(self) -> None:
        # Get all available models
        self.session.modelRegistry.refresh()
        all_models = await self.session.modelRegistry.get_available()

        if not all_models:
            self.show_status("No models available")
            return

        # Check if session has scoped models (from previous session-only changes or CLI --models)
        session_scoped_models = self.session.scopedModels
        has_session_scope = bool(session_scoped_models)

        # Build enabled model IDs from session state or settings
        current_enabled_ids: list[str] | None = None

        if has_session_scope:
            # Use current session's scoped models
            current_enabled_ids = [
                f"{scoped['model'].provider}/{scoped['model'].id}"
                for scoped in session_scoped_models
            ]
        else:
            # Fall back to settings
            patterns = self.settings_manager.get_enabled_models()
            if patterns is not None and patterns:
                scoped_models = await resolve_model_scope(
                    patterns, self.session.modelRegistry
                )
                current_enabled_ids = [
                    f"{scoped['model']['provider']}/{scoped['model']['id']}"
                    for scoped in scoped_models
                ]

        # Helper to update session's scoped models (session-only, no persist)
        async def update_session_models(enabled_ids: list[str] | None) -> None:
            nonlocal current_enabled_ids
            current_enabled_ids = None if enabled_ids is None else list(enabled_ids)
            if enabled_ids and len(enabled_ids) < len(all_models):
                new_scoped_models = await resolve_model_scope(
                    enabled_ids, self.session.modelRegistry
                )
                self.session.setScopedModels(
                    [
                        {"model": sm["model"], "thinkingLevel": sm.get("thinkingLevel")}
                        for sm in new_scoped_models
                    ]
                )
            else:
                # All enabled or none enabled = no filter
                self.session.setScopedModels([])
            await self.update_available_provider_count()
            self.ui.request_render()

        def create(done: Callable[[], None]) -> dict[str, Any]:
            async def on_change(enabled_ids: list[str] | None) -> None:
                await update_session_models(enabled_ids)

            def on_persist(enabled_ids: list[str] | None) -> None:
                # Persist to settings
                new_patterns = (
                    None  # All enabled = clear filter
                    if enabled_ids is None or len(enabled_ids) == len(all_models)
                    else enabled_ids
                )
                self.settings_manager.set_enabled_models(
                    list(new_patterns) if new_patterns else None
                )
                self.show_status("Model selection saved to settings")

            def on_cancel() -> None:
                done()
                self.ui.request_render()

            selector = ScopedModelsSelectorComponent(
                {
                    "allModels": cast("Any", all_models),
                    "enabledModelIds": current_enabled_ids,
                },
                {
                    "onChange": lambda enabled_ids: asyncio.ensure_future(
                        on_change(enabled_ids)
                    ),
                    "onPersist": on_persist,
                    "onCancel": on_cancel,
                },
            )
            return {"component": selector, "focus": selector}

        self.show_selector(create)

    def show_user_message_selector(self) -> None:
        user_messages = self.session.getUserMessagesForForking()

        if not user_messages:
            self.show_status("No messages to fork from")
            return

        initial_selected_id = user_messages[-1]["entryId"] if user_messages else None

        def create(done: Callable[[], None]) -> dict[str, Any]:
            async def on_select(entry_id: str) -> None:
                try:
                    result = await self.runtime_host.fork(entry_id)
                    if result.get("cancelled"):
                        done()
                        self.ui.request_render()
                        return

                    self.editor.set_text(result.get("selectedText") or "")
                    done()
                    self.show_status("Forked to new session")
                except Exception as error:  # noqa: BLE001
                    done()
                    self.show_error(str(error))

            def on_cancel() -> None:
                done()
                self.ui.request_render()

            selector = UserMessageSelectorComponent(
                [{"id": m["entryId"], "text": m["text"]} for m in user_messages],
                lambda entry_id: asyncio.ensure_future(on_select(entry_id)),
                on_cancel,
                initial_selected_id,
            )
            return {"component": selector, "focus": selector.get_message_list()}

        self.show_selector(create)

    async def handle_clone_command(self) -> None:
        leaf_id = self.session_manager.get_leaf_id()
        if not leaf_id:
            self.show_status("Nothing to clone yet")
            return

        try:
            result = await self.runtime_host.fork(leaf_id, {"position": "at"})
            if result.get("cancelled"):
                self.ui.request_render()
                return

            self.editor.set_text("")
            self.show_status("Cloned to new session")
        except Exception as error:  # noqa: BLE001
            self.show_error(str(error))

    def show_tree_selector(self, initial_selected_id: str | None = None) -> None:
        tree = self.session_manager.get_tree()
        real_leaf_id = self.session_manager.get_leaf_id()
        initial_filter_mode: FilterMode = self.settings_manager.get_tree_filter_mode()

        if not tree:
            self.show_status("No entries in session")
            return

        def create(done: Callable[[], None]) -> dict[str, Any]:
            async def on_select(entry_id: str) -> None:
                # Selecting the current leaf is a no-op (already there)
                if entry_id == real_leaf_id:
                    done()
                    self.show_status("Already at this point")
                    return

                # Ask about summarization
                done()  # Close selector first

                # Loop until user makes a complete choice or cancels to tree
                wants_summary = False
                custom_instructions: str | None = None

                # Check if we should skip the prompt (user preference to always default to no summary)
                if not self.settings_manager.get_branch_summary_skip_prompt():
                    while True:
                        summary_choice = await self.show_extension_selector(
                            "Summarize branch?",
                            ["No summary", "Summarize", "Summarize with custom prompt"],
                        )

                        if summary_choice is None:
                            # User pressed escape - re-show tree selector with same selection
                            self.show_tree_selector(entry_id)
                            return

                        wants_summary = summary_choice != "No summary"

                        if summary_choice == "Summarize with custom prompt":
                            custom_instructions = await self.show_extension_editor(
                                "Custom summarization instructions"
                            )
                            if custom_instructions is None:
                                # User cancelled - loop back to summary selector
                                continue

                        # User made a complete choice
                        break

                # Set up escape handler and loader if summarizing
                summary_loader: Loader | None = None
                original_on_escape = self.default_editor.on_escape

                if wants_summary:
                    self.default_editor.on_escape = lambda: (
                        self.session.abortBranchSummary()
                    )
                    self.chat_container.add_child(Spacer(1))
                    summary_loader = Loader(
                        self.ui,
                        lambda spinner: theme.fg("accent", spinner),
                        lambda text: theme.fg("muted", text),
                        f"Summarizing branch... ({key_text('app.interrupt')} to cancel)",
                    )
                    self.status_container.add_child(summary_loader)
                    self.ui.request_render()

                try:
                    result = await self.session.navigateTree(
                        entry_id,
                        {
                            "summarize": wants_summary,
                            "customInstructions": custom_instructions,
                        },
                    )

                    if result.get("aborted"):
                        # Summarization aborted - re-show tree selector with same selection
                        self.show_status("Branch summarization cancelled")
                        self.show_tree_selector(entry_id)
                        return
                    if result.get("cancelled"):
                        self.show_status("Navigation cancelled")
                        return

                    # Update UI
                    self.chat_container.clear()
                    self.render_initial_messages()
                    if result.get("editorText") and not self.editor.get_text().strip():
                        self.editor.set_text(result["editorText"])
                    self.show_status("Navigated to selected point")
                    asyncio.ensure_future(
                        self.flush_compaction_queue({"willRetry": False})
                    )
                except Exception as error:  # noqa: BLE001
                    self.show_error(str(error))
                finally:
                    if summary_loader:
                        summary_loader.stop()
                        self.status_container.clear()
                    self.default_editor.on_escape = original_on_escape

            def on_cancel() -> None:
                done()
                self.ui.request_render()

            def on_label_change(entry_id: str, label: str | None) -> None:
                self.session_manager.append_label_change(entry_id, label)
                self.ui.request_render()

            selector = TreeSelectorComponent(
                tree,
                real_leaf_id,
                self.ui.terminal.rows,
                lambda entry_id: asyncio.ensure_future(on_select(entry_id)),
                on_cancel,
                on_label_change,
                initial_selected_id,
                initial_filter_mode,
            )
            return {"component": selector, "focus": selector}

        self.show_selector(create)

    def show_session_selector(self) -> None:
        def create(done: Callable[[], None]) -> dict[str, Any]:
            async def on_select_session(session_path: str) -> None:
                done()
                await self.handle_resume_session(session_path)

            def on_cancel() -> None:
                done()
                self.ui.request_render()

            def on_shutdown() -> None:
                asyncio.ensure_future(self.shutdown())

            def request_render() -> None:
                self.ui.request_render()

            async def rename_session(
                session_file_path: str, next_name: str | None
            ) -> None:
                next_ = (next_name or "").strip()
                if not next_:
                    return
                mgr = SessionManager.open(session_file_path)
                mgr.append_session_info(next_)

            selector = SessionSelectorComponent(
                lambda on_progress=None: list_sessions_for_cwd(
                    self.session_manager.get_cwd(),
                    self.session_manager.get_session_dir(),
                    on_progress,
                ),
                lambda on_progress=None: (
                    SessionManager.list_all(get_sessions_dir(), on_progress)
                    if uses_default_session_dir(self.session_manager)
                    else list_sessions_from_dir(
                        self.session_manager.get_session_dir(), on_progress
                    )
                ),
                lambda session_path: asyncio.ensure_future(
                    on_select_session(session_path)
                ),
                on_cancel,
                on_shutdown,
                request_render,
                {
                    "renameSession": lambda session_file_path, next_name: (
                        asyncio.ensure_future(
                            rename_session(session_file_path, next_name)
                        )
                    ),
                    "showRenameHint": True,
                    "keybindings": self.keybindings,
                },
                self.session_manager.get_session_file(),
            )
            return {"component": selector, "focus": selector}

        self.show_selector(create)

    async def handle_resume_session(
        self,
        session_path: str,
        options: Any = None,
    ) -> dict[str, bool]:
        options = options or {}
        if self.loading_animation:
            self.loading_animation.stop()
            self.loading_animation = None
        self.status_container.clear()
        try:
            result = await self.runtime_host.switch_session(
                session_path,
                {
                    "withSession": options.get("withSession"),
                    "projectTrustContextFactory": lambda cwd: (
                        self.create_project_trust_context(cwd)
                    ),
                },
            )
            if result.get("cancelled"):
                return result
            self.show_status("Resumed session")
            return result
        except MissingSessionCwdError as error:
            selected_cwd = await self.prompt_for_missing_session_cwd(error)
            if not selected_cwd:
                self.show_status("Resume cancelled")
                return {"cancelled": True}
            result = await self.runtime_host.switch_session(
                session_path,
                {
                    "cwdOverride": selected_cwd,
                    "withSession": options.get("withSession"),
                    "projectTrustContextFactory": lambda cwd: (
                        self.create_project_trust_context(cwd)
                    ),
                },
            )
            if result.get("cancelled"):
                return result
            self.show_status("Resumed session in current cwd")
            return result
        except Exception as error:  # noqa: BLE001
            return await self.handle_fatal_runtime_error(
                "Failed to resume session", error
            )

    def get_login_provider_options(
        self, auth_type: str | None = None
    ) -> list[AuthSelectorProvider]:
        auth_storage = self.session.modelRegistry.auth_storage
        oauth_providers = auth_storage.get_o_auth_providers()
        oauth_provider_ids = {provider.id for provider in oauth_providers}
        options: list[AuthSelectorProvider] = [
            {"id": provider.id, "name": provider.name, "authType": "oauth"}
            for provider in oauth_providers
        ]

        model_providers = {
            model["provider"] for model in self.session.modelRegistry.get_all()
        }
        for provider_id in model_providers:
            if not is_api_key_login_provider(provider_id, oauth_provider_ids):
                continue
            options.append(
                {
                    "id": provider_id,
                    "name": self.session.modelRegistry.get_provider_display_name(
                        provider_id
                    ),
                    "authType": "api_key",
                }
            )

        filtered_options = (
            [option for option in options if option["authType"] == auth_type]
            if auth_type
            else options
        )
        return sorted(filtered_options, key=lambda option: option["name"])

    def get_logout_provider_options(self) -> list[AuthSelectorProvider]:
        auth_storage = self.session.modelRegistry.auth_storage
        options: list[AuthSelectorProvider] = []

        for provider_id in auth_storage.list():
            credential = auth_storage.get(provider_id)
            if not credential:
                continue
            options.append(
                {
                    "id": provider_id,
                    "name": self.session.modelRegistry.get_provider_display_name(
                        provider_id
                    ),
                    "authType": credential["type"],
                }
            )

        return sorted(options, key=lambda option: option["name"])

    def show_login_auth_type_selector(self) -> None:
        subscription_label = "Use a subscription"
        api_key_label = "Use an API key"

        def create(done: Callable[[], None]) -> dict[str, Any]:
            def on_select(option: str) -> None:
                done()
                auth_type = "oauth" if option == subscription_label else "api_key"
                self.show_login_provider_selector(auth_type)

            def on_cancel() -> None:
                done()
                self.ui.request_render()

            selector = ExtensionSelectorComponent(
                "Select authentication method:",
                [subscription_label, api_key_label],
                on_select,
                on_cancel,
            )
            return {"component": selector, "focus": selector}

        self.show_selector(create)

    def show_login_provider_selector(
        self, auth_type: Literal["oauth", "api_key"]
    ) -> None:
        provider_options = self.get_login_provider_options(auth_type)
        if not provider_options:
            self.show_status(
                "No subscription providers available."
                if auth_type == "oauth"
                else "No API key providers available."
            )
            return

        def create(done: Callable[[], None]) -> dict[str, Any]:
            async def on_select(provider_id: str) -> None:
                done()

                provider_option = next(
                    (p for p in provider_options if p["id"] == provider_id), None
                )
                if provider_option is None:
                    return

                if provider_option["authType"] == "oauth":
                    await self.show_login_dialog(
                        provider_option["id"], provider_option["name"]
                    )
                elif provider_option["id"] == BEDROCK_PROVIDER_ID:
                    self.show_bedrock_setup_dialog(
                        provider_option["id"], provider_option["name"]
                    )
                else:
                    await self.show_api_key_login_dialog(
                        provider_option["id"], provider_option["name"]
                    )

            def on_cancel() -> None:
                done()
                self.show_login_auth_type_selector()

            selector = OAuthSelectorComponent(
                "login",
                self.session.modelRegistry.auth_storage,
                provider_options,
                lambda provider_id: asyncio.ensure_future(on_select(provider_id)),
                on_cancel,
                lambda provider_id: self.session.modelRegistry.get_provider_auth_status(
                    provider_id
                ),
            )
            return {"component": selector, "focus": selector}

        self.show_selector(create)

    async def show_o_auth_selector(self, mode: Literal["login", "logout"]) -> None:
        if mode == "login":
            self.show_login_auth_type_selector()
            return

        provider_options = self.get_logout_provider_options()
        if not provider_options:
            self.show_status(
                "No stored credentials to remove. /logout only removes credentials saved by /login; "
                "environment variables and models.json config are unchanged."
            )
            return

        def create(done: Callable[[], None]) -> dict[str, Any]:
            async def on_select(provider_id: str) -> None:
                done()

                provider_option = next(
                    (p for p in provider_options if p["id"] == provider_id), None
                )
                if provider_option is None:
                    return

                try:
                    self.session.modelRegistry.auth_storage.logout(
                        provider_option["id"]
                    )
                    self.session.modelRegistry.refresh()
                    await self.update_available_provider_count()
                    message = (
                        f"Logged out of {provider_option['name']}"
                        if provider_option["authType"] == "oauth"
                        else f"Removed stored API key for {provider_option['name']}. "
                        "Environment variables and models.json config are unchanged."
                    )
                    self.show_status(message)
                except Exception as error:  # noqa: BLE001
                    self.show_error(f"Logout failed: {error!s}")

            def on_cancel() -> None:
                done()
                self.ui.request_render()

            selector = OAuthSelectorComponent(
                mode,
                self.session.modelRegistry.auth_storage,
                provider_options,
                lambda provider_id: asyncio.ensure_future(on_select(provider_id)),
                on_cancel,
            )
            return {"component": selector, "focus": selector}

        self.show_selector(create)

    async def complete_provider_authentication(
        self,
        provider_id: str,
        provider_name: str,
        auth_type: Literal["oauth", "api_key"],
        previous_model: Any,
    ) -> None:
        self.session.modelRegistry.refresh()

        action_label = (
            f"Logged in to {provider_name}"
            if auth_type == "oauth"
            else f"Saved API key for {provider_name}"
        )

        selected_model: Any = None
        selection_error: str | None = None
        if is_unknown_model(previous_model):
            available_models = await self.session.modelRegistry.get_available()
            provider_models = [
                model for model in available_models if model["provider"] == provider_id
            ]
            if not has_default_model_provider(provider_id):
                selection_error = (
                    f'{action_label}, but no default model is configured for provider "{provider_id}". '
                    "Use /model to select a model."
                )
            elif not provider_models:
                selection_error = f"{action_label}, but no models are available for that provider. Use /model to select a model."
            else:
                default_model_id = default_model_per_provider[provider_id]
                selected_model = next(
                    (
                        model
                        for model in provider_models
                        if model["id"] == default_model_id
                    ),
                    None,
                )
                if selected_model is None:
                    selection_error = (
                        f'{action_label}, but its default model "{default_model_id}" is not available. '
                        "Use /model to select a model."
                    )
                else:
                    try:
                        await self.session.setModel(cast("Any", selected_model))
                    except Exception as error:  # noqa: BLE001
                        selected_model = None
                        error_message = str(error)
                        selection_error = (
                            f"{action_label}, but selecting its default model failed: {error_message}. "
                            "Use /model to select a model."
                        )

        await self.update_available_provider_count()
        self.footer.invalidate()
        self.update_editor_border_color()
        if selected_model is not None:
            self.show_status(
                f"{action_label}. Selected {selected_model['id']}. Credentials saved to {get_auth_path()}"
            )
            asyncio.ensure_future(
                self.maybe_warn_about_anthropic_subscription_auth(selected_model)
            )
            self.check_daxnuts_easter_egg(selected_model)
        else:
            self.show_status(f"{action_label}. Credentials saved to {get_auth_path()}")
            if selection_error:
                self.show_error(selection_error)
            else:
                asyncio.ensure_future(
                    self.maybe_warn_about_anthropic_subscription_auth()
                )

    def show_bedrock_setup_dialog(self, provider_id: str, provider_name: str) -> None:
        def restore_editor() -> None:
            self.editor_container.clear()
            self.editor_container.add_child(self.editor)
            self.ui.set_focus(self.editor)
            self.ui.request_render()

        dialog = LoginDialogComponent(
            self.ui,
            provider_id,
            lambda *_args: restore_editor(),
            provider_name,
            "Amazon Bedrock setup",
        )
        dialog.show_info(
            [
                theme.fg(
                    "text",
                    "Amazon Bedrock uses AWS credentials instead of a single API key.",
                ),
                theme.fg(
                    "text",
                    "Configure an AWS profile, IAM keys, bearer token, or role-based credentials.",
                ),
                theme.fg("muted", "See:"),
                theme.fg(
                    "accent", f"  {os.path.join(get_docs_path(), 'providers.md')}"
                ),
            ]
        )

        self.editor_container.clear()
        self.editor_container.add_child(dialog)
        self.ui.set_focus(dialog)
        self.ui.request_render()

    async def show_api_key_login_dialog(
        self, provider_id: str, provider_name: str
    ) -> None:
        previous_model = self.session.model

        dialog = LoginDialogComponent(
            self.ui,
            provider_id,
            lambda _success, _message: None,  # Completion handled below
            provider_name,
        )

        self.editor_container.clear()
        self.editor_container.add_child(dialog)
        self.ui.set_focus(dialog)
        self.ui.request_render()

        def restore_editor() -> None:
            self.editor_container.clear()
            self.editor_container.add_child(self.editor)
            self.ui.set_focus(self.editor)
            self.ui.request_render()

        try:
            api_key = (await dialog.show_prompt("Enter API key:")).strip()
            if not api_key:
                raise RuntimeError("API key cannot be empty.")

            self.session.modelRegistry.auth_storage.set(
                provider_id, {"type": "api_key", "key": api_key}
            )

            restore_editor()
            await self.complete_provider_authentication(
                provider_id, provider_name, "api_key", previous_model
            )
        except Exception as error:  # noqa: BLE001
            restore_editor()
            error_msg = str(error)
            if error_msg != "Login cancelled":
                self.show_error(
                    f"Failed to save API key for {provider_name}: {error_msg}"
                )

    def show_o_auth_login_select(
        self, dialog: LoginDialogComponent, prompt: Any
    ) -> Awaitable[str | None]:
        return self._show_oauth_login_select_async(dialog, prompt)

    async def _show_oauth_login_select_async(
        self, dialog: LoginDialogComponent, prompt: Any
    ) -> str | None:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str | None] = loop.create_future()

        def restore_dialog() -> None:
            self.editor_container.clear()
            self.editor_container.add_child(dialog)
            self.ui.set_focus(dialog)
            self.ui.request_render()

        def on_select(option_label: str) -> None:
            restore_dialog()
            option = next(
                (
                    option
                    for option in prompt["options"]
                    if option["label"] == option_label
                ),
                None,
            )
            if not future.done():
                future.set_result(option["id"] if option else None)

        def on_cancel() -> None:
            restore_dialog()
            if not future.done():
                future.set_result(None)

        labels = [option["label"] for option in prompt["options"]]
        selector = ExtensionSelectorComponent(
            prompt["message"], labels, on_select, on_cancel
        )
        self.editor_container.clear()
        self.editor_container.add_child(selector)
        self.ui.set_focus(selector)
        self.ui.request_render()
        return await future

    async def show_login_dialog(self, provider_id: str, provider_name: str) -> None:
        provider_info = next(
            (
                provider
                for provider in self.session.modelRegistry.auth_storage.get_o_auth_providers()
                if provider.id == provider_id
            ),
            None,
        )
        previous_model = self.session.model

        # Providers that use callback servers (can paste redirect URL)
        uses_callback_server = bool(getattr(provider_info, "usesCallbackServer", False))

        # Create login dialog component
        dialog = LoginDialogComponent(
            self.ui,
            provider_id,
            lambda _success, _message: None,  # Completion handled below
            provider_name,
        )

        # Show dialog in editor container
        self.editor_container.clear()
        self.editor_container.add_child(dialog)
        self.ui.set_focus(dialog)
        self.ui.request_render()

        # Future for manual code input (racing with callback server)
        loop = asyncio.get_running_loop()
        manual_code_future: asyncio.Future[str] = loop.create_future()

        # Restore editor helper
        def restore_editor() -> None:
            self.editor_container.clear()
            self.editor_container.add_child(self.editor)
            self.ui.set_focus(self.editor)
            self.ui.request_render()

        async def on_manual_code_input() -> str:
            return await manual_code_future

        def on_auth(info: Any) -> None:
            url = info.get("url") if isinstance(info, dict) else info.url
            instructions = (
                info.get("instructions")
                if isinstance(info, dict)
                else getattr(info, "instructions", None)
            )
            dialog.show_auth(cast(str, url), instructions)

            if uses_callback_server:
                # Show input for manual paste, racing with callback
                async def run_manual_input() -> None:
                    try:
                        value = await dialog.show_manual_input(
                            "Paste redirect URL below, or complete login in browser:"
                        )
                        if value and not manual_code_future.done():
                            manual_code_future.set_result(value)
                    except Exception:  # noqa: BLE001
                        if not manual_code_future.done():
                            manual_code_future.set_exception(
                                RuntimeError("Login cancelled")
                            )
                        manual_code_future.exception()

                asyncio.ensure_future(run_manual_input())
            # For Anthropic: onPrompt is called immediately after

        def on_device_code(info: Any) -> None:
            dialog.show_device_code(info)
            dialog.show_waiting("Waiting for authentication...")

        async def on_prompt(prompt: Any) -> str:
            return await dialog.show_prompt(
                prompt["message"], prompt.get("placeholder")
            )

        def on_progress(message: str) -> None:
            dialog.show_progress(message)

        def on_select(prompt: Any) -> Awaitable[str | None]:
            return self.show_o_auth_login_select(dialog, prompt)

        class _LoginCallbacks:
            signal = dialog.signal

            def on_auth(self, info: Any) -> None:
                on_auth(info)

            def on_device_code(self, info: Any) -> None:
                on_device_code(info)

            def on_prompt(self, prompt: Any) -> Awaitable[str]:
                return on_prompt(prompt)

            def on_progress(self, message: str) -> None:
                on_progress(message)

            def on_select(self, prompt: Any) -> Awaitable[str | None]:
                return on_select(prompt)

            def on_manual_code_input(self) -> Awaitable[str]:
                return on_manual_code_input()

        try:
            await self.session.modelRegistry.auth_storage.login(
                provider_id, _LoginCallbacks()
            )

            # Success
            restore_editor()
            await self.complete_provider_authentication(
                provider_id, provider_name, "oauth", previous_model
            )
        except Exception as error:  # noqa: BLE001
            restore_editor()
            error_msg = str(error)
            if error_msg != "Login cancelled":
                self.show_error(f"Failed to login to {provider_name}: {error_msg}")

    # =========================================================================
    # Command handlers
    # =========================================================================

    async def handle_reload_command(self) -> None:
        if self.session.isStreaming:
            self.show_warning(
                "Wait for the current response to finish before reloading."
            )
            return
        if self.session.isCompacting:
            self.show_warning("Wait for compaction to finish before reloading.")
            return

        self.reset_extension_ui()

        reload_box = Container()

        def border_color(text: str) -> str:
            return theme.fg("border", text)

        reload_box.add_child(DynamicBorder(border_color))
        reload_box.add_child(Spacer(1))
        reload_box.add_child(
            Text(
                theme.fg(
                    "muted",
                    "Reloading keybindings, extensions, skills, prompts, themes...",
                ),
                1,
                0,
            )
        )
        reload_box.add_child(Spacer(1))
        reload_box.add_child(DynamicBorder(border_color))

        previous_editor = self.editor
        self.editor_container.clear()
        self.editor_container.add_child(reload_box)
        self.ui.set_focus(reload_box)
        self.ui.request_render(True)
        await asyncio.sleep(0)

        def dismiss_reload_box(editor: Component) -> None:
            self.editor_container.clear()
            self.editor_container.add_child(editor)
            self.ui.set_focus(editor)
            self.ui.request_render()

        state = {"chatRestoredBeforeSessionStart": False, "reloadBoxDismissed": False}

        def restore_chat_before_session_start() -> None:
            if state["chatRestoredBeforeSessionStart"]:
                return
            self.hide_thinking_block = self.settings_manager.get_hide_thinking_block()
            self.rebuild_chat_from_messages()
            state["chatRestoredBeforeSessionStart"] = True

        try:
            await self.session.reload(
                {"beforeSessionStart": restore_chat_before_session_start}
            )
            restore_chat_before_session_start()
            self.keybindings.reload()
            active_header = (
                self.custom_header
                if self.custom_header is not None
                else self.built_in_header
            )
            if is_expandable(active_header):
                active_header.setExpanded(self.tool_output_expanded)  # type: ignore[reportAttributeAccessIssue]
            set_registered_themes(self.session.resourceLoader.get_themes()["themes"])
            await self.theme_controller.apply_from_settings()
            editor_padding_x = self.settings_manager.get_editor_padding_x()
            autocomplete_max_visible = (
                self.settings_manager.get_autocomplete_max_visible()
            )
            self.default_editor.set_padding_x(editor_padding_x)
            self.default_editor.set_autocomplete_max_visible(autocomplete_max_visible)
            if self.editor is not self.default_editor:
                set_padding_x = getattr(self.editor, "set_padding_x", None)
                if set_padding_x is not None:
                    set_padding_x(editor_padding_x)
                set_autocomplete_max_visible = getattr(
                    self.editor, "set_autocomplete_max_visible", None
                )
                if set_autocomplete_max_visible is not None:
                    set_autocomplete_max_visible(autocomplete_max_visible)
            self.ui.set_show_hardware_cursor(
                self.settings_manager.get_show_hardware_cursor()
            )
            self.ui.set_clear_on_shrink(self.settings_manager.get_clear_on_shrink())
            self.setup_autocomplete_provider()
            runner = self.session.extensionRunner
            self.setup_extension_shortcuts(runner)
            self.show_loaded_resources(
                {"force": False, "showDiagnosticsWhenQuiet": True}
            )
            saved_implicit_project_trust = (
                self.maybe_save_implicit_project_trust_after_reload()
            )
            models_json_error = self.session.modelRegistry.get_error()
            if models_json_error:
                self.show_error(f"models.json error: {models_json_error}")
            self.show_status(
                "Reloaded keybindings, extensions, skills, prompts, themes; saved project trust"
                if saved_implicit_project_trust
                else "Reloaded keybindings, extensions, skills, prompts, themes"
            )
            dismiss_reload_box(self.editor)
            state["reloadBoxDismissed"] = True
        except Exception as error:  # noqa: BLE001
            if not state["reloadBoxDismissed"]:
                dismiss_reload_box(previous_editor)
            self.show_error(f"Reload failed: {error!s}")

    async def handle_export_command(self, text: str) -> None:
        output_path = self.get_path_command_argument(text, "/export")

        try:
            if output_path and output_path.endswith(".jsonl"):
                file_path = self.session.exportToJsonl(output_path)
                self.show_status(f"Session exported to: {file_path}")
            else:
                file_path = await self.session.exportToHtml(output_path)
                self.show_status(f"Session exported to: {file_path}")
        except Exception as error:  # noqa: BLE001
            self.show_error(
                f"Failed to export session: {str(error) if isinstance(error, Exception) else 'Unknown error'}"
            )

    def get_path_command_argument(
        self, text: str, command: Literal["/export", "/import"]
    ) -> str | None:
        if text == command:
            return None
        if not text.startswith(f"{command} "):
            return None

        args_string = text[len(command) + 1 :].lstrip()
        if not args_string:
            return None

        first_char = args_string[0]
        if first_char in ('"', "'"):
            closing_quote_index = args_string.find(first_char, 1)
            if closing_quote_index < 0:
                return None
            return args_string[1:closing_quote_index]

        first_whitespace_index = re.search(r"\s", args_string)
        if first_whitespace_index is None:
            return args_string
        return args_string[: first_whitespace_index.start()]

    async def handle_import_command(self, text: str) -> None:
        input_path = self.get_path_command_argument(text, "/import")
        if not input_path:
            self.show_error("Usage: /import <path.jsonl>")
            return

        confirmed = await self.show_extension_confirm(
            "Import session", f"Replace current session with {input_path}?"
        )
        if not confirmed:
            self.show_status("Import cancelled")
            return

        try:
            if self.loading_animation:
                self.loading_animation.stop()
                self.loading_animation = None
            self.status_container.clear()
            result = await self.runtime_host.import_from_jsonl(input_path)
            if result.get("cancelled"):
                self.show_status("Import cancelled")
                return
            self.show_status(f"Session imported from: {input_path}")
        except MissingSessionCwdError as error:
            selected_cwd = await self.prompt_for_missing_session_cwd(error)
            if not selected_cwd:
                self.show_status("Import cancelled")
                return
            result = await self.runtime_host.import_from_jsonl(input_path, selected_cwd)
            if result.get("cancelled"):
                self.show_status("Import cancelled")
                return
            self.show_status(f"Session imported from: {input_path}")
        except SessionImportFileNotFoundError as error:
            self.show_error(f"Failed to import session: {error}")
            return
        except Exception as error:  # noqa: BLE001
            await self.handle_fatal_runtime_error("Failed to import session", error)

    async def handle_share_command(self) -> None:
        # Check if gh is available and logged in
        try:
            auth_result = await asyncio.to_thread(
                subprocess.run, ["gh", "auth", "status"], capture_output=True, text=True
            )
            if auth_result.returncode != 0:
                self.show_error(
                    "GitHub CLI is not logged in. Run 'gh auth login' first."
                )
                return
        except OSError:
            self.show_error(
                "GitHub CLI (gh) is not installed. Install it from https://cli.github.com/"
            )
            return
        except Exception:  # noqa: BLE001
            self.show_error(
                "GitHub CLI (gh) is not installed. Install it from https://cli.github.com/"
            )
            return

        # Export to a temp file
        tmp_file = os.path.join(tempfile.gettempdir(), "session.html")
        try:
            await self.session.exportToHtml(tmp_file)
        except Exception as error:  # noqa: BLE001
            self.show_error(
                f"Failed to export session: {str(error) if isinstance(error, Exception) else 'Unknown error'}"
            )
            return

        # Show cancellable loader, replacing the editor
        loader = BorderedLoader(self.ui, theme, "Creating gist...")
        self.editor_container.clear()
        self.editor_container.add_child(loader)
        self.ui.set_focus(loader)
        self.ui.request_render()

        def restore_editor() -> None:
            loader.dispose()
            self.editor_container.clear()
            self.editor_container.add_child(self.editor)
            self.ui.set_focus(self.editor)
            with suppress(OSError):
                os.unlink(tmp_file)

        # Create a secret gist asynchronously
        proc_holder: dict[str, Any] = {"proc": None}

        def on_abort() -> None:
            proc = proc_holder.get("proc")
            if proc is not None:
                with suppress(ProcessLookupError):
                    proc.kill()
            restore_editor()
            self.show_status("Share cancelled")

        loader.on_abort = on_abort

        try:
            proc = await asyncio.create_subprocess_exec(
                "gh",
                "gist",
                "create",
                "--public=false",
                tmp_file,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            proc_holder["proc"] = proc
            stdout, stderr = await proc.communicate()
            result = {
                "stdout": stdout.decode("utf-8", "replace"),
                "stderr": stderr.decode("utf-8", "replace"),
                "code": proc.returncode,
            }

            if loader.signal.aborted:
                return

            restore_editor()

            if result["code"] != 0:
                error_msg = result["stderr"].strip() or "Unknown error"
                self.show_error(f"Failed to create gist: {error_msg}")
                return

            # Extract gist ID from the URL returned by gh
            # gh returns something like: https://gist.github.com/username/GIST_ID
            gist_url = result["stdout"].strip()
            gist_id = gist_url.split("/")[-1] if gist_url else None
            if not gist_id:
                self.show_error("Failed to parse gist ID from gh output")
                return

            # Create the preview URL
            preview_url = get_share_viewer_url(gist_id)
            self.show_status(f"Share URL: {preview_url}\nGist: {gist_url}")
        except Exception as error:  # noqa: BLE001
            if not loader.signal.aborted:
                restore_editor()
                self.show_error(
                    f"Failed to create gist: {str(error) if isinstance(error, Exception) else 'Unknown error'}"
                )

    async def handle_copy_command(self) -> None:
        text = self.session.getLastAssistantText()
        if not text:
            self.show_error("No agent messages to copy yet.")
            return

        try:
            await copy_to_clipboard(text)
            self.show_status("Copied last agent message to clipboard")
        except Exception as error:  # noqa: BLE001
            self.show_error(str(error))

    def handle_name_command(self, text: str) -> None:
        name = re.sub(r"^/name\s*", "", text).strip()
        if not name:
            current_name = self.session_manager.get_session_name()
            if current_name:
                self.chat_container.add_child(Spacer(1))
                self.chat_container.add_child(
                    Text(theme.fg("dim", f"Session name: {current_name}"), 1, 0)
                )
            else:
                self.show_warning("Usage: /name <name>")
            self.ui.request_render()
            return

        self.session.setSessionName(name)
        session_name = self.session_manager.get_session_name()
        if session_name != name:
            self.show_warning(
                f"Session name was normalized from {json.dumps(name)} to {json.dumps(session_name)}"
            )
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            Text(
                theme.fg(
                    "dim", f"Session name set: {session_name if session_name else name}"
                ),
                1,
                0,
            )
        )
        self.ui.request_render()

    def handle_session_command(self) -> None:
        stats = self.session.getSessionStats()
        session_name = self.session_manager.get_session_name()

        info = f"{theme.bold('Session Info')}\n\n"
        if session_name:
            info += f"{theme.fg('dim', 'Name:')} {session_name}\n"
        info += (
            f"{theme.fg('dim', 'File:')} {stats.get('sessionFile') or 'In-memory'}\n"
        )
        info += f"{theme.fg('dim', 'ID:')} {stats['sessionId']}\n\n"
        info += f"{theme.bold('Messages')}\n"
        info += f"{theme.fg('dim', 'User:')} {stats['userMessages']}\n"
        info += f"{theme.fg('dim', 'Assistant:')} {stats['assistantMessages']}\n"
        info += f"{theme.fg('dim', 'Tool Calls:')} {stats['toolCalls']}\n"
        info += f"{theme.fg('dim', 'Tool Results:')} {stats['toolResults']}\n"
        info += f"{theme.fg('dim', 'Total:')} {stats['totalMessages']}\n\n"
        info += f"{theme.bold('Tokens')}\n"
        info += f"{theme.fg('dim', 'Input:')} {stats['tokens']['input']:,}\n"
        info += f"{theme.fg('dim', 'Output:')} {stats['tokens']['output']:,}\n"
        if stats["tokens"].get("cacheRead", 0) > 0:
            info += (
                f"{theme.fg('dim', 'Cache Read:')} {stats['tokens']['cacheRead']:,}\n"
            )
        if stats["tokens"].get("cacheWrite", 0) > 0:
            info += (
                f"{theme.fg('dim', 'Cache Write:')} {stats['tokens']['cacheWrite']:,}\n"
            )
        info += f"{theme.fg('dim', 'Total:')} {stats['tokens']['total']:,}\n"

        if stats.get("cost", 0) > 0:
            info += f"\n{theme.bold('Cost')}\n"
            info += f"{theme.fg('dim', 'Total:')} {stats['cost']:.4f}"

        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(Text(info, 1, 0))
        self.ui.request_render()

    def handle_changelog_command(self) -> None:
        changelog_path = get_changelog_path()
        all_entries = parse_changelog(changelog_path)

        changelog_markdown = (
            "\n\n".join(
                normalize_changelog_links(entry.get("content") or "", entry)
                for entry in reversed(all_entries)
            )
            if all_entries
            else "No changelog entries found."
        )

        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(DynamicBorder())
        self.chat_container.add_child(
            Text(theme.bold(theme.fg("accent", "What's New")), 1, 0)
        )
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            Markdown(changelog_markdown, 1, 1, self.get_markdown_theme_with_settings())
        )
        self.chat_container.add_child(DynamicBorder())
        self.ui.request_render()

    def get_app_key_display(self, action: AppKeybinding) -> str:
        """Get capitalized display string for an app keybinding action."""
        return key_display_text(action)

    def get_editor_key_display(self, action: str) -> str:
        """Get capitalized display string for an editor keybinding action."""
        return key_display_text(action)

    def handle_hotkeys_command(self) -> None:
        # Navigation keybindings
        cursor_up = self.get_editor_key_display("tui.editor.cursorUp")
        cursor_down = self.get_editor_key_display("tui.editor.cursorDown")
        cursor_left = self.get_editor_key_display("tui.editor.cursorLeft")
        cursor_right = self.get_editor_key_display("tui.editor.cursorRight")
        cursor_word_left = self.get_editor_key_display("tui.editor.cursorWordLeft")
        cursor_word_right = self.get_editor_key_display("tui.editor.cursorWordRight")
        cursor_line_start = self.get_editor_key_display("tui.editor.cursorLineStart")
        cursor_line_end = self.get_editor_key_display("tui.editor.cursorLineEnd")
        jump_forward = self.get_editor_key_display("tui.editor.jumpForward")
        jump_backward = self.get_editor_key_display("tui.editor.jumpBackward")
        page_up = self.get_editor_key_display("tui.editor.pageUp")
        page_down = self.get_editor_key_display("tui.editor.pageDown")

        # Editing keybindings
        submit = self.get_editor_key_display("tui.input.submit")
        new_line = self.get_editor_key_display("tui.input.newLine")
        delete_word_backward = self.get_editor_key_display(
            "tui.editor.deleteWordBackward"
        )
        delete_word_forward = self.get_editor_key_display(
            "tui.editor.deleteWordForward"
        )
        delete_to_line_start = self.get_editor_key_display(
            "tui.editor.deleteToLineStart"
        )
        delete_to_line_end = self.get_editor_key_display("tui.editor.deleteToLineEnd")
        yank = self.get_editor_key_display("tui.editor.yank")
        yank_pop = self.get_editor_key_display("tui.editor.yankPop")
        undo = self.get_editor_key_display("tui.editor.undo")
        tab = self.get_editor_key_display("tui.input.tab")

        # App keybindings
        interrupt = self.get_app_key_display("app.interrupt")
        clear = self.get_app_key_display("app.clear")
        exit_ = self.get_app_key_display("app.exit")
        suspend = self.get_app_key_display("app.suspend")
        cycle_thinking_level = self.get_app_key_display("app.thinking.cycle")
        cycle_model_forward = self.get_app_key_display("app.model.cycleForward")
        select_model = self.get_app_key_display("app.model.select")
        expand_tools = self.get_app_key_display("app.tools.expand")
        toggle_thinking = self.get_app_key_display("app.thinking.toggle")
        external_editor = self.get_app_key_display("app.editor.external")
        cycle_model_backward = self.get_app_key_display("app.model.cycleBackward")
        follow_up = self.get_app_key_display("app.message.followUp")
        dequeue = self.get_app_key_display("app.message.dequeue")
        paste_image = self.get_app_key_display("app.clipboard.pasteImage")

        new_line_suffix = (
            " (Ctrl+Enter on Windows Terminal)" if sys.platform == "win32" else ""
        )
        hotkeys = (
            "\n**Navigation**\n"
            "| Key | Action |\n"
            "|-----|--------|\n"
            f"| `{cursor_up}` / `{cursor_down}` / `{cursor_left}` / `{cursor_right}` | Move cursor / browse history |\n"
            f"| `{cursor_word_left}` / `{cursor_word_right}` | Move by word |\n"
            f"| `{cursor_line_start}` | Start of line |\n"
            f"| `{cursor_line_end}` | End of line |\n"
            f"| `{jump_forward}` | Jump forward to character |\n"
            f"| `{jump_backward}` | Jump backward to character |\n"
            f"| `{page_up}` / `{page_down}` | Scroll by page |\n"
            "\n**Editing**\n"
            "| Key | Action |\n"
            "|-----|--------|\n"
            f"| `{submit}` | Send message |\n"
            f"| `{new_line}` | New line{new_line_suffix} |\n"
            f"| `{delete_word_backward}` | Delete word backwards |\n"
            f"| `{delete_word_forward}` | Delete word forwards |\n"
            f"| `{delete_to_line_start}` | Delete to start of line |\n"
            f"| `{delete_to_line_end}` | Delete to end of line |\n"
            f"| `{yank}` | Paste the most-recently-deleted text |\n"
            f"| `{yank_pop}` | Cycle through the deleted text after pasting |\n"
            f"| `{undo}` | Undo |\n"
            "\n**Other**\n"
            "| Key | Action |\n"
            "|-----|--------|\n"
            f"| `{tab}` | Path completion / accept autocomplete |\n"
            f"| `{interrupt}` | Cancel autocomplete / abort streaming |\n"
            f"| `{clear}` | Clear editor (first) / exit (second) |\n"
            f"| `{exit_}` | Exit (when editor is empty) |\n"
            f"| `{suspend}` | Suspend to background |\n"
            f"| `{cycle_thinking_level}` | Cycle thinking level |\n"
            f"| `{cycle_model_forward}` / `{cycle_model_backward}` | Cycle models |\n"
            f"| `{select_model}` | Open model selector |\n"
            f"| `{expand_tools}` | Toggle tool output expansion |\n"
            f"| `{toggle_thinking}` | Toggle thinking block visibility |\n"
            f"| `{external_editor}` | Edit message in external editor |\n"
            f"| `{follow_up}` | Queue follow-up message |\n"
            f"| `{dequeue}` | Restore queued messages |\n"
            f"| `{paste_image}` | Paste image from clipboard |\n"
            "| `/` | Slash commands |\n"
            "| `!` | Run bash command |\n"
            "| `!!` | Run bash command (excluded from context) |\n"
        )

        # Add extension-registered shortcuts
        extension_runner = self.session.extensionRunner
        shortcuts = extension_runner.get_shortcuts(
            self.keybindings.get_effective_config()
        )
        if shortcuts:
            hotkeys += "\n**Extensions**\n| Key | Action |\n|-----|--------|\n"
            for key, shortcut in shortcuts.items():
                description = shortcut.get("description") or shortcut["extensionPath"]
                key_display = format_key_text(key, {"capitalize": True})
                hotkeys += f"| `{key_display}` | {description} |\n"

        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(DynamicBorder())
        self.chat_container.add_child(
            Text(theme.bold(theme.fg("accent", "Keyboard Shortcuts")), 1, 0)
        )
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            Markdown(hotkeys.strip(), 1, 1, self.get_markdown_theme_with_settings())
        )
        self.chat_container.add_child(DynamicBorder())
        self.ui.request_render()

    async def handle_clear_command(self) -> None:
        if self.loading_animation:
            self.loading_animation.stop()
            self.loading_animation = None
        self.status_container.clear()
        try:
            result = await self.runtime_host.new_session()
            if result.get("cancelled"):
                return
            self.chat_container.add_child(Spacer(1))
            self.chat_container.add_child(
                Text(theme.fg("accent", "✓ New session started"), 1, 1)
            )
            self.ui.request_render()
        except Exception as error:  # noqa: BLE001
            await self.handle_fatal_runtime_error("Failed to create session", error)

    def handle_debug_command(self) -> None:
        width = self.ui.terminal.columns
        height = self.ui.terminal.rows
        all_lines = self.ui.render(width)

        debug_log_path = get_debug_log_path()
        debug_data = "\n".join(
            [
                f"Debug output at {iso_now()}",
                f"Terminal: {width}x{height}",
                f"Total lines: {len(all_lines)}",
                "",
                "=== All rendered lines with visible widths ===",
                *[
                    f"[{idx}] (w={visible_width(line)}) {json.dumps(line)}"
                    for idx, line in enumerate(all_lines)
                ],
                "",
                "=== Agent messages (JSONL) ===",
                *[
                    json.dumps(message, default=str)
                    for message in self.session.messages
                ],
                "",
            ]
        )

        os.makedirs(os.path.dirname(debug_log_path), exist_ok=True)
        with open(debug_log_path, "w", encoding="utf-8") as file:
            file.write(debug_data)

        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            Text(
                f"{theme.fg('accent', '✓ Debug log written')}\n{theme.fg('muted', debug_log_path)}",
                1,
                1,
            )
        )
        self.ui.request_render()

    def handle_armin_says_hi(self) -> None:
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(ArminComponent(self.ui))
        self.ui.request_render()

    def handle_demented_delves(self) -> None:
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(EarendilAnnouncementComponent())
        self.ui.request_render()

    def handle_daxnuts(self) -> None:
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(DaxnutsComponent(self.ui))
        self.ui.request_render()

    def check_daxnuts_easter_egg(self, model: Any) -> None:
        if model["provider"] == "opencode" and "kimi-k2.5" in model["id"].lower():
            self.handle_daxnuts()

    async def handle_bash_command(
        self,
        command: str,
        exclude_from_context: bool = False,
    ) -> None:
        extension_runner = self.session.extensionRunner

        # Emit user_bash event to let extensions intercept
        event_result = await extension_runner.emit_user_bash(
            {
                "type": "user_bash",
                "command": command,
                "excludeFromContext": exclude_from_context,
                "cwd": self.session_manager.get_cwd(),
            }
        )

        # If extension returned a full result, use it directly
        if event_result is not None and event_result.get("result"):
            result = event_result.get("result")

            # Create UI component for display
            self.bash_component = BashExecutionComponent(
                command, self.ui, exclude_from_context
            )
            if self.session.isStreaming:
                self.pending_messages_container.add_child(self.bash_component)
                self.pending_bash_components.append(self.bash_component)
            else:
                self.chat_container.add_child(self.bash_component)

            # Show output and complete
            if result is None:
                return
            output = result.get("output")
            if output:
                self.bash_component.append_output(output)
            self.bash_component.set_complete(
                result.get("exitCode"),
                bool(result.get("cancelled")),
                {"truncated": True, "content": result.get("output")}
                if result.get("truncated")
                else None,
                result.get("fullOutputPath"),
            )

            # Record the result in session
            self.session.recordBashResult(
                command, result, {"excludeFromContext": exclude_from_context}
            )
            self.bash_component = None
            self.ui.request_render()
            return

        # Normal execution path (possibly with custom operations)
        is_deferred = self.session.isStreaming
        self.bash_component = BashExecutionComponent(
            command, self.ui, exclude_from_context
        )

        if is_deferred:
            # Show in pending area when agent is streaming
            self.pending_messages_container.add_child(self.bash_component)
            self.pending_bash_components.append(self.bash_component)
        else:
            # Show in chat immediately when agent is idle
            self.chat_container.add_child(self.bash_component)
        self.ui.request_render()

        try:

            def on_chunk(chunk: str) -> None:
                if self.bash_component:
                    self.bash_component.append_output(chunk)
                    self.ui.request_render()

            result = await self.session.executeBash(
                command,
                on_chunk,
                {
                    "excludeFromContext": exclude_from_context,
                    "operations": event_result.get("operations")
                    if event_result is not None
                    else None,
                },
            )

            if self.bash_component:
                self.bash_component.set_complete(
                    result.get("exitCode"),
                    bool(result.get("cancelled")),
                    {"truncated": True, "content": result.get("output")}
                    if result.get("truncated")
                    else None,
                    result.get("fullOutputPath"),
                )
        except Exception as error:  # noqa: BLE001
            if self.bash_component:
                self.bash_component.set_complete(None, False)
            self.show_error(
                f"Bash command failed: {str(error) if isinstance(error, Exception) else 'Unknown error'}"
            )

        self.bash_component = None
        self.ui.request_render()

    async def handle_compact_command(
        self, custom_instructions: str | None = None
    ) -> None:
        if self.loading_animation:
            self.loading_animation.stop()
            self.loading_animation = None
        self.status_container.clear()

        with suppress(Exception):  # 失败会通过事件上报
            await self.session.compact(custom_instructions)

    def stop(self) -> None:
        if self.settings_manager.get_show_terminal_progress():
            self.ui.terminal.set_progress(False)
        if self.loading_animation:
            self.loading_animation.stop()
            self.loading_animation = None
        self.theme_controller.disable_auto_sync()
        self.clear_extension_terminal_input_listeners()
        self.footer.dispose()
        self.footer_data_provider.dispose()
        if self.unsubscribe is not None:
            self.unsubscribe()
        if self.is_initialized:
            self.ui.stop()
            self.is_initialized = False
        self.unregister_signal_handlers()


def add_abort_listener(
    signal: object, handler: Callable[[], None]
) -> Callable[[], None]:
    """Subscribe to an abort signal's ``abort`` event; returns an unsubscribe."""
    if signal is None:
        return lambda: None
    add_event_listener = getattr(signal, "add_event_listener", None)
    remove_event_listener = getattr(signal, "remove_event_listener", None)
    if add_event_listener is None:
        return lambda: None
    try:
        add_event_listener("abort", handler, True)
    except TypeError:
        add_event_listener("abort", handler)

    def unsubscribe() -> None:
        if remove_event_listener is not None:
            remove_event_listener("abort", handler)

    return unsubscribe


class ExtensionUIContextImpl:
    """``ExtensionUIContext`` backed by the interactive TUI.

    Mirrors the object literal in ``createExtensionUIContext``; protocol methods
    keep their camelCase names.
    """

    def __init__(self, mode: InteractiveMode) -> None:
        """绑定所属的交互模式实例。"""
        self._mode = mode

    async def select(
        self,
        title: str,
        options: list[str],
        opts: ExtensionUIDialogOptions | None = None,
    ) -> str | None:
        return await self._mode.show_extension_selector(title, options, opts)

    async def confirm(
        self, title: str, message: str, opts: ExtensionUIDialogOptions | None = None
    ) -> bool:
        return await self._mode.show_extension_confirm(title, message, opts)

    async def input(
        self,
        title: str,
        placeholder: str | None = None,
        opts: ExtensionUIDialogOptions | None = None,
    ) -> str | None:
        return await self._mode.show_extension_input(title, placeholder, opts)

    def notify(self, message: str, type: str | None = None) -> None:
        self._mode.show_extension_notify(message, type)

    def onTerminalInput(self, handler: Callable[[str], Any]) -> Callable[[], None]:  # noqa: N802 - ExtensionUIContext 协议方法
        return self._mode.add_extension_terminal_input_listener(handler)

    def setStatus(self, key: str, text: str | None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_extension_status(key, text)

    def setWorkingMessage(self, message: str | None = None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.working_message = message
        if self._mode.loading_animation:
            self._mode.loading_animation.set_message(
                message if message is not None else self._mode.default_working_message
            )

    def setWorkingVisible(self, visible: bool) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_working_visible(visible)

    def setWorkingIndicator(  # noqa: N802 - ExtensionUIContext 协议方法
        self, options: LoaderIndicatorOptions | None = None
    ) -> None:
        self._mode.set_working_indicator(options)

    def setHiddenThinkingLabel(self, label: str | None = None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_hidden_thinking_label(label)

    def setWidget(  # noqa: N802 - ExtensionUIContext 协议方法
        self, key: str, content: Any, options: ExtensionWidgetOptions | None = None
    ) -> None:
        self._mode.set_extension_widget(key, content, options)

    def setFooter(self, factory: Any) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_extension_footer(factory)

    def setHeader(self, factory: Any) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_extension_header(factory)

    def set_title(self, title: str) -> None:
        self._mode.ui.terminal.set_title(title)

    async def custom(self, factory: Any, options: dict[str, Any] | None = None) -> Any:
        return await self._mode.show_extension_custom(factory, options)

    def pasteToEditor(self, text: str) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.editor.handle_input(
            f"{BRACKETED_PASTE_START}{text}{BRACKETED_PASTE_END}"
        )

    def setEditorText(self, text: str) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.editor.set_text(text)

    def getEditorText(self) -> str:  # noqa: N802 - ExtensionUIContext 协议方法
        return self._mode._get_expanded_editor_text()

    async def editor(self, title: str, prefill: str | None = None) -> str | None:
        return await self._mode.show_extension_editor(title, prefill)

    def addAutocompleteProvider(self, factory: AutocompleteProviderFactory) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.autocomplete_provider_wrappers.append(factory)
        self._mode.setup_autocomplete_provider()

    def setEditorComponent(self, factory: EditorFactory | None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_custom_editor_component(factory)

    def getEditorComponent(self) -> EditorFactory | None:  # noqa: N802 - ExtensionUIContext 协议方法
        return self._mode.editor_component_factory

    @property
    def theme(self) -> Theme:
        return theme

    def getAllThemes(self) -> list[dict[str, Any]]:  # noqa: N802 - ExtensionUIContext 协议方法
        return get_available_themes_with_paths()

    def getTheme(self, name: str) -> Theme | None:  # noqa: N802 - ExtensionUIContext 协议方法
        return get_theme_by_name(name)

    def set_theme(self, theme_or_name: str | Theme) -> dict[str, Any]:
        if isinstance(theme_or_name, Theme):
            return cast(
                "dict[str, Any]",
                self._mode.theme_controller.set_theme_instance(theme_or_name),
            )
        result = self._mode.theme_controller.set_theme_name(theme_or_name)
        if (
            result.get("success")
            and self._mode.settings_manager.get_theme() != theme_or_name
        ):
            self._mode.settings_manager.set_theme(theme_or_name)
        return cast("dict[str, Any]", result)

    def getToolsExpanded(self) -> bool:  # noqa: N802 - ExtensionUIContext 协议方法
        return self._mode.tool_output_expanded

    def setToolsExpanded(self, expanded: bool) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_tools_expanded(expanded)
