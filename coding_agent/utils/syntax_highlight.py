"""语法高亮：把 Pygments token 转换为 hljs 风格的 HTML，再渲染为 ANSI。"""

import html as _html
import re
from collections.abc import Callable
from typing import TypedDict

from pygments import lex
from pygments.lexer import Lexer
from pygments.lexers import get_lexer_by_name, guess_lexer
from pygments.lexers.special import TextLexer
from pygments.token import _TokenType
from pygments.util import ClassNotFound

from .html import decode_html_entity_at

HighlightFormatter = Callable[[str], str]
HighlightTheme = dict[str, HighlightFormatter]


class HighlightOptions(TypedDict, total=False):
    """``highlight`` 的语言、容错与主题选项。"""

    language: str
    ignoreIllegals: bool
    languageSubset: list[str]
    theme: HighlightTheme


_SPAN_CLOSE = "</span>"
_HIGHLIGHT_CLASS_PREFIX = "hljs-"


_LANGUAGE_ALIASES: dict[str, str] = {
    "shell": "bash",
    "sh": "bash",
    "zsh": "bash",
    "console": "bash",
    "yml": "yaml",
    "ts": "typescript",
    "js": "javascript",
    "jsx": "javascript",
    "tsx": "typescript",
    "objective-c": "objectivec",
    "c++": "cpp",
    "c#": "csharp",
    "f#": "fsharp",
    "md": "markdown",
    "text": "text",
    "plaintext": "text",
}

# Pygments token 类型 -> hljs scope class。
_TOKEN_SCOPES: list[tuple[str, str]] = [
    ("Token.Comment.Preproc", "meta"),
    ("Token.Comment", "comment"),
    ("Token.Literal.String.Regex", "regexp"),
    ("Token.Literal.String.Char", "string"),
    ("Token.Literal.String.Escape", "string"),
    ("Token.Literal.String.Doc", "string"),
    ("Token.Literal.String.Interpol", "string"),
    ("Token.Literal.String", "string"),
    ("Token.Literal.Number", "number"),
    ("Token.Name.Function.Magic", "function"),
    ("Token.Name.Function", "function"),
    ("Token.Name.Class", "class"),
    ("Token.Name.Exception", "class"),
    ("Token.Name.Builtin", "built_in"),
    ("Token.Name.Variable", "variable"),
    ("Token.Name.Attribute", "attr"),
    ("Token.Name.Tag", "tag"),
    ("Token.Name.Label", "name"),
    ("Token.Name", "name"),
    ("Token.Keyword.Type", "type"),
    ("Token.Keyword", "keyword"),
    ("Token.Operator", "operator"),
    ("Token.Punctuation", "punctuation"),
    ("Token.Literal", "literal"),
]


def _scope_for_token_type(token_type: _TokenType) -> str | None:
    name = str(token_type)
    for prefix, scope in _TOKEN_SCOPES:
        if name == prefix or name.startswith(prefix + "."):
            return scope
    return None


def _get_scope_from_span_tag(tag: str) -> str | None:
    match = re.search(r'\sclass\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', tag)
    class_value = (
        match.group(1)
        if match and match.group(1) is not None
        else (match.group(2) if match else None)
    )
    if not class_value:
        return None
    for class_name in class_value.split():
        if class_name.startswith(_HIGHLIGHT_CLASS_PREFIX):
            return class_name[len(_HIGHLIGHT_CLASS_PREFIX) :]
    return None


def _get_scope_formatter(
    scope: str, theme: HighlightTheme
) -> HighlightFormatter | None:
    exact = theme.get(scope)
    if exact is not None:
        return exact
    dot_index = scope.find(".")
    if dot_index != -1:
        prefix_formatter = theme.get(scope[:dot_index])
        if prefix_formatter is not None:
            return prefix_formatter
    dash_index = scope.find("-")
    if dash_index != -1:
        prefix_formatter = theme.get(scope[:dash_index])
        if prefix_formatter is not None:
            return prefix_formatter
    return None


def _get_active_formatter(
    scopes: list[str | None], theme: HighlightTheme
) -> HighlightFormatter | None:
    for scope in reversed(scopes):
        if not scope:
            continue
        formatter = _get_scope_formatter(scope, theme)
        if formatter is not None:
            return formatter
    return theme.get("default")


def _is_span_open_tag_start(html: str, index: int) -> bool:
    if not html.startswith("<span", index):
        return False
    next_char = html[index + 5 : index + 6]
    return next_char in (">", " ", "\t", "\n", "\r")


def render_highlighted_html(html: str, theme: HighlightTheme | None = None) -> str:
    """把 hljs 风格的高亮 HTML 通过 ``theme`` 转换为 ANSI 文本。"""
    theme = theme or {}
    output = ""
    text_buffer = ""
    scopes: list[str | None] = []

    def flush_text() -> None:
        nonlocal output, text_buffer
        if not text_buffer:
            return
        formatter = _get_active_formatter(scopes, theme)
        output += formatter(text_buffer) if formatter else text_buffer
        text_buffer = ""

    index = 0
    while index < len(html):
        if _is_span_open_tag_start(html, index):
            tag_end_index = html.find(">", index + 5)
            if tag_end_index != -1:
                flush_text()
                tag = html[index : tag_end_index + 1]
                scopes.append(_get_scope_from_span_tag(tag))
                index = tag_end_index + 1
                continue
        if html.startswith(_SPAN_CLOSE, index):
            flush_text()
            if scopes:
                scopes.pop()
            index += len(_SPAN_CLOSE)
            continue
        if html[index] == "&":
            decoded = decode_html_entity_at(html, index)
            if decoded is not None:
                text_buffer += decoded.text
                index += decoded.length
                continue
        text_buffer += html[index]
        index += 1

    flush_text()
    return output


def _lexer_for_language(
    language: str | None, language_subset: list[str] | None
) -> Lexer:
    if language:
        alias = _LANGUAGE_ALIASES.get(language.lower(), language)
        try:
            return get_lexer_by_name(alias, stripnl=False, ensurenl=False)
        except ClassNotFound as error:
            raise RuntimeError(str(error)) from error
    if language_subset:
        for candidate in language_subset:
            try:
                return get_lexer_by_name(candidate, stripnl=False, ensurenl=False)
            except ClassNotFound:
                continue
        return TextLexer(stripnl=False, ensurenl=False)
    try:
        return guess_lexer("")
    except Exception:  # noqa: BLE001 - lexer 探测失败时退回纯文本
        return TextLexer(stripnl=False, ensurenl=False)


def _to_highlight_html(code: str, lexer: Lexer) -> str:
    parts: list[str] = []
    for token_type, value in lex(code, lexer):
        escaped = _html.escape(value, quote=False)
        scope = _scope_for_token_type(token_type)
        if scope is None:
            parts.append(escaped)
        else:
            parts.append(f'<span class="hljs-{scope}">{escaped}</span>')
    return "".join(parts)


def highlight(code: str, options: HighlightOptions | None = None) -> str:
    """使用 ``options["theme"]`` 把代码高亮为 ANSI 文本。"""
    options = options or {}
    lexer = _lexer_for_language(options.get("language"), options.get("languageSubset"))
    html = _to_highlight_html(code, lexer)
    return render_highlighted_html(html, options.get("theme") or {})


def supports_language(name: str) -> bool:
    """判断是否存在 ``name`` 对应的解析器（hljs 或 Pygments 别名）。"""
    alias = _LANGUAGE_ALIASES.get(name.lower(), name)
    try:
        get_lexer_by_name(alias)
        return True
    except ClassNotFound:
        return False
