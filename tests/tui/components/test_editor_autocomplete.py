"""Tests for Editor autocomplete."""

import asyncio
import time
from collections.abc import Callable

import pytest

from ui.tui.autocomplete import (
    AutocompleteItem,
    AutocompleteOptions,
    AutocompleteSuggestions,
    CompletionResult,
)
from ui.tui.components import editor as editor_module
from ui.tui.components.editor import Editor, EditorTheme
from ui.tui.text.ansi import strip_ansi

UP = "\x1b[A"
DOWN = "\x1b[B"
LEFT = "\x1b[D"
ENTER = "\r"
TAB = "\t"
ESCAPE = "\x1b"


class FakeTerminal:
    def __init__(self, rows: int = 24) -> None:
        self.rows = rows
        self.columns = 80


class FakeTUI:
    def __init__(self, rows: int = 24) -> None:
        self.terminal = FakeTerminal(rows)
        self.render_requests = 0

    def request_render(self, force: bool = False) -> None:
        self.render_requests += 1

    def terminal_size(self) -> tuple[int, int]:
        return self.terminal.columns, self.terminal.rows


THEME = EditorTheme(border_color=lambda text: text)


def make_editor(rows: int = 24) -> Editor:
    return Editor(FakeTUI(rows), THEME)


def type_text(editor: Editor, text: str) -> None:
    for char in text:
        editor.handle_input(char)


def screen(editor: Editor, width: int = 40) -> list[str]:
    return [strip_ansi(line).rstrip() for line in editor.render(width)]


def apply_completion(
    lines: list[str],
    cursor_line: int,
    cursor_col: int,
    item: AutocompleteItem,
    prefix: str,
) -> CompletionResult:
    """Replace the typed prefix with the item value (upstream test helper)."""
    line = lines[cursor_line]
    before = line[: cursor_col - len(prefix)]
    after = line[cursor_col:]
    new_lines = list(lines)
    new_lines[cursor_line] = f"{before}{item.value}{after}"
    return CompletionResult(
        lines=new_lines,
        cursor_line=cursor_line,
        cursor_col=cursor_col - len(prefix) + len(item.value),
    )


class SyncProvider:
    """Records requests and returns suggestions synchronously."""

    trigger_characters: list[str] | None = None

    def __init__(
        self,
        make: Callable[[str], AutocompleteSuggestions | None],
        should_trigger_file_completion: bool | None = None,
    ) -> None:
        self.calls: list[dict[str, object]] = []
        self._make = make
        if should_trigger_file_completion is not None:
            self.should_trigger_file_completion = lambda lines, line, col: (  # type: ignore[method-assign]
                should_trigger_file_completion
            )

    def get_suggestions(
        self,
        lines: list[str],
        cursor_line: int,
        cursor_col: int,
        options: AutocompleteOptions | None = None,
    ) -> AutocompleteSuggestions | None:
        text = lines[cursor_line][:cursor_col]
        self.calls.append(
            {
                "text": text,
                "line": cursor_line,
                "col": cursor_col,
                "force": options.force if options is not None else False,
            }
        )
        return self._make(text)

    def apply_completion(
        self,
        lines: list[str],
        cursor_line: int,
        cursor_col: int,
        item: AutocompleteItem,
        prefix: str,
    ) -> CompletionResult:
        return apply_completion(lines, cursor_line, cursor_col, item, prefix)


class AsyncProvider(SyncProvider):
    """Same contract, but ``getSuggestions`` is a coroutine."""

    def __init__(
        self,
        make: Callable[[str], AutocompleteSuggestions | None],
        delay: Callable[[str], float] | None = None,
    ) -> None:
        super().__init__(make)
        self._delay = delay or (lambda text: 0.0)

    async def get_suggestions(  # type: ignore[override]
        self,
        lines: list[str],
        cursor_line: int,
        cursor_col: int,
        options: AutocompleteOptions | None = None,
    ) -> AutocompleteSuggestions | None:
        text = lines[cursor_line][:cursor_col]
        self.calls.append({"text": text, "line": cursor_line, "col": cursor_col})
        delay = self._delay(text)
        if delay > 0:
            await asyncio.sleep(delay)
        return self._make(text)


