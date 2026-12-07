"""与上游 ``@earendil-works/pi-tui`` 的差分 oracle 检查。

``fixtures/`` 下的 JSON 由 ``tools/oracle/*.mjs`` 从上游 TypeScript 实现（0.80.2）
生成，这里把同一批输入喂给 ``ui/tui`` 并比较结果。

比较规则（移植计划的要求）：

* 纯文本布局与光标位置必须完全一致；
* ANSI 只比较 SGR 序列，不比较原始字节——两边渲染器对同一属性的包裹方式可能不同；
* 已接受的差异写进 ``fixtures/known_diffs.json``，每条带原因。

重新生成 fixture::

    cd tools/oracle && npm install
    node width.mjs    > ../../tests/tui/fixtures/text.json
    node markdown.mjs > ../../tests/tui/fixtures/markdown.json
    node editor.mjs   > ../../tests/tui/fixtures/editor.json
"""

import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from ui.tui.components.editor import Editor, EditorTheme
from ui.tui.components.markdown import Markdown, MarkdownOptions, MarkdownTheme
from ui.tui.text.slice import truncate_to_width
from ui.tui.text.width import visible_width
from ui.tui.text.wrap import wrap_text_with_ansi

FIXTURES = Path(__file__).parent / "fixtures"

_SGR_RE = re.compile("\x1b\\[[0-9;]*m")

DifferenceKey = tuple[str, int, str]


def load_fixture(name: str) -> dict:
    """读取一个由 Node oracle 生成的 JSON fixture。"""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def sgr_attributes(line: str) -> tuple[str, list[str]]:
    """把一行拆成可见文本与按出现顺序排列的 SGR 序列。"""
    return _SGR_RE.sub("", line), _SGR_RE.findall(line)


def compare_lines(actual: list[str], expected: list[str]) -> list[tuple[int, str, str]]:
    """按布局与 SGR 属性比较渲染行。

    返回每个不一致行的 ``(行号, 实际, 期望)``；文本相同且 SGR 序列相同的行不算差异。
    """
    differences: list[tuple[int, str, str]] = []
    for index in range(max(len(actual), len(expected))):
        actual_line = actual[index] if index < len(actual) else "<missing line>"
        expected_line = expected[index] if index < len(expected) else "<missing line>"
        if actual_line == expected_line:
            continue
        if sgr_attributes(actual_line) == sgr_attributes(expected_line):
            continue
        differences.append((index, actual_line, expected_line))
    return differences


def style_function(codes: str) -> Callable[[str], str]:
    """构造 oracle 在某个 theme 槽位使用的 SGR 样式函数。"""
    return lambda text: f"\x1b[{codes}m{text}\x1b[0m"


def markdown_theme() -> MarkdownTheme:
    """还原 oracle 的 SGR theme，让两侧样式一致。"""
    return MarkdownTheme(
        heading=style_function("1;4"),
        link=style_function("4"),
        link_url=style_function("2"),
        code=style_function("33"),
        code_block=style_function("32"),
        code_block_border=style_function("2"),
        quote=style_function("36"),
        quote_border=style_function("2"),
        hr=style_function("2"),
        list_bullet=style_function("33"),
        bold=style_function("1"),
        italic=style_function("3"),
        strikethrough=style_function("9"),
        underline=style_function("4"),
    )


def markdown_differences() -> dict[DifferenceKey, tuple[str, str]]:
    """跑一遍 markdown fixture，返回每处与上游不一致的行及其内容。"""
    cases = load_fixture("markdown.json")["markdown"]
    theme = markdown_theme()
    found: dict[DifferenceKey, tuple[str, str]] = {}
    for index, case in enumerate(cases):
        component = Markdown(
            case["input"],
            case["paddingX"],
            case["paddingY"],
            theme,
            None,
            MarkdownOptions(
                preserve_ordered_list_markers=case["preserveOrderedListMarkers"]
            ),
        )
        for line_index, actual, expected in compare_lines(
            component.render(case["width"]), case["expected"]
        ):
            found[("markdown.json", index, f"line {line_index}")] = (actual, expected)
    return found


