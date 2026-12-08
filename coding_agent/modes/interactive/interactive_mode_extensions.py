"""InteractiveMode 的运行时层：agent 事件、键位、斜杠命令分发。

订阅 agent 事件并把每类事件翻译成聊天区组件（``_handle_*_event``），装配键位
处理（``setup_key_handlers``），维护扩展提供的 UI（widget、footer、自定义编辑器、
``ExtensionUIContext`` 实现），并持有 ``_handle_slash_command`` 这条命令分发链。
进程信号、关闭流程与输入循环也在本文件。

TUI 对象树与 ``run()`` 在 ``interactive_mode_core.py``，选择器在
``interactive_mode_commands.py``，具体命令在 ``interactive_mode.py``。
"""

import asyncio
import math
import os
import signal as signal_module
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
    cast,
)

from ai.types import AssistantMessage, Message
from ai.utils.async_utils import iso_now
from coding_agent.app_config import (
    CONFIG_DIR_NAME,
)
from coding_agent.core.agent_session import parse_skill_block
from coding_agent.core.extensions import (
    EditorFactory,
    ExtensionUIContext,
    ExtensionUIDialogOptions,
    ExtensionWidgetOptions,
    ProjectTrustContext,
)
from coding_agent.core.runtime import create_compaction_summary_message
from coding_agent.core.settings import (
    has_trust_requiring_project_resources,
)
from coding_agent.core.workspace import (
    MissingSessionCwdError,
    format_missing_session_cwd_prompt,
)
from coding_agent.keybinding_hints import (
    key_text,
)
from coding_agent.theme import (
    get_editor_theme,
    theme,
)
from coding_agent.utils.clipboard import (
    extension_for_image_mime_type,
    read_clipboard_image,
)
from coding_agent.utils.shell import kill_tracked_detached_children
from coding_agent.utils.text import chalk
from ui.tui import (
    Component,
    Container,
    Loader,
    LoaderIndicatorOptions,
    OverlayOptions,
    Spacer,
    Text,
)

from .components.editors.extension_editor import ExtensionEditorComponent
from .components.editors.extension_input import ExtensionInputComponent
from .components.layout.countdown_timer import CountdownTimer
from .components.messages.assistant_message import AssistantMessageComponent
from .components.messages.branch_summary_message import BranchSummaryMessageComponent
from .components.messages.compaction_summary_message import (
    CompactionSummaryMessageComponent,
)
from .components.messages.custom_message import CustomMessageComponent
from .components.messages.skill_invocation_message import (
    SkillInvocationMessageComponent,
)
from .components.messages.user_message import UserMessageComponent
from .components.selectors.extension_selector import ExtensionSelectorComponent
from .components.tool_ui.bash_execution import BashExecutionComponent
from .components.tool_ui.tool_execution import (
    ToolExecutionComponent,
    get_tool_call_display_args,
)
from .program_status import report_program_status

if TYPE_CHECKING:
    pass


from .interactive_mode_core import InteractiveModeCore
from .interactive_mode_shared import (
    format_resume_command,
    is_expandable,
)
from .interactive_ui_context import ExtensionUIContextImpl


