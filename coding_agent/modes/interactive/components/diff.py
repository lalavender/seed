"""diff 文本的彩色渲染。"""

import re
from typing import NotRequired, TypedDict

from coding_agent.core.tools.edit_diff import _myers_diff
from coding_agent.modes.interactive.theme.theme import theme

_DIFF_LINE_RE = re.compile(r"^([+\-\s])(\s*\d*)\s(.*)$")
_TAB_RE = re.compile("\t")
_WORD_RE = re.compile(r"\s+|\S+")


class ParsedDiffLine(TypedDict):
    """解析后的 diff 行。"""

    prefix: str
    lineNum: str
    content: str


class DiffWordPart(TypedDict):
    """词级 diff 的一个片段。"""

    value: str
    added: NotRequired[bool]
    removed: NotRequired[bool]


class IntraLineDiff(TypedDict):
    """行内 diff 渲染结果。"""

    removedLine: str
    addedLine: str


class DiffLineEntry(TypedDict):
    """待渲染的删除/新增行。"""

    lineNum: str
    content: str


def parse_diff_line(line: str) -> ParsedDiffLine | None:
    """解析 ``+123 content``、``-123 content`` 或上下文行。"""
    match = _DIFF_LINE_RE.match(line)
    if not match:
        return None
    return {
        "prefix": match.group(1),
        "lineNum": match.group(2),
        "content": match.group(3),
    }


def replace_tabs(text: str) -> str:
    """把制表符替换为三个空格，保证渲染宽度一致。"""
    return _TAB_RE.sub("   ", text)


def _diff_words(old_content: str, new_content: str) -> list[DiffWordPart]:
    """对应 ``Diff.diffWords``：返回带 ``value``/``added``/``removed`` 的片段。"""
    old_tokens = _WORD_RE.findall(old_content)
    new_tokens = _WORD_RE.findall(new_content)
    parts: list[DiffWordPart] = []
    for tag, tokens in _myers_diff(old_tokens, new_tokens):
        if not tokens:
            continue
        value = "".join(tokens)
        if tag == "delete":
            parts.append({"value": value, "removed": True})
        elif tag == "insert":
            parts.append({"value": value, "added": True})
        else:
            parts.append({"value": value})
    return parts


def _leading_whitespace(value: str) -> str:
    r"""返回 ``value`` 的 ``^(\s*)`` 匹配。"""
    return value[: len(value) - len(value.lstrip())]


def render_intra_line_diff(old_content: str, new_content: str) -> IntraLineDiff:
    """计算词级 diff，并对变更部分使用反色。

    空白与相邻词分组，首个变更片段的前导空白不参与反色，避免高亮缩进。
    """
    word_diff = _diff_words(old_content, new_content)

    removed_line = ""
    added_line = ""
    is_first_removed = True
    is_first_added = True

    for part in word_diff:
        if part.get("removed"):
            value = part["value"]
            if is_first_removed:
                leading_ws = _leading_whitespace(value)
                value = value[len(leading_ws) :]
                removed_line += leading_ws
                is_first_removed = False
            if value:
                removed_line += theme.inverse(value)
        elif part.get("added"):
            value = part["value"]
            if is_first_added:
                leading_ws = _leading_whitespace(value)
                value = value[len(leading_ws) :]
                added_line += leading_ws
                is_first_added = False
            if value:
                added_line += theme.inverse(value)
        else:
            removed_line += part["value"]
            added_line += part["value"]

    return {"removedLine": removed_line, "addedLine": added_line}


class RenderDiffOptions(TypedDict):
    """``renderDiff`` 的选项；``filePath`` 在上游未使用。"""

    filePath: NotRequired[str | None]


def render_diff(diff_text: str, _options: RenderDiffOptions | None = None) -> str:
    """渲染带颜色与行内变更高亮的 diff。

    - 上下文行：暗色
    - 删除行：红色，并对变更 token 使用反色
    - 新增行：绿色，并对变更 token 使用反色
    """
    lines = diff_text.split("\n")
    result: list[str] = []

    i = 0
    while i < len(lines):
        line = lines[i]
        parsed = parse_diff_line(line)

        if not parsed:
            result.append(theme.fg("toolDiffContext", line))
            i += 1
            continue

        if parsed["prefix"] == "-":
            removed_lines: list[DiffLineEntry] = []
            while i < len(lines):
                p = parse_diff_line(lines[i])
                if not p or p["prefix"] != "-":
                    break
                removed_lines.append({"lineNum": p["lineNum"], "content": p["content"]})
                i += 1

            added_lines: list[DiffLineEntry] = []
            while i < len(lines):
                p = parse_diff_line(lines[i])
                if not p or p["prefix"] != "+":
                    break
                added_lines.append({"lineNum": p["lineNum"], "content": p["content"]})
                i += 1

            # 仅当恰好一删一增时才做行内 diff，表示单行修改。
            if len(removed_lines) == 1 and len(added_lines) == 1:
                removed = removed_lines[0]
                added = added_lines[0]

                intra = render_intra_line_diff(
                    replace_tabs(removed["content"]), replace_tabs(added["content"])
                )

                result.append(
                    theme.fg(
                        "toolDiffRemoved",
                        f"-{removed.get('lineNum') or ''} {intra['removedLine']}",
                    )
                )
                result.append(
                    theme.fg(
                        "toolDiffAdded",
                        f"+{added.get('lineNum') or ''} {intra['addedLine']}",
                    )
                )
            else:
                for removed in removed_lines:
                    result.append(
                        theme.fg(
                            "toolDiffRemoved",
                            f"-{removed['lineNum']} {replace_tabs(removed['content'])}",
                        )
                    )
                for added in added_lines:
                    result.append(
                        theme.fg(
                            "toolDiffAdded",
                            f"+{added['lineNum']} {replace_tabs(added['content'])}",
                        )
                    )
        elif parsed["prefix"] == "+":
            result.append(
                theme.fg(
                    "toolDiffAdded",
                    f"+{parsed['lineNum']} {replace_tabs(parsed['content'])}",
                )
            )
            i += 1
        else:
            result.append(
                theme.fg(
                    "toolDiffContext",
                    f" {parsed['lineNum']} {replace_tabs(parsed['content'])}",
                )
            )
            i += 1

    return "\n".join(result)
