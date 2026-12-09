"""提示模板参数的撇号与引号语义。"""

from hypothesis import given, settings
from hypothesis import strategies as st

from coding_agent.core.resources import parse_command_args


@settings(max_examples=30, deadline=None)
@given(word=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=12))
def test_apostrophe_inside_word_is_text(word: str) -> None:
    """词内撇号不开启引号，也不能吞掉后面的参数。"""
    assert parse_command_args(f"{word}'s tail") == [f"{word}'s", "tail"]


@settings(max_examples=20, deadline=None)
@given(inner=st.text(alphabet="abc XYZ", min_size=0, max_size=20))
def test_quoted_argument_keeps_spaces_and_empty_value(inner: str) -> None:
    """引号只在参数开头生效；空引号保留为空参数。"""
    assert parse_command_args(f'"{inner}" second') == [inner, "second"]
