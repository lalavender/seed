"""交互式 TUI 模式：输入、渲染、快捷键与扩展 UI。"""

import asyncio
import os
import posixpath
import re
import shlex
from collections.abc import Callable
from contextlib import suppress
from typing import (
    Any,
    Literal,
    NoReturn,
    cast,
)

import httpx

from agent.agent import Agent
from agent.harness.session import (
    SessionManager,
)
from ai.providers.openrouter_models import (
    cache_openrouter_models,
    fetch_openrouter_user_models,
)
from coding_agent.app_config import (
    APP_NAME,
    APP_TITLE,
    VERSION,
    get_agent_dir,
    get_changelog_path,
)
from coding_agent.core.agent_session import AgentSession
from coding_agent.core.extensions import (
    AutocompleteProviderFactory,
    EditorFactory,
    ExtensionContext,
    ExtensionRunner,
    ExtensionShortcut,
)
from coding_agent.core.package_manager import DefaultPackageManager
from coding_agent.core.resources import ResourceDiagnostic
from coding_agent.core.runtime import is_install_telemetry_enabled
from coding_agent.core.session import (
    AgentSessionRuntime,
)
from coding_agent.core.settings import SettingsManager
from coding_agent.core.workspace import (
    BUILTIN_SLASH_COMMANDS,
    AppKeybinding,
    FooterDataProvider,
    KeybindingsManager,
    SourceInfo,
)
from coding_agent.env import offline_mode_enabled
from coding_agent.keybinding_hints import (
    format_key_text,
    key_hint,
    key_text,
    raw_key_hint,
)
from coding_agent.theme import (
    ThemeColor,
    get_editor_theme,
    get_markdown_theme,
    on_theme_change,
    set_registered_themes,
    stop_theme_watcher,
    theme,
)
from coding_agent.utils.git import parse_git_url
from coding_agent.utils.paths import get_cwd_relative_path
from coding_agent.utils.tools_manager import ensure_tool
from coding_agent.utils.version import (
    check_for_new_release,
    get_new_entries,
    get_seed_user_agent,
    normalize_changelog_links,
    parse_changelog,
)
from ui.tui import (
    TUI,
    AutocompleteItem,
    AutocompleteProvider,
    CombinedAutocompleteProvider,
    Component,
    Container,
    EditorOptions,
    Loader,
    LoaderIndicatorOptions,
    Markdown,
    MarkdownTheme,
    ProcessTerminal,
    SlashCommand,
    Spacer,
    Text,
    fuzzy_filter,
    matches_key,
    set_keybindings,
)

from .components.custom_editor import CustomEditor
from .components.editors.extension_editor import ExtensionEditorComponent
from .components.editors.extension_input import ExtensionInputComponent
from .components.layout.countdown_timer import CountdownTimer
from .components.layout.dynamic_border import DynamicBorder
from .components.layout.footer import FooterComponent
from .components.messages.assistant_message import AssistantMessageComponent
from .components.messages.entry_renderers import set_entry_renderers
from .components.messages.transforms import set_markdown_transformer
from .components.selectors.extension_selector import ExtensionSelectorComponent
from .components.tool_ui.bash_execution import BashExecutionComponent
from .components.tool_ui.tool_execution import (
    ToolExecutionComponent,
)
from .interactive_mode_shared import (
    CompactionQueuedMessage,
    ExpandableText,
    InteractiveModeOptions,
    format_resume_command,
)
from .interactive_mode_surface import InteractiveModeSurface
from .model_search import ModelSearchItem, get_model_search_text
from .output_layout import set_output_pad
from .program_resume import report_program_resume
from .theme.theme_controller import InteractiveThemeController


class InteractiveModeCore(InteractiveModeSurface):
    """装配整个 TUI 对象树，并提供 run() 主循环。

    ``InteractiveMode`` 由四个文件按概念拼接而成，本类是最底层：
    ``interactive_mode_extensions.py`` 处理 agent 事件与斜杠命令分发，
    ``interactive_mode_commands.py`` 提供选择器与设置界面，
    ``interactive_mode.py`` 提供登录、导出等具体命令。
    """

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

        quiet_mode = self.settings_manager.get_quiet_startup_mode()
        if self.session.scopedModels and (
            self.options.get("verbose") or quiet_mode == "off"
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
        set_output_pad(self.settings_manager.get_output_pad())

        # 添加包含配置中按键绑定的标头（除非设置quiet）
        if self.options.get("verbose") or quiet_mode != "all":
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
            self.ui.set_title(f"{APP_TITLE} - {session_name} - {cwd_basename}")
        else:
            self.ui.set_title(f"{APP_TITLE} - {cwd_basename}")

    # ── 交互主循环：get_user_input → session.prompt（阻塞，但 UI 靠事件异步刷新） ──
    async def _refresh_openrouter_models(self) -> None:
        try:
            token = await self.session.modelRegistry.auth_storage.get_api_key(
                "openrouter"
            )
            if not token:
                return
            models = await fetch_openrouter_user_models(token)
            if models:
                cache_openrouter_models(
                    models, os.path.join(get_agent_dir(), "openrouter-models.json")
                )
                self.session.modelRegistry.refresh()
        except Exception:  # noqa: BLE001, S110
            return

    def _report_program_resume(self) -> None:
        command = format_resume_command(self.session_manager)
        if command:
            report_program_resume(shlex.split(command))

    async def run(self) -> None:
        """interactive mode运行入口"""
        await self.init()
        self._report_program_resume()
        asyncio.ensure_future(self._refresh_openrouter_models())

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
            or self.settings_manager.get_quiet_startup_mode() == "off"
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
        set_markdown_transformer(
            lambda text, surface: self.session.extensionRunner.transform_markdown(
                text, surface
            )
        )
        set_entry_renderers(self.session.extensionRunner.get_entry_renderers())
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

    def create_tool_component(
        self, name: str, tool_call_id: str, args: Any
    ) -> ToolExecutionComponent:
        """构造工具组件，图片显示选项在装配处一次性读取。"""
        return ToolExecutionComponent(
            name,
            tool_call_id,
            args,
            self.get_registered_tool_definition(name),
            self.ui,
            self.session_manager.get_cwd(),
            show_images=self.settings_manager.get_show_images(),
            image_width_cells=self.settings_manager.get_image_width_cells(),
        )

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
        self.default_editor.set_on_extension_shortcut(on_extension_shortcut)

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
