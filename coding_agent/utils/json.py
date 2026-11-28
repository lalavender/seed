"""剥离 JSON 配置中的 ``//`` 注释与尾随逗号。"""

import re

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