def slash_suggestions(*names: str) -> Callable[[str], AutocompleteSuggestions | None]:
    def make(text: str) -> AutocompleteSuggestions | None:
        if not text.startswith("/"):
            return None
        prefix = text
        items = [
            AutocompleteItem(value=name, label=name)
            for name in names
            if name.startswith(prefix) or prefix == "/"
        ]
        if not items:
            return None
        return AutocompleteSuggestions(items=items, prefix=prefix)

    return make


def token_suggestions(symbol: str) -> Callable[[str], AutocompleteSuggestions | None]:
    def make(text: str) -> AutocompleteSuggestions | None:
        token = text.rsplit(" ", 1)[-1]
        if not token.startswith(symbol):
            return None
        return AutocompleteSuggestions(
            items=[
                AutocompleteItem(value=f"{token}/match", label=f"{token}/match"),
            ],
            prefix=token,
        )

    return make


def wait_for(condition: Callable[[], bool], timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return False


def wait_for_autocomplete(editor: Editor) -> bool:
    def check() -> bool:
        editor.render(40)  # drains results delivered by the worker loop
        return editor.is_showing_autocomplete()

    return wait_for(check)


# ----------------------------------------------------------------------
# Triggering
# ----------------------------------------------------------------------


def test_provider_triggered_on_slash_without_debounce():
    provider = SyncProvider(slash_suggestions("/alpha", "/beta"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    editor.handle_input("/")

    assert editor.is_showing_autocomplete()
    assert provider.calls == [{"text": "/", "line": 0, "col": 1, "force": False}]
    lines = screen(editor)
    assert lines[2] == "─" * 40  # bottom border
    assert lines[3].startswith("→ /alpha")


def test_typing_letters_requeries_with_updated_prefix():
    provider = SyncProvider(
        lambda text: AutocompleteSuggestions(
            items=[AutocompleteItem(value="/help", label="/help")]
            if text == "/h"
            else [
                AutocompleteItem(value="/alpha", label="/alpha"),
                AutocompleteItem(value="/help", label="/help"),
            ],
            prefix=text,
        )
    )
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    editor.handle_input("/")
    editor.handle_input("h")

    assert provider.calls[-1]["text"] == "/h"
    content = "\n".join(screen(editor))
    assert "/help" in content
    assert "/alpha" not in content


def test_custom_trigger_characters_from_provider(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(editor_module, "ATTACHMENT_AUTOCOMPLETE_DEBOUNCE_MS", 0)
    provider = SyncProvider(token_suggestions("$"))
    provider.trigger_characters = ["$"]
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    type_text(editor, "x $")

    assert editor.is_showing_autocomplete()
    assert provider.calls[-1]["text"] == "x $"


def test_debounce_coalesces_attachment_typing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(editor_module, "ATTACHMENT_AUTOCOMPLETE_DEBOUNCE_MS", 120)
    provider = SyncProvider(token_suggestions("@"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    type_text(editor, "@ab")

    assert provider.calls == []  # still inside the debounce window
    assert wait_for_autocomplete(editor)
    assert [call["text"] for call in provider.calls] == ["@ab"]


def test_debounce_cancel_drops_pending_request(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(editor_module, "ATTACHMENT_AUTOCOMPLETE_DEBOUNCE_MS", 100)
    provider = SyncProvider(token_suggestions("@"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    editor.handle_input("@")
    editor.cancel_autocomplete()
    time.sleep(0.2)

    assert provider.calls == []


# ----------------------------------------------------------------------
# Rendering and selection
# ----------------------------------------------------------------------


def test_menu_renders_below_editor_and_respects_max_visible(
    monkeypatch: pytest.MonkeyPatch,
):
    provider = SyncProvider(slash_suggestions("/a", "/b", "/c", "/d", "/e"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)
    editor.set_autocomplete_max_visible(3)

    editor.handle_input("/")
    lines = screen(editor)

    assert lines[0] == "─" * 40
    assert lines[1].startswith("/")
    assert lines[2] == "─" * 40
    menu = lines[3:]
    assert len(menu) == 4  # 3 visible items + scroll info
    assert menu[0].startswith("→ /a")
    assert menu[1].startswith("  /b")
    assert menu[2].startswith("  /c")
    assert "(1/5)" in menu[3]


def test_selection_moves_with_up_and_down():
    provider = SyncProvider(slash_suggestions("/alpha", "/beta", "/gamma"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)
    editor.handle_input("/")

    editor.handle_input(DOWN)
    content = "\n".join(screen(editor))
    assert "→ /beta" in content
    assert "→ /alpha" not in content

    editor.handle_input(UP)
    content = "\n".join(screen(editor))
    assert "→ /alpha" in content


def test_editor_scrolling_stays_intact_with_menu():
    editor = make_editor(rows=24)  # 7 visible content lines
    provider = SyncProvider(
        lambda text: AutocompleteSuggestions(
            items=[
                AutocompleteItem(value="dist/", label="dist/"),
                AutocompleteItem(value="docs/", label="docs/"),
            ],
            prefix=text,
        ),
        should_trigger_file_completion=True,
    )
    editor.set_autocomplete_provider(provider)
    editor.set_text("\n".join(f"line {i}" for i in range(20)))
    editor.handle_input(TAB)

    lines = screen(editor)
    assert lines[0].startswith("─── ↑ 13 more")
    assert len([line for line in lines if line.startswith("line ")]) == 7
    assert lines[-2].startswith("→ dist/")
    assert lines[-1].startswith("  docs/")


# ----------------------------------------------------------------------
# Applying suggestions
# ----------------------------------------------------------------------


def test_tab_applies_selected_item():
    provider = SyncProvider(slash_suggestions("/alpha", "/beta"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)
    editor.handle_input("/")
    editor.handle_input(DOWN)

    editor.handle_input(TAB)

    assert editor.get_text() == "/beta"
    assert not editor.is_showing_autocomplete()


def test_enter_applies_attachment_completion_without_submitting(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(editor_module, "ATTACHMENT_AUTOCOMPLETE_DEBOUNCE_MS", 0)
    provider = SyncProvider(token_suggestions("@"))
    editor = make_editor()
    submitted: list[str] = []
    editor.set_on_submit(submitted.append)
    editor.set_autocomplete_provider(provider)

    editor.handle_input("@")
    editor.handle_input(ENTER)

    assert editor.get_text() == "@/match"
    assert submitted == []
    assert not editor.is_showing_autocomplete()


def test_enter_applies_slash_command_then_submits():
    provider = SyncProvider(slash_suggestions("/alpha"))
    editor = make_editor()
    submitted: list[str] = []
    editor.set_on_submit(submitted.append)
    editor.set_autocomplete_provider(provider)

    editor.handle_input("/")
    editor.handle_input(ENTER)

    assert submitted == ["/alpha"]
    assert editor.get_text() == ""


def test_escape_cancels_menu():
    provider = SyncProvider(slash_suggestions("/alpha"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)
    editor.handle_input("/")

    editor.handle_input(ESCAPE)

    assert not editor.is_showing_autocomplete()
    assert "→ /alpha" not in "\n".join(screen(editor))


def test_cursor_move_refreshes_or_closes_menu():
    provider = SyncProvider(slash_suggestions("/alpha"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)
    editor.handle_input("/")
    assert editor.is_showing_autocomplete()

    editor.handle_input(LEFT)  # cursor to col 0, prefix is no longer "/"

    assert not editor.is_showing_autocomplete()


def test_completion_survives_menu_close_on_set_text():
    provider = SyncProvider(slash_suggestions("/alpha"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)
    editor.handle_input("/")
    assert editor.is_showing_autocomplete()

    editor.set_text("other")

    assert not editor.is_showing_autocomplete()
    assert editor.get_text() == "other"


def test_tab_forces_autocomplete_and_auto_applies_single_item():
    provider = SyncProvider(
        lambda text: (
            AutocompleteSuggestions(
                items=[AutocompleteItem(value="dist/", label="dist/")], prefix=text
            )
            if text == "di"
            else None
        ),
        should_trigger_file_completion=True,
    )
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    type_text(editor, "di")
    assert not editor.is_showing_autocomplete()

    editor.handle_input(TAB)

    assert provider.calls[-1]["force"] is True
    assert editor.get_text() == "dist/"
    assert not editor.is_showing_autocomplete()


def test_tab_force_with_multiple_items_shows_menu():
    provider = SyncProvider(
        lambda text: AutocompleteSuggestions(
            items=[
                AutocompleteItem(value="dist/", label="dist/"),
                AutocompleteItem(value="docs/", label="docs/"),
            ],
            prefix=text,
        ),
        should_trigger_file_completion=True,
    )
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    type_text(editor, "di")
    editor.handle_input(TAB)

    assert editor.get_text() == "di"
    assert editor.is_showing_autocomplete()
    content = "\n".join(screen(editor))
    assert "dist/" in content
    assert "docs/" in content


def test_should_trigger_file_completion_can_veto_force():
    provider = SyncProvider(
        slash_suggestions("/alpha"), should_trigger_file_completion=False
    )
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    type_text(editor, "di")
    editor.handle_input(TAB)

    assert provider.calls == []
    assert not editor.is_showing_autocomplete()


# ----------------------------------------------------------------------
# Async providers
# ----------------------------------------------------------------------


def test_async_provider_shows_menu():
    provider = AsyncProvider(slash_suggestions("/alpha", "/beta"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    editor.handle_input("/")

    assert wait_for_autocomplete(editor)
    assert "→ /alpha" in "\n".join(screen(editor))


def test_async_stale_results_are_dropped(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(editor_module, "ATTACHMENT_AUTOCOMPLETE_DEBOUNCE_MS", 0)

    def make(text: str) -> AutocompleteSuggestions:
        suffix = "OLD" if text == "@a" else "NEW"
        return AutocompleteSuggestions(
            items=[
                AutocompleteItem(value=f"{text}-{suffix}", label=f"{text}-{suffix}")
            ],
            prefix=text,
        )

    provider = AsyncProvider(make, delay=lambda text: 0.2 if text == "@a" else 0.0)
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    editor.handle_input("@")
    editor.handle_input("a")
    editor.handle_input("b")

    assert wait_for_autocomplete(editor)
    content = "\n".join(screen(editor))
    assert "@ab-NEW" in content

    # The slower, older request must never replace the newer suggestions.
    time.sleep(0.3)
    editor.render(40)
    content = "\n".join(screen(editor))
    assert "@ab-NEW" in content
    assert "@a-OLD" not in content


def test_provider_failure_cancels_request():
    class FailingProvider(SyncProvider):
        def get_suggestions(self, lines, cursor_line, cursor_col, options=None):  # type: ignore[override]
            raise RuntimeError("boom")

    editor = make_editor()
    editor.set_autocomplete_provider(FailingProvider(slash_suggestions("/alpha")))

    editor.handle_input("/")

    assert not editor.is_showing_autocomplete()
    assert editor.get_text() == "/"


def test_provider_can_return_no_suggestions():
    provider = SyncProvider(lambda text: None)
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    editor.handle_input("/")

    assert provider.calls  # it was asked
    assert not editor.is_showing_autocomplete()


def test_default_trigger_characters_include_at_and_hash(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(editor_module, "ATTACHMENT_AUTOCOMPLETE_DEBOUNCE_MS", 0)
    provider = SyncProvider(token_suggestions("#"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)

    editor.handle_input("#")

    assert editor.is_showing_autocomplete()
    assert provider.calls[-1]["text"] == "#"


def test_provider_change_resets_custom_trigger_characters(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(editor_module, "ATTACHMENT_AUTOCOMPLETE_DEBOUNCE_MS", 0)
    custom = SyncProvider(token_suggestions("$"))
    custom.trigger_characters = ["$"]
    editor = make_editor()
    editor.set_autocomplete_provider(custom)
    editor.handle_input("$")
    assert editor.is_showing_autocomplete()

    calls_to_custom = len(custom.calls)
    replacement = SyncProvider(token_suggestions("$"))
    editor.set_autocomplete_provider(replacement)
    editor.handle_input("x")
    editor.handle_input(" ")
    editor.handle_input("$")

    assert not editor.is_showing_autocomplete()
    assert replacement.calls == []
    assert len(custom.calls) == calls_to_custom


def test_backspacing_slash_closes_menu(monkeypatch: pytest.MonkeyPatch):
    provider = SyncProvider(slash_suggestions("/alpha"))
    editor = make_editor()
    editor.set_autocomplete_provider(provider)
    editor.handle_input("/")
    assert editor.is_showing_autocomplete()

    editor.handle_input("\x7f")  # Backspace

    assert editor.get_text() == ""
    assert not editor.is_showing_autocomplete()


def test_best_match_prefers_exact_then_prefix():
    items = [
        AutocompleteItem(value="/alpha", label="/alpha"),
        AutocompleteItem(value="/beta", label="/beta"),
    ]
    assert editor_module._get_best_autocomplete_match_index(items, "/beta") == 1
    assert editor_module._get_best_autocomplete_match_index(items, "/a") == 0
    assert editor_module._get_best_autocomplete_match_index(items, "/zz") == -1
    assert editor_module._get_best_autocomplete_match_index(items, "") == -1
