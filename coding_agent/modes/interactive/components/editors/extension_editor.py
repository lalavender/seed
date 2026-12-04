"""调用外部编辑器编辑输入的组件。"""

import asyncio
import os
import subprocess
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from coding_agent.modes.interactive.theme.theme import get_editor_theme, theme
from coding_agent.utils.async_utils import start_background
from ui.tui import (
    Container,
    Editor,
    EditorOptions,
    Focusable,
    Spacer,
    Text,
    get_keybindings,
)

from ..layout.dynamic_border import DynamicBorder
from ..tool_ui.keybinding_hints import key_hint

if TYPE_CHECKING:
    from coding_agent.core.workspace import KeybindingsManager
    from ui.tui import TUI


class ExtensionEditorComponent(Container, Focusable):
    def __init__(
        self,
        tui: TUI,
        keybindings: KeybindingsManager,
        title: str,
        prefill: str | None,
        on_submit: Callable[[str], None],
        on_cancel: Callable[[], None],
        options: EditorOptions | None = None,
    ) -> None:
        super().__init__()

        self.tui = tui
        self.keybindings = keybindings
        self.onSubmitCallback = on_submit
        self.onCancelCallback = on_cancel
        self._focused = False

        # Add top border
        self.add_child(DynamicBorder())
        self.add_child(Spacer(1))

        # Add title
        self.add_child(Text(theme.fg("accent", title), 1, 0))
        self.add_child(Spacer(1))

        # Create editor
        self.editor = Editor(tui, get_editor_theme(), options)
        if prefill:
            self.editor.set_text(prefill)
        # Wire up Enter to submit (Shift+Enter for newlines, like the main editor)
        self.editor.set_on_submit(lambda text: self.onSubmitCallback(text))
        self.add_child(self.editor)

        self.add_child(Spacer(1))

        # Add hint
        has_external_editor = bool(os.environ.get("VISUAL") or os.environ.get("EDITOR"))
        hint = (
            key_hint("tui.select.confirm", "submit")
            + "  "
            + key_hint("tui.input.newLine", "newline")
            + "  "
            + key_hint("tui.select.cancel", "cancel")
            + (
                f"  {key_hint('app.editor.external', 'external editor')}"
                if has_external_editor
                else ""
            )
        )
        self.add_child(Text(hint, 1, 0))

        self.add_child(Spacer(1))

        # Add bottom border
        self.add_child(DynamicBorder())

    @property
    def focused(self) -> bool:
        return self._focused

    @focused.setter
    def focused(self, value: bool) -> None:
        self._focused = value
        self.editor.set_focused(value)

    def handle_input(self, key_data: str) -> None:
        kb = get_keybindings()
        # Escape or Ctrl+C to cancel
        if kb.matches(key_data, "tui.select.cancel"):
            self.onCancelCallback()
            return

        # External editor (app keybinding)
        if self.keybindings.matches(key_data, "app.editor.external"):
            start_background(self.open_external_editor())
            return

        # Forward to editor
        self.editor.handle_input(key_data)

    async def open_external_editor(self) -> None:
        editor_cmd = os.environ.get("VISUAL") or os.environ.get("EDITOR")
        if not editor_cmd:
            return

        current_text = self.editor.get_text()
        tmp_file = os.path.join(
            tempfile.gettempdir(), f"seed-extension-editor-{int(time.time() * 1000)}.md"
        )

        try:
            await asyncio.to_thread(
                Path(tmp_file).write_text, current_text, encoding="utf-8"
            )
            self.tui.stop()

            editor, *editor_args = editor_cmd.split(" ")
            print(
                f"Launching external editor: {editor_cmd}\nPi will resume when the editor exits.\n",
                end="",
            )

            # Do not block the event loop while the external editor owns the terminal:
            # the child inherits stdio and is awaited in a worker thread.
            status = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: self._spawn_editor(editor, [*editor_args, tmp_file]),
            )

            if status == 0:
                new_content = (
                    await asyncio.to_thread(Path(tmp_file).read_text, encoding="utf-8")
                ).removesuffix("\n")
                self.editor.set_text(new_content)
        finally:
            with suppress(OSError):
                os.unlink(tmp_file)
            self.tui.start()
            # Force full re-render since external editor uses alternate screen
            self.tui.request_render(True)

    def _spawn_editor(self, editor: str, args: list[str]) -> int | None:
        try:
            child = subprocess.Popen([editor, *args], shell=os.name == "nt")
        except OSError:
            return None
        return child.wait()
