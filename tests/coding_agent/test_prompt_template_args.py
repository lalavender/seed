"""提示模板参数的 shell 风格解析。"""

from coding_agent.core.resources import parse_command_args


class TestPromptTemplateArguments:
    def test_apostrophe_inside_word_stays_text(self) -> None:
        assert parse_command_args("doesn't stop") == ["doesn't", "stop"]

    def test_quote_starts_only_at_argument_start(self) -> None:
        assert parse_command_args('foo"bar baz"') == ['foo"bar', 'baz"']

    def test_escaped_quote_inside_quoted_argument(self) -> None:
        assert parse_command_args(r'"the \"fast\" path"') == ['the "fast" path']

    def test_empty_quoted_argument_is_kept(self) -> None:
        assert parse_command_args('"" second') == ["", "second"]

    def test_unmatched_quote_is_kept_as_text(self) -> None:
        assert parse_command_args('"unclosed') == ['"unclosed']

    def test_backslashes_other_than_quote_are_kept(self) -> None:
        assert parse_command_args(r'"a\nb"') == [r"a\nb"]
