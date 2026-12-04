"""Single-line text input component with horizontal scrolling."""

from collections.abc import Callable
from dataclasses import dataclass

from ..component import CURSOR_MARKER, Component, Focusable
from ..input.keybindings import get_keybindings
from ..input.keys import decode_kitty_printable
from ..text.graphemes import graphemes
from ..text.kill_ring import KillRing, PushOptions
from ..text.slice import slice_by_column
from ..text.undo_stack import UndoStack
from ..text.width import visible_width
from ..text.word_navigation import (
    find_word_backward,
    find_word_forward,
    is_whitespace_char,
)

PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"


@dataclass(slots=True)
class InputState:
    """Text and cursor position captured for undo."""

    value: str
    cursor: int


class Input(Component, Focusable):
    """Single-line text input with horizontal scrolling."""

    def __init__(self) -> None:
        """Create an empty input with its associated editing state."""
        self.value = ""
        self.cursor = 0
        self._submit_listeners: list[Callable[[str], None]] = []
        self._escape_listeners: list[Callable[[], None]] = []
        self._focus_state: list[bool] = [False]

        self._paste_buffer = ""
        self._is_in_paste = False

        self._kill_ring = KillRing()
        self._last_action: str | None = None
        self._undo_stack: UndoStack[InputState] = UndoStack()

    @property
    def focused(self) -> bool:
        """Whether the input currently receives focus."""
        return self._focus_state[0]

    @focused.setter
    def focused(self, focused: bool) -> None:
        self._focus_state[0] = focused

    def set_focused(self, focused: bool) -> None:
        """Update focus state."""
        self._focus_state[0] = focused

    @property
    def on_submit(self) -> Callable[[str], None] | None:
        """Current submit listener, if any."""
        return self._submit_listeners[0] if self._submit_listeners else None

    def set_on_submit(self, listener: Callable[[str], None] | None) -> None:
        """Replace the submit listener."""
        self._submit_listeners = [listener] if listener is not None else []

    @property
    def on_escape(self) -> Callable[[], None] | None:
        """Current escape listener, if any."""
        return self._escape_listeners[0] if self._escape_listeners else None

    def set_on_escape(self, listener: Callable[[], None] | None) -> None:
        """Replace the escape listener."""
        self._escape_listeners = [listener] if listener is not None else []

    def get_value(self) -> str:
        return self.value

    def set_value(self, value: str) -> None:
        self.value = value
        self.cursor = min(self.cursor, len(value))

    # ------------------------------------------------------------------
    # Input handling
    # ------------------------------------------------------------------

    def handle_input(self, data: str) -> None:
        if PASTE_START in data:
            self._is_in_paste = True
            self._paste_buffer = ""
            data = data.replace(PASTE_START, "")

        if self._is_in_paste:
            self._paste_buffer += data
            end_index = self._paste_buffer.find(PASTE_END)
            if end_index != -1:
                paste_content = self._paste_buffer[:end_index]
                self.handle_paste(paste_content)
                self._is_in_paste = False
                remaining = self._paste_buffer[end_index + len(PASTE_END) :]
                self._paste_buffer = ""
                if remaining:
                    self.handle_input(remaining)
            return

        kb = get_keybindings()

        if kb.matches(data, "tui.select.cancel"):
            for listener in self._escape_listeners:
                listener()
            return

        if kb.matches(data, "tui.editor.undo"):
            self.undo()
            return

        if kb.matches(data, "tui.input.submit") or data == "\n":
            for listener in self._submit_listeners:
                listener(self.value)
            return

        if kb.matches(data, "tui.editor.deleteCharBackward"):
            self.handle_backspace()
            return

        if kb.matches(data, "tui.editor.deleteCharForward"):
            self.handle_forward_delete()
            return

        if kb.matches(data, "tui.editor.deleteWordBackward"):
            self.delete_word_backwards()
            return

        if kb.matches(data, "tui.editor.deleteWordForward"):
            self.delete_word_forward()
            return

        if kb.matches(data, "tui.editor.deleteToLineStart"):
            self.delete_to_line_start()
            return

        if kb.matches(data, "tui.editor.deleteToLineEnd"):
            self.delete_to_line_end()
            return

        if kb.matches(data, "tui.editor.yank"):
            self.yank()
            return
        if kb.matches(data, "tui.editor.yankPop"):
            self.yank_pop()
            return

        if kb.matches(data, "tui.editor.cursorLeft"):
            self._last_action = None
            if self.cursor > 0:
                before = graphemes(self.value[: self.cursor])
                self.cursor -= len(before[-1]) if before else 1
            return

        if kb.matches(data, "tui.editor.cursorRight"):
            self._last_action = None
            if self.cursor < len(self.value):
                after = graphemes(self.value[self.cursor :])
                self.cursor += len(after[0]) if after else 1
            return

        if kb.matches(data, "tui.editor.cursorLineStart"):
            self._last_action = None
            self.cursor = 0
            return

        if kb.matches(data, "tui.editor.cursorLineEnd"):
            self._last_action = None
            self.cursor = len(self.value)
            return

        if kb.matches(data, "tui.editor.cursorWordLeft"):
            self.move_word_backwards()
            return

        if kb.matches(data, "tui.editor.cursorWordRight"):
            self.move_word_forwards()
            return

        kitty_printable = decode_kitty_printable(data)
        if kitty_printable is not None:
            self.insert_character(kitty_printable)
            return

        has_control_chars = any(
            ord(ch) < 32 or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F for ch in data
        )
        if not has_control_chars:
            self.insert_character(data)

    def insert_character(self, char: str) -> None:
        if is_whitespace_char(char) or self._last_action != "type-word":
            self.push_undo()
        self._last_action = "type-word"
        self.value = self.value[: self.cursor] + char + self.value[self.cursor :]
        self.cursor += len(char)

    def handle_backspace(self) -> None:
        self._last_action = None
        if self.cursor > 0:
            self.push_undo()
            before = graphemes(self.value[: self.cursor])
            grapheme_length = len(before[-1]) if before else 1
            self.value = (
                self.value[: self.cursor - grapheme_length] + self.value[self.cursor :]
            )
            self.cursor -= grapheme_length

    def handle_forward_delete(self) -> None:
        self._last_action = None
        if self.cursor < len(self.value):
            self.push_undo()
            after = graphemes(self.value[self.cursor :])
            grapheme_length = len(after[0]) if after else 1
            self.value = (
                self.value[: self.cursor] + self.value[self.cursor + grapheme_length :]
            )

    def delete_to_line_start(self) -> None:
        if self.cursor == 0:
            return
        self.push_undo()
        deleted = self.value[: self.cursor]
        self._kill_ring.push(
            deleted, PushOptions(prepend=True, accumulate=self._last_action == "kill")
        )
        self._last_action = "kill"
        self.value = self.value[self.cursor :]
        self.cursor = 0

    def delete_to_line_end(self) -> None:
        if self.cursor >= len(self.value):
            return
        self.push_undo()
        deleted = self.value[self.cursor :]
        self._kill_ring.push(
            deleted, PushOptions(prepend=False, accumulate=self._last_action == "kill")
        )
        self._last_action = "kill"
        self.value = self.value[: self.cursor]

    def delete_word_backwards(self) -> None:
        if self.cursor == 0:
            return
        was_kill = self._last_action == "kill"
        self.push_undo()
        old_cursor = self.cursor
        self.move_word_backwards()
        delete_from = self.cursor
        self.cursor = old_cursor
        deleted = self.value[delete_from : self.cursor]
        self._kill_ring.push(deleted, PushOptions(prepend=True, accumulate=was_kill))
        self._last_action = "kill"
        self.value = self.value[:delete_from] + self.value[self.cursor :]
        self.cursor = delete_from

    def delete_word_forward(self) -> None:
        if self.cursor >= len(self.value):
            return
        was_kill = self._last_action == "kill"
        self.push_undo()
        old_cursor = self.cursor
        self.move_word_forwards()
        delete_to = self.cursor
        self.cursor = old_cursor
        deleted = self.value[self.cursor : delete_to]
        self._kill_ring.push(deleted, PushOptions(prepend=False, accumulate=was_kill))
        self._last_action = "kill"
        self.value = self.value[: self.cursor] + self.value[delete_to:]

    def yank(self) -> None:
        text = self._kill_ring.peek()
        if not text:
            return
        self.push_undo()
        self.value = self.value[: self.cursor] + text + self.value[self.cursor :]
        self.cursor += len(text)
        self._last_action = "yank"

    def yank_pop(self) -> None:
        if self._last_action != "yank" or len(self._kill_ring) <= 1:
            return
        self.push_undo()
        prev_text = self._kill_ring.peek() or ""
        self.value = (
            self.value[: self.cursor - len(prev_text)] + self.value[self.cursor :]
        )
        self.cursor -= len(prev_text)
        self._kill_ring.rotate()
        text = self._kill_ring.peek() or ""
        self.value = self.value[: self.cursor] + text + self.value[self.cursor :]
        self.cursor += len(text)
        self._last_action = "yank"

    def push_undo(self) -> None:
        self._undo_stack.push(InputState(self.value, self.cursor))

    def undo(self) -> None:
        snapshot = self._undo_stack.pop()
        if snapshot is None:
            return
        self.value = snapshot.value
        self.cursor = snapshot.cursor
        self._last_action = None

    def move_word_backwards(self) -> None:
        if self.cursor == 0:
            return
        self._last_action = None
        self.cursor = find_word_backward(self.value, self.cursor)

    def move_word_forwards(self) -> None:
        if self.cursor >= len(self.value):
            return
        self._last_action = None
        self.cursor = find_word_forward(self.value, self.cursor)

    def handle_paste(self, pasted_text: str) -> None:
        self._last_action = None
        self.push_undo()
        clean_text = (
            pasted_text.replace("\r\n", "")
            .replace("\r", "")
            .replace("\n", "")
            .replace("\t", "    ")
        )
        self.value = self.value[: self.cursor] + clean_text + self.value[self.cursor :]
        self.cursor += len(clean_text)

    def invalidate(self) -> None:
        """No cached state."""

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def render(self, width: int) -> list[str]:
        prompt = "> "
        if width <= len(prompt):
            return [prompt[: max(0, width)]]
        available_width = width - len(prompt)

        visible_text = ""
        cursor_display = self.cursor
        total_width = visible_width(self.value)

        if total_width < available_width:
            visible_text = self.value
        else:
            scroll_width = (
                available_width - 1
                if self.cursor == len(self.value)
                else available_width
            )
            cursor_col = visible_width(self.value[: self.cursor])
            if scroll_width > 0:
                half_width = scroll_width // 2
                if cursor_col < half_width:
                    start_col = 0
                elif cursor_col > total_width - half_width:
                    start_col = max(0, total_width - scroll_width)
                else:
                    start_col = max(0, cursor_col - half_width)
                visible_text = slice_by_column(
                    self.value, start_col, scroll_width, True
                )
                before_cursor = slice_by_column(
                    self.value, start_col, max(0, cursor_col - start_col), True
                )
                cursor_display = len(before_cursor)
            else:
                visible_text = ""
                cursor_display = 0

        after = graphemes(visible_text[cursor_display:])
        cursor_grapheme = after[0] if after else " "
        before_cursor = visible_text[:cursor_display]
        after_cursor = visible_text[cursor_display + len(cursor_grapheme) :]

        marker = CURSOR_MARKER if self.focused else ""
        cursor_char = f"\x1b[7m{cursor_grapheme}\x1b[27m"
        text_with_cursor = before_cursor + marker + cursor_char + after_cursor

        visual_length = visible_width(text_with_cursor)
        padding = " " * max(0, available_width - visual_length)
        return [prompt + text_with_cursor + padding]
