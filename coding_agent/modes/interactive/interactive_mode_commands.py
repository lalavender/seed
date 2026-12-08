"""InteractiveMode 的选择器与浮层层。

负责所有以“盖住编辑器”方式呈现的交互：设置、模型、会话树、会话列表、信任、
登录方式选择器，以及排队消息的编辑与重挂、错误/警告横条、工具输出与思考块的
展开状态。``show_selector`` 是所有浮层的统一入口。

具体命令实现在 ``interactive_mode.py``，agent 事件与命令分发在
``interactive_mode_extensions.py``。
"""

import asyncio
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    cast,
)

from agent.harness.session import (
    SessionManager,
    list_sessions_for_cwd,
    list_sessions_from_dir,
)
from ai.types import AssistantMessage
from coding_agent.app_config import (
    APP_NAME,
)
from coding_agent.core.model_resolution import (
    find_exact_model_reference_match,
    resolve_model_scope,
)
from coding_agent.core.settings import (
    ProjectTrustStore,
    format_http_idle_timeout_ms,
    has_trust_requiring_project_resources,
)
from coding_agent.core.workspace import (
    MissingSessionCwdError,
    get_sessions_dir,
    uses_default_session_dir,
)
from coding_agent.keybinding_hints import (
    key_text,
)
from coding_agent.theme import (
    get_available_themes,
    theme,
)
from coding_agent.utils.version import (
    LatestRelease,
)
from ui.tui import (
    DefaultTextStyle,
    Loader,
    Markdown,
    Spacer,
    Text,
    TruncatedText,
    get_capabilities,
    hyperlink,
)

from .components.layout.dynamic_border import DynamicBorder
from .components.messages.assistant_message import AssistantMessageComponent
from .components.selectors.extension_selector import ExtensionSelectorComponent
from .components.selectors.model_selector import ModelSelectorComponent
from .components.selectors.oauth_selector import (
    AuthSelectorProvider,
    OAuthSelectorComponent,
)
from .components.selectors.scoped_models_selector import ScopedModelsSelectorComponent
from .components.selectors.session_selector import SessionSelectorComponent
from .components.selectors.settings_selector import SettingsSelectorComponent
from .components.selectors.tree_selector import FilterMode, TreeSelectorComponent
from .components.selectors.trust_selector import TrustSelectorComponent
from .components.selectors.user_message_selector import UserMessageSelectorComponent
from .components.tool_ui.tool_execution import (
    ToolExecutionComponent,
)

if TYPE_CHECKING:
    pass


from .interactive_mode_extensions import InteractiveModeExtensions
from .interactive_mode_shared import (
    ANTHROPIC_SUBSCRIPTION_AUTH_WARNING,
    BEDROCK_PROVIDER_ID,
    is_anthropic_subscription_auth_key,
    is_api_key_login_provider,
    is_expandable,
)


class InteractiveModeCommands(InteractiveModeExtensions):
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
                    "outputPad": self.settings_manager.get_output_pad(),
                    "sessionShareDestination": self.settings_manager.get_session_share_destination(),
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
                    "onSessionShareDestinationChange": lambda destination: (
                        self.settings_manager.set_session_share_destination(destination)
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
                    self.default_editor.set_on_escape(
                        lambda: self.session.abortBranchSummary()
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
                    self.default_editor.set_on_escape(original_on_escape)

            def on_cancel() -> None:
                done()
                self.ui.request_render()

            def on_label_change(entry_id: str, label: str | None) -> None:
                self.session_manager.append_label_change(entry_id, label)
                self.ui.request_render()

            selector = TreeSelectorComponent(
                tree,
                real_leaf_id,
                self.ui.terminal_size()[1],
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