def known_differences() -> set[DifferenceKey]:
    """读取已接受差异的文件条数。"""
    return {
        (entry["fixture"], entry["case"], entry["field"])
        for entry in load_fixture("known_diffs.json")["entries"]
    }


class _FakeTerminal:
    """上游 editor 只读终端行数。"""

    rows = 24
    columns = 80


class _FakeTUI:
    """最小 TUI 桩：editor 只读终端尺寸并请求重绘。"""

    terminal = _FakeTerminal()

    def request_render(self, force: bool = False) -> None:
        """不记录任何东西；oracle 比较组件输出，不比较重绘请求。"""

    def terminal_size(self) -> tuple[int, int]:
        """返回固定尺寸，与 oracle 桩的 80x24 一致。"""
        return self.terminal.columns, self.terminal.rows


class TestTextOracle:
    """``visible_width`` / ``wrap_text_with_ansi`` / ``truncate_to_width`` 一致性。"""

    def test_visible_width(self) -> None:
        cases = load_fixture("text.json")["width"]
        assert cases
        for case in cases:
            assert visible_width(case["input"]) == case["expected"], case["input"]

    def test_wrap_text_with_ansi(self) -> None:
        cases = load_fixture("text.json")["wrap"]
        assert cases
        for case in cases:
            actual = wrap_text_with_ansi(case["input"], case["width"])
            differences = compare_lines(actual, case["expected"])
            assert not differences, (case["input"], case["width"], differences)

    def test_truncate_to_width(self) -> None:
        cases = load_fixture("text.json")["truncate"]
        assert cases
        for case in cases:
            actual = truncate_to_width(
                case["input"], case["maxWidth"], case["ellipsis"], case["pad"]
            )
            differences = compare_lines([actual], [case["expected"]])
            assert not differences, (case["input"], case["maxWidth"], differences)


class TestMarkdownOracle:
    """``Markdown.render`` 一致性，以及已接受差异的账本约束。"""

    def test_render_matches_upstream(self) -> None:
        found = markdown_differences()
        known = known_differences()
        # 子集关系同时覆盖"差异项数不超过文件条数"：多出一条未记录的差异即失败。
        unexpected = sorted(set(found) - known)
        assert not unexpected, "\n".join(
            f"{key}: actual={found[key][0]!r} expected={found[key][1]!r}"
            for key in unexpected
        )

    def test_known_diffs_are_documented(self) -> None:
        entries = load_fixture("known_diffs.json")["entries"]
        assert entries
        for entry in entries:
            assert entry["reason"].strip(), entry
            assert entry["fixture"]
            assert entry["field"]


class TestEditorOracle:
    """按键序列驱动下 ``Editor`` 的文本、光标与渲染行一致性。

    上游 fixture 的 ``cursor`` 字段来自 ``Editor.getCursor()``；``3d8ca5c``
    精简输入实现时删掉了 ``get_cursor``，这里改读同一份状态
    （``tests/tui/components/test_editor.py`` 的 ``cursor()`` 辅助函数同样如此），
    断言目标不变。
    """

    def test_editor_matches_upstream(self) -> None:
        cases = load_fixture("editor.json")["editor"]
        assert cases
        theme = EditorTheme(border_color=lambda text: text)
        for case in cases:
            editor = Editor(_FakeTUI(), theme)
            editor.set_text(case["input"])
            for key in case["keys"]:
                editor.handle_input(key)

            assert editor.get_text() == case["expected"]["text"], case["input"]
            cursor = {
                "line": editor._state.cursor_line,
                "col": editor._state.cursor_col,
            }
            assert cursor == case["expected"]["cursor"], case["input"]

            differences = compare_lines(
                editor.render(case["width"]), case["expected"]["lines"]
            )
            assert not differences, (case["input"], case["keys"], differences)


@pytest.mark.parametrize("name", ["text.json", "markdown.json", "editor.json"])
def test_fixtures_exist_and_are_not_empty(name: str) -> None:
    """oracle 产物必须提交进仓库，不能在测试时现场生成。"""
    data = load_fixture(name)
    assert data
    assert any(isinstance(value, list) and value for value in data.values())
