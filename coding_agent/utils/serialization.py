"""JSON 与 frontmatter 解析。"""

import re
from dataclasses import dataclass
from typing import Any

import yaml

_STRING_OR_COMMENT = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*')
_STRING_OR_TRAILING_COMMA = re.compile(r'"(?:\\.|[^"\\])*"|,(\s*[}\]])')


def _match_text(match: re.Match[str]) -> str:
    return match.group(0)


def strip_json_comments(text: str) -> str:
    """移除注释和尾随逗号，同时保留字符串字面量。

    ``//`` 出现在字符串内部时属于内容，正则通过匹配整个字符串来避免误删。
    """

    def drop_comment(match: re.Match[str]) -> str:
        text = _match_text(match)
        return text if text.startswith('"') else ""

    def drop_trailing_comma(match: re.Match[str]) -> str:
        text = _match_text(match)
        if text.startswith('"'):
            return text
        return match.group(1) or ""

    without_comments = _STRING_OR_COMMENT.sub(drop_comment, text)
    return _STRING_OR_TRAILING_COMMA.sub(drop_trailing_comma, without_comments)


@dataclass(frozen=True, slots=True)
class ParsedFrontmatter:
    """拆分结果：``frontmatter`` 是 YAML 映射，``body`` 是剩余正文。"""

    frontmatter: dict[str, Any]
    body: str


def parse_frontmatter(content: str) -> ParsedFrontmatter:
    """拆分 YAML frontmatter 与正文；换行统一为 ``\n`` 后再定位分隔符。"""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---"):
        return ParsedFrontmatter({}, normalized)
    end_index = normalized.find("\n---", 3)
    if end_index == -1:
        return ParsedFrontmatter({}, normalized)
    try:
        loaded = yaml.safe_load(normalized[4:end_index])
    except yaml.YAMLError:
        # 信任边界：文件内容由用户编写，坏 YAML 只降级元数据，不丢弃正文。
        loaded = None
    body = normalized[end_index + 4 :].strip()
    return ParsedFrontmatter(loaded if isinstance(loaded, dict) else {}, body)


def strip_frontmatter(content: str) -> str:
    """只返回正文部分。"""
    return parse_frontmatter(content).body
