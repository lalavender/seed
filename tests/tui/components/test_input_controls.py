"""Tests for Input, Loader, SelectList and SettingsList components."""

from dataclasses import dataclass

from ui.tui.component import CURSOR_MARKER
from ui.tui.components.input import Input
from ui.tui.components.loader import Loader, LoaderIndicatorOptions
from ui.tui.components.select_list import SelectItem, SelectList
from ui.tui.components.settings_list import (
    SettingItem,
    SettingsList,
    SettingsListOptions,
)
from ui.tui.text.ansi import strip_ansi
from ui.tui.text.width import visible_width


def type_text(component: Input, text: str) -> None:
    for char in text:
        component.handle_input(char)


def test_input_typing_and_submit():
    component = Input()
    submitted: list[str] = []
    component.set_on_submit(submitted.append)
    type_text(component, "hello")
    component.handle_input("\r")
    assert submitted == ["hello"]
    assert component.get_value() == "hello"


def test_input_cursor_movement_and_deletion():
    component = Input()
    type_text(component, "abcdef")
    component.handle_input("\x1b[D")
    component.handle_input("\x1b[D")
    component.handle_input("\x7f")
    assert component.get_value() == "abcef"
    component.handle_input("\x1b[H")
    component.handle_input("\x1b[3~")
    assert component.get_value() == "bcef"


def test_input_undo_and_kill_yank():
    component = Input()
    type_text(component, "hello world")
    component.handle_input("\x15")  # ctrl+u
    assert component.get_value() == ""
    component.handle_input("\x19")  # ctrl+y
    assert component.get_value() == "hello world"
    component.handle_input("\x1f")  # ctrl+- undo the yank
    assert component.get_value() == ""


def test_input_escape_callback():
    component = Input()
    called: list[bool] = []
    component.set_on_escape(lambda: called.append(True))
    component.handle_input("\x1b")
    assert called


def test_input_bracketed_paste_folds_newlines_and_tabs():
    component = Input()
    component.handle_input("\x1b[200~line1\r\nline2\tend\x1b[201~")
    assert component.get_value() == "line1line2    end"


def test_input_wide_cursor_and_scrolling():
    component = Input()
    type_text(component, "日本語テキスト")
    line = component.render(10)[0]
    assert visible_width(line) == 10


def test_input_focused_emits_cursor_marker():
    component = Input()
    type_text(component, "abc")
    component.set_focused(True)
    assert CURSOR_MARKER in component.render(20)[0]
    component.set_focused(False)
    assert CURSOR_MARKER not in component.render(20)[0]


@dataclass
class DemoTheme:
    selected_text: object = lambda text: text
    description: object = lambda text: text
    scroll_info: object = lambda text: text
    no_match: object = lambda text: text


def test_select_list_confirm_selected_item():
    items = [
        SelectItem("alpha", "alpha", "first"),
        SelectItem("beta", "beta", "second"),
        SelectItem("gamma", "gamma", "third"),
    ]
    theme = DemoTheme()
    select = SelectList(items, 2, theme)  # type: ignore[arg-type]
    selected: list[SelectItem] = []
    select.set_on_select(selected.append)

    assert select.get_selected_item() is items[0]
    select.handle_input("\x1b[B")
    assert select.get_selected_item() is items[1]
    select.handle_input("\r")
    assert selected == [items[1]]


def test_select_list_click_selects_and_confirms():
    items = [SelectItem(f"i{index}", f"item{index}") for index in range(4)]
    select = SelectList(items, 4, DemoTheme())  # type: ignore[arg-type]
    selected: list[SelectItem] = []
    select.set_on_select(selected.append)

    assert select.handle_double_click(0, 2, 40)
    assert select.get_selected_item() is items[2]
    assert selected == [items[2]]


def test_select_list_wraps_and_shows_scroll_info():
    items = [SelectItem(f"i{index}", f"item{index}") for index in range(4)]
    select = SelectList(items, 2, DemoTheme())  # type: ignore[arg-type]
    select.handle_input("\x1b[A")
    assert select.get_selected_item() is items[-1]
    lines = select.render(20)
    assert any("4/4" in strip_ansi(line) for line in lines)


@dataclass
class SettingsTheme:
    cursor: str = "→ "
    label: object = lambda text, selected: text
    value: object = lambda text, selected: text
    description: object = lambda text: text
    hint: object = lambda text: text


def test_settings_list_cycles_values_and_changes():
    changes: list[tuple[str, str]] = []
    settings = SettingsList(
        [SettingItem("theme", "Theme", "dark", values=["dark", "light"])],
        5,
        SettingsTheme(),  # type: ignore[arg-type]
        lambda id, value: changes.append((id, value)),
        lambda: None,
    )
    settings.handle_input(" ")
    assert changes == [("theme", "light")]
    assert settings.items[0].current_value == "light"


def test_settings_list_search_filters():
    settings = SettingsList(
        [
            SettingItem("theme", "Theme", "dark"),
            SettingItem("model", "Model", "fast"),
        ],
        5,
        SettingsTheme(),  # type: ignore[arg-type]
        lambda id, value: None,
        lambda: None,
        SettingsListOptions(enable_search=True),
    )
    settings.handle_input("m")
    settings.handle_input("o")
    lines = settings.render(40)
    assert any("Model" in strip_ansi(line) for line in lines)


def test_loader_renders_indicator_and_message():
    from ui.tui.terminals.virtual import VirtualTerminal

    terminal = VirtualTerminal(20, 5)
    from ui.tui.tui import TUI

    tui = TUI(terminal)
    loader = Loader(
        tui,
        spinner_color_fn=lambda text: text,
        message_color_fn=lambda text: text,
        message="Working...",
        indicator=LoaderIndicatorOptions(frames=[], interval_ms=1000),
    )
    assert loader.render(20)[0] == ""
    loader.stop()


def test_input_respects_tiny_widths():
    component = Input()
    type_text(component, "hello")
    for width in (0, 1, 2, 3):
        lines = component.render(width)
        assert all(visible_width(line) <= width for line in lines)


def test_truncated_text_respects_tiny_widths():
    from ui.tui.components.truncated_text import TruncatedText

    for width in (0, 1, 2, 3):
        lines = TruncatedText("hello", padding_x=1, padding_y=1).render(width)
        assert all(visible_width(line) <= width for line in lines)


def test_select_list_handles_empty_items_and_tiny_widths():
    empty = SelectList([], 3, DemoTheme())  # type: ignore[arg-type]
    empty.handle_input("\x1b[B")
    empty.handle_input("\x1b[A")
    assert empty.get_selected_item() is None

    items = [
        SelectItem("alpha", "alpha", "a long description that needs truncation"),
        SelectItem("beta", "beta"),
    ]
    select = SelectList(items, 2, DemoTheme())  # type: ignore[arg-type]
    for width in (1, 2, 3, 4):
        lines = select.render(width)
        assert all(visible_width(line) <= width for line in lines)


def test_settings_list_respects_tiny_widths():
    settings = SettingsList(
        [SettingItem("theme", "Theme", "dark", description="long description")],
        5,
        SettingsTheme(),  # type: ignore[arg-type]
        lambda device_id, value: None,
        lambda: None,
    )
    for width in (1, 2, 3, 4):
        lines = settings.render(width)
        assert all(visible_width(line) <= width for line in lines)
