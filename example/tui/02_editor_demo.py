"""Editor demo: 多行编辑、@ 自动补全、回车提交后 Markdown 预览。

运行：``uv run python example/tui/02_editor_demo.py``
操作：输入 ``@`` 触发补全，Tab/Enter 选中补全项，Enter 提交，Ctrl+C 退出。
"""

import asyncio
from typing import ClassVar

from _tty import require_tty

from ui.tui import (
    TUI,
    AutocompleteItem,
    AutocompleteSuggestions,
    Container,
    Editor,
    EditorOptions,
    EditorTheme,
    Markdown,
    MarkdownTheme,
    ProcessTerminal,
    Spacer,
    Text,
    matches_key,
)
from ui.tui.autocomplete import CompletionResult

USERS = ["alice", "bob", "carol", "dave"]


class UserProvider:
    """把 ``@name`` 补全成已知用户名；Editor 会在输入触发器时调用它。"""

    trigger_characters: ClassVar[list[str]] = ["@"]

    def get_suggestions(
        self,
        lines: list[str],
        cursor_line: int,
        cursor_col: int,
        options: object | None = None,
    ) -> AutocompleteSuggestions | None:
        text = lines[cursor_line][:cursor_col]
        at = text.rfind("@")
        if at == -1:
            return None
        prefix = text[at:]
        items = [
            AutocompleteItem(value=f"@{name}", label=name, description="user")
            for name in USERS
            if name.startswith(prefix[1:].lower())
        ]
        return AutocompleteSuggestions(items=items, prefix=prefix) if items else None

    def apply_completion(
        self,
        lines: list[str],
        cursor_line: int,
        cursor_col: int,
        item: AutocompleteItem,
        prefix: str,
    ) -> CompletionResult:
        start = cursor_col - len(prefix)
        line = lines[cursor_line]
        lines[cursor_line] = line[:start] + item.value + line[cursor_col:]
        return CompletionResult(
            lines=lines, cursor_line=cursor_line, cursor_col=start + len(item.value)
        )


def plain_markdown_theme() -> MarkdownTheme:
    """Identity styles: 只看排版，不关心颜色。"""

    def style(text: str) -> str:
        return text

    return MarkdownTheme(
        heading=style,
        link=style,
        link_url=style,
        code=style,
        code_block=style,
        code_block_border=style,
        quote=style,
        quote_border=style,
        hr=style,
        list_bullet=style,
        bold=style,
        italic=style,
        strikethrough=style,
        underline=style,
    )


async def main() -> None:
    require_tty()
    tui = TUI(ProcessTerminal())
    done = asyncio.Event()

    tui.add_child(Text("Editor demo — @ 补全，Enter 提交，Ctrl+C 退出", 1, 0))

    editor = Editor(
        tui,
        EditorTheme(border_color=lambda text: f"\x1b[2m{text}\x1b[0m"),
        EditorOptions(padding_x=1),
    )
    editor.set_autocomplete_provider(UserProvider())

    preview = Container()
    theme = plain_markdown_theme()

    def on_submit(value: str) -> None:
        editor.set_text("")
        preview.clear()
        # 提交内容按 markdown 渲染，标题/列表/代码块都能看到排版效果
        preview.add_child(Markdown(value or "*(empty)*", 1, 0, theme))
        tui.request_render()

    editor.set_on_submit(on_submit)

    tui.add_child(editor)
    tui.add_child(Spacer(1))
    tui.add_child(preview)
    tui.set_focus(editor)

    def onKey(data: str) -> dict[str, bool] | None:
        if matches_key(data, "ctrl+c"):
            done.set()
            return {"consume": True}
        return None

    tui.add_input_listener(onKey)
    tui.start()
    try:
        await done.wait()
    finally:
        tui.stop()


if __name__ == "__main__":
    asyncio.run(main())
