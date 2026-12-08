"""消息 Markdown 的显示变换注册表。"""

from collections.abc import Callable

_transformer: Callable[[str, str], str] | None = None


def set_markdown_transformer(
    transformer: Callable[[str, str], str] | None,
) -> None:
    global _transformer
    _transformer = transformer


def apply_markdown_transforms(text: str, surface: str) -> str:
    if _transformer is None:
        return text
    return _transformer(text, surface)
