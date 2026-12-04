"""ANSI、HTML 与语法高亮文本辅助。"""

import html as _html
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import TextIO, TypedDict

from pygments import lex
from pygments.lexer import Lexer
from pygments.lexers import get_lexer_by_name, guess_lexer
from pygments.lexers.special import TextLexer
from pygments.token import _TokenType
from pygments.util import ClassNotFound

# 固定 ANSI 控制序列，集中管理，避免散落的 "\x1b..." 字面量。
ESC = "\x1b"
BEL = "\x07"

RESET_ALL = "\x1b[0m"
RESET_FG = "\x1b[39m"
RESET_BG = "\x1b[49m"

BOLD_ON = "\x1b[1m"
BOLD_OFF = "\x1b[22m"

BRACKETED_PASTE_START = "\x1b[200~"
BRACKETED_PASTE_END = "\x1b[201~"

# OSC 8 超链接：\x1b]8;;<url>\x07<text>\x1b]8;;\x07
OSC8_OPEN = "\x1b]8;;"
OSC8_CLOSE = "\x1b]8;;\x07"

# OSC 133 shell 集成区段标记
OSC133_ZONE_START = "\x1b]133;A\x07"
OSC133_ZONE_END = "\x1b]133;B\x07"
OSC133_ZONE_FINAL = "\x1b]133;C\x07"

# OSC 52 剪贴板
OSC52_PREFIX = "\x1b]52;c;"

_ANSI_RE = re.compile(
    r"(?:\x1B\][\s\S]*?(?:\x07|\x1B\\|\x9C))"  # OSC：以 BEL、ST 或 8 位 ST 结束
    r"|[\x1B\x9B][\[\]()#;?]*(?:\d{1,4}(?:[;:]\d{0,4})*)?[\dA-PR-TZcf-nq-uy=><~]"  # CSI
)


def strip_ansi(value: str) -> str:
    """移除字符串中的 OSC 与 CSI 序列。"""
    if "\x1b" not in value and "\x9b" not in value:
        return value
    return _ANSI_RE.sub("", value)


# ============================================================================
# ANSI 样式封装（原 chalk.py）
# ============================================================================

_STYLE_CODES: dict[str, int] = {
    "bold": 1,
    "dim": 2,
    "italic": 3,
    "underline": 4,
    "inverse": 7,
    "strikethrough": 9,
    "black": 30,
    "red": 31,
    "green": 32,
    "yellow": 33,
    "blue": 34,
    "magenta": 35,
    "cyan": 36,
    "white": 37,
    "gray": 90,
    "grey": 90,
}


def _color_enabled(stream: TextIO | None = None) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    force = os.environ.get("FORCE_COLOR", "")
    if force and force != "0":
        return True
    if os.environ.get("TERM") == "dumb":
        return False
    target = stream if stream is not None else sys.stdout
    try:
        return bool(target.isatty())
    except AttributeError, ValueError:
        return False


def _style(code: int) -> Callable[[object], str]:
    def apply(text: object = "") -> str:
        value = str(text)
        if not _color_enabled() or value == "":
            return value
        return f"\x1b[{code}m{value}{RESET_ALL}"

    return apply


class Chalk:
    """用属性访问 ANSI 样式，例如 ``chalk.red("text")``。"""

    bold: Callable[[object], str]
    dim: Callable[[object], str]
    italic: Callable[[object], str]
    underline: Callable[[object], str]
    inverse: Callable[[object], str]
    strikethrough: Callable[[object], str]
    black: Callable[[object], str]
    red: Callable[[object], str]
    green: Callable[[object], str]
    yellow: Callable[[object], str]
    blue: Callable[[object], str]
    magenta: Callable[[object], str]
    cyan: Callable[[object], str]
    white: Callable[[object], str]
    gray: Callable[[object], str]
    grey: Callable[[object], str]

    def __init__(self) -> None:
        for name, code in _STYLE_CODES.items():
            setattr(self, name, _style(code))

    @property
    def level(self) -> int:
        """当前是否启用颜色（1 表示启用）。"""
        return 1 if _color_enabled() else 0

    def rgb(self, r: int, g: int, b: int) -> Callable[[object], str]:
        """返回使用 24 位 RGB 颜色的格式化函数。"""

        def apply(text: object = "") -> str:
            value = str(text)
            if not _color_enabled() or value == "":
                return value
            return f"\x1b[38;2;{r};{g};{b}m{value}{RESET_ALL}"

        return apply

    def hex(self, value: str) -> Callable[[object], str]:
        """返回使用 ``#rrggbb`` 颜色的格式化函数。"""
        normalized = value.lstrip("#")
        r = int(normalized[0:2], 16)
        g = int(normalized[2:4], 16)
        b = int(normalized[4:6], 16)
        return self.rgb(r, g, b)


chalk = Chalk()

_NAMED_ENTITIES = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}


@dataclass(frozen=True, slots=True)
class DecodedHtmlEntity:
    """解码后的文本及其在源字符串中占用的长度。"""

    text: str
    length: int


def _decode_code_point(code_point: int) -> str | None:
    if code_point < 0 or code_point > 0x10FFFF:
        return None
    return chr(code_point)


def decode_html_entity(entity: str) -> str | None:
    """解码 ``&name;``、``&#N;`` 或 ``&#xN;`` 形式的实体；无法识别时返回 ``None``。"""
    named = _NAMED_ENTITIES.get(entity)
    if named is not None:
        return named

    if entity.startswith(("#x", "#X")):
        try:
            return _decode_code_point(int(entity, 0))
        except ValueError:
            return None

    if entity.startswith("#"):
        try:
            return _decode_code_point(int(entity[1:], 10))
        except ValueError:
            return None

    return None


def decode_html_entity_at(html: str, index: int) -> DecodedHtmlEntity | None:
    """从 ``html[index] == "&"`` 处尝试解码一个实体。"""
    semicolon_index = html.find(";", index + 1)
    if semicolon_index == -1 or semicolon_index - index > 16:
        return None

    entity = html[index + 1 : semicolon_index]
    decoded = decode_html_entity(entity)
    if decoded is None:
        return None

    return DecodedHtmlEntity(text=decoded, length=semicolon_index - index + 1)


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
