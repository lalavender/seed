"""OAuth 登录对话框。"""

import asyncio
import sys
from collections.abc import Callable

from ai.oauth import OAuthDeviceCodeInfo, get_o_auth_providers
from ai.utils.abort_signal import AbortController, AbortSignal
from ui.tui import TUI, Container, Focusable, Input, Spacer, Text, get_keybindings

from ....utils.ansi import BEL, OSC8_CLOSE, OSC8_OPEN
from ....utils.open_browser import open_browser
from ..theme.theme import theme
from .dynamic_border import DynamicBorder
from .keybinding_hints import key_hint


class LoginDialogComponent(Container, Focusable):
    """Login dialog component - replaces editor during OAuth login flow."""

    def __init__(
        self,
        tui: TUI,
        provider_id: str,
        on_complete: Callable[..., None],
        provider_name_override: str | None = None,
        title_override: str | None = None,
    ) -> None:
        super().__init__()
        self.focused = False
        self.tui = tui
        self.on_complete = on_complete
        self.abortController = AbortController()
        self.inputResolver: Callable[[str], None] | None = None
        self.inputRejecter: Callable[[BaseException], None] | None = None

        provider_info = next(
            (p for p in get_o_auth_providers() if p.id == provider_id), None
        )
        provider_name = (
            provider_name_override
            or (provider_info.name if provider_info else "")
            or provider_id
        )
        title = (
            title_override
            if title_override is not None
            else f"Login to {provider_name}"
        )

        # Top border
        self.add_child(DynamicBorder())

        # Title
        self.add_child(Text(theme.fg("accent", theme.bold(title)), 1, 0))

        # Dynamic content area
        self.contentContainer = Container()
        self.add_child(self.contentContainer)

        # Input (always present, used when needed)
        self.input = Input()
        self.input.on_submit = self._on_input_submit  # type: ignore[reportAttributeAccessIssue]
        self.input.on_escape = self.cancel

        # Bottom border
        self.add_child(DynamicBorder())

    def _on_input_submit(self, _value: str = "") -> None:
        """提交输入框内容并唤醒等待中的 future。"""
        if self.inputResolver is not None:
            value = self.input.get_value()
            self.replace_input_with_submitted_text(value)
            self.inputResolver(value)
            self.inputResolver = None
            self.inputRejecter = None

    @property
    def signal(self) -> AbortSignal:
        return self.abortController.signal

    def replace_input_with_submitted_text(self, value: str) -> None:
        """把输入框替换为已提交文本的静态展示。"""
        self.contentContainer.children = [
            Text(f"> {value}", 0, 0) if child is self.input else child
            for child in self.contentContainer.children
        ]

    def cancel(self) -> None:
        """中止登录并拒绝等待中的输入。"""
        self.abortController.abort()
        if self.inputRejecter is not None:
            self.inputRejecter(RuntimeError("Login cancelled"))
            self.inputResolver = None
            self.inputRejecter = None
        self.on_complete(False, "Login cancelled")

    def show_auth(self, url: str, instructions: str | None = None) -> None:
        """Called by onAuth callback - show URL and optional instructions."""
        self.contentContainer.clear()
        self.contentContainer.add_child(Spacer(1))
        linked_url = f"{OSC8_OPEN}{url}{BEL}{url}{OSC8_CLOSE}"
        self.contentContainer.add_child(Text(theme.fg("accent", linked_url), 1, 0))

        click_hint = (
            "Cmd+click to open" if sys.platform == "darwin" else "Ctrl+click to open"
        )
        hyperlink = f"{OSC8_OPEN}{url}{BEL}{click_hint}{OSC8_CLOSE}"
        self.contentContainer.add_child(Text(theme.fg("dim", hyperlink), 1, 0))

        if instructions:
            self.contentContainer.add_child(Spacer(1))
            self.contentContainer.add_child(
                Text(theme.fg("warning", instructions), 1, 0)
            )

        open_browser(url)
        self.tui.request_render()

    def show_device_code(self, info: OAuthDeviceCodeInfo) -> None:
        """Called by onDeviceCode callback - show URL and user code."""
        self.contentContainer.clear()
        self.contentContainer.add_child(Spacer(1))
        linked_url = f"{OSC8_OPEN}{info['verificationUri']}{BEL}{info['verificationUri']}{OSC8_CLOSE}"
        self.contentContainer.add_child(Text(theme.fg("accent", linked_url), 1, 0))

        click_hint = (
            "Cmd+click to open" if sys.platform == "darwin" else "Ctrl+click to open"
        )
        hyperlink = f"{OSC8_OPEN}{info['verificationUri']}{BEL}{click_hint}{OSC8_CLOSE}"
        self.contentContainer.add_child(Text(theme.fg("dim", hyperlink), 1, 0))
        self.contentContainer.add_child(Spacer(1))
        self.contentContainer.add_child(
            Text(theme.fg("warning", f"Enter code: {info['userCode']}"), 1, 0)
        )

        self.tui.request_render()

    async def show_manual_input(self, prompt: str) -> str:
        """Show input for manual code/URL entry (for callback server providers)."""
        self.input.set_value("")
        self.contentContainer.add_child(Spacer(1))
        self.contentContainer.add_child(Text(theme.fg("dim", prompt), 1, 0))
        self.contentContainer.add_child(self.input)
        self.contentContainer.add_child(
            Text(f"({key_hint('tui.select.cancel', 'to cancel')})", 1, 0)
        )
        self.tui.request_render()

        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.inputResolver = future.set_result
        self.inputRejecter = future.set_exception
        return await future

    async def show_prompt(self, message: str, placeholder: str | None = None) -> str:
        """Called by onPrompt callback - show prompt and wait for input.

        Note: Does NOT clear content, appends to existing (preserves URL from showAuth).
        """
        self.contentContainer.add_child(Spacer(1))
        self.contentContainer.add_child(Text(theme.fg("text", message), 1, 0))
        if placeholder:
            self.contentContainer.add_child(
                Text(theme.fg("dim", f"e.g., {placeholder}"), 1, 0)
            )
        self.contentContainer.add_child(self.input)
        self.contentContainer.add_child(
            Text(
                f"({key_hint('tui.select.cancel', 'to cancel,')} {key_hint('tui.select.confirm', 'to submit')})",
                1,
                0,
            )
        )

        self.input.set_value("")
        self.tui.request_render()

        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.inputResolver = future.set_result
        self.inputRejecter = future.set_exception
        return await future

    def show_info(self, lines: list[str]) -> None:
        """Show informational text without prompting for input."""
        self.contentContainer.clear()
        self.contentContainer.add_child(Spacer(1))
        for line in lines:
            self.contentContainer.add_child(Text(line, 1, 0))
        self.contentContainer.add_child(Spacer(1))
        self.contentContainer.add_child(
            Text(f"({key_hint('tui.select.cancel', 'to close')})", 1, 0)
        )
        self.tui.request_render()

    def show_waiting(self, message: str) -> None:
        """Show waiting message (for polling flows like GitHub Copilot)."""
        self.contentContainer.add_child(Spacer(1))
        self.contentContainer.add_child(Text(theme.fg("dim", message), 1, 0))
        self.contentContainer.add_child(
            Text(f"({key_hint('tui.select.cancel', 'to cancel')})", 1, 0)
        )
        self.tui.request_render()

    def show_progress(self, message: str) -> None:
        """Called by onProgress callback."""
        self.contentContainer.add_child(Text(theme.fg("dim", message), 1, 0))
        self.tui.request_render()

    def handle_input(self, data: str) -> None:
        """优先处理取消键，其余输入交给输入框。"""
        kb = get_keybindings()

        if kb.matches(data, "tui.select.cancel"):
            self.cancel()
            return

        # Pass to input
        self.input.handle_input(data)
