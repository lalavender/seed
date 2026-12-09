"""assistant 文本流式更新复用 Markdown 组件，保留增量解析缓存。"""

from typing import Any

from coding_agent.modes.interactive.components.messages.assistant_message import (
    AssistantMessageComponent,
)
from coding_agent.theme import init_theme
from coding_agent.utils.text import strip_ansi
from ui.tui import Markdown


def _message(text: str) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": [{"type": "text", "text": text}],
        "api": "faux",
        "provider": "faux",
        "model": "faux-1",
        "usage": {},
        "stopReason": "stop",
        "timestamp": 1,
    }


def _markdown(component: AssistantMessageComponent) -> Markdown:
    return next(
        child
        for child in component.contentContainer.children
        if isinstance(child, Markdown)
    )


def test_streaming_append_reuses_markdown_component() -> None:
    init_theme("dark")
    component = AssistantMessageComponent(_message("hello"))
    first = _markdown(component)
    component.render(80)

    component.update_content(_message("hello\n\nworld"))

    second = _markdown(component)
    assert second is first
    want = AssistantMessageComponent(_message("hello\n\nworld"))
    assert [strip_ansi(line) for line in component.render(80)] == [
        strip_ansi(line) for line in want.render(80)
    ]


def test_non_append_text_rebuilds_markdown_component() -> None:
    init_theme("dark")
    component = AssistantMessageComponent(_message("hello"))
    first = _markdown(component)
    component.render(80)

    component.update_content(_message("different"))

    second = _markdown(component)
    assert second is not first
    want = AssistantMessageComponent(_message("different"))
    assert [strip_ansi(line) for line in component.render(80)] == [
        strip_ansi(line) for line in want.render(80)
    ]