class InteractiveModeExtensions(InteractiveModeCore):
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
            for line in list(content)[: InteractiveModeExtensions.MAX_WIDGET_LINES]:
                container.add_child(Text(line, 1, 0))
            if len(content) > InteractiveModeExtensions.MAX_WIDGET_LINES:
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
        self.default_editor.set_on_extension_shortcut(None)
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
            editor_obj.set_on_submit(self.default_editor.on_submit)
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
            set_on_escape = getattr(editor_obj, "set_on_escape", None)
            if set_on_escape is not None:
                if not getattr(editor_obj, "on_escape", None):
                    set_on_escape(
                        lambda: (
                            self.default_editor.on_escape()
                            if self.default_editor.on_escape
                            else None
                        )
                    )
                set_on_ctrl_d = getattr(editor_obj, "set_on_ctrl_d", None)
                if set_on_ctrl_d is not None and not getattr(
                    editor_obj, "onCtrlD", None
                ):
                    set_on_ctrl_d(
                        lambda: (
                            self.default_editor.onCtrlD()
                            if self.default_editor.onCtrlD
                            else None
                        )
                    )
                set_on_paste_image = getattr(editor_obj, "set_on_paste_image", None)
                if set_on_paste_image is not None and not getattr(
                    editor_obj, "onPasteImage", None
                ):
                    set_on_paste_image(
                        lambda: (
                            self.default_editor.onPasteImage()
                            if self.default_editor.onPasteImage
                            else None
                        )
                    )
                set_on_extension_shortcut = getattr(
                    editor_obj, "set_on_extension_shortcut", None
                )
                if set_on_extension_shortcut is not None and not getattr(
                    editor_obj, "onExtensionShortcut", None
                ):
                    set_on_extension_shortcut(
                        lambda data: (
                            self.default_editor.onExtensionShortcut(data)
                            if self.default_editor.onExtensionShortcut
                            else False
                        )
                    )
                # Copy action handlers (clear, suspend, model switching, etc.)
                set_action_handler = getattr(editor_obj, "set_action_handler", None)
                if set_action_handler is not None:
                    for (
                        action,
                        handler,
                    ) in self.default_editor.get_action_handlers().items():
                        set_action_handler(action, handler)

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

        self.default_editor.set_on_escape(on_escape)

        # Register app action handlers
        self.default_editor.on_action("app.clear", lambda: self.handle_ctrl_c())
        self.default_editor.set_on_ctrl_d(lambda: self.handle_ctrl_d())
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
        self.ui.set_on_debug(lambda: self.handle_debug_command())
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

        self.default_editor.set_on_paste_image(on_paste_image)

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
        self.default_editor.set_on_submit(self._on_editor_submit)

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
        report_program_status("working", self.session_manager.get_session_name())
        self.pending_tools.clear()
        if self.settings_manager.get_show_terminal_progress():
            self.ui.set_progress(True)
        # Restore main escape handler if retry handler is still active
        # (retry success event fires later, but we need main handler now)
        if self.retry_escape_handler:
            self.default_editor.set_on_escape(self.retry_escape_handler)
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
                component = self.create_tool_component(
                    content["name"],
                    content["id"],
                    get_tool_call_display_args(content),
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
            component = self.create_tool_component(
                event.get("toolName"),
                event.get("toolCallId"),
                event.get("args"),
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
        messages = event.get("messages") or []
        last = next(
            (
                message
                for message in reversed(messages)
                if isinstance(message, dict) and message.get("role") == "assistant"
            ),
            None,
        )
        if last is not None and last.get("stopReason") == "error":
            report_program_status(
                "error", str(last.get("errorMessage") or "Error").splitlines()[0]
            )
        else:
            report_program_status("done", self.session_manager.get_session_name())
        if self.settings_manager.get_show_terminal_progress():
            self.ui.set_progress(False)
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
        self._report_program_resume()

        self.ui.request_render()

    def _handle_compaction_start_event(self, event: Any) -> None:
        if self.settings_manager.get_show_terminal_progress():
            self.ui.set_progress(True)
        # Keep editor active; submissions are queued during compaction.
        self.auto_compaction_escape_handler = self.default_editor.on_escape
        self.default_editor.set_on_escape(lambda: self.session.abortCompaction())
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
            self.ui.set_progress(False)
        if self.auto_compaction_escape_handler:
            self.default_editor.set_on_escape(self.auto_compaction_escape_handler)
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
        self.default_editor.set_on_escape(lambda: self.session.abortRetry())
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
            self.default_editor.set_on_escape(self.retry_escape_handler)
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
                        component = self.create_tool_component(
                            content["name"],
                            content["id"],
                            get_tool_call_display_args(content),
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
            await self.ui.drain_input(1000)
            self.stop()
            self._wake_input_loop()
            return

        # Interactive quit (Ctrl+D, Ctrl+C, /quit, extension shutdown()). Stop the
        # TUI before emitting shutdown events so extension UI cleanup cannot repaint
        # the final frame while the process is exiting.
        self.theme_controller.disable_auto_sync()
        await self.ui.drain_input(1000)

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
