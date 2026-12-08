"""自定义会话条目的文本渲染注册表。"""

from collections.abc import Callable

_renderers: dict[str, Callable[[dict], str]] = {}


def set_entry_renderers(renderers: dict[str, Callable[[dict], str]]) -> None:
    global _renderers
    _renderers = dict(renderers)


def get_entry_renderer(custom_type: str) -> Callable[[dict], str] | None:
    return _renderers.get(custom_type)
