import unittest

import agent.harness.session.uuid as uuid_module
from agent.harness.frontmatter import parse_frontmatter, strip_frontmatter
from agent.harness.messages import (
    bash_execution_to_text,
    convert_to_llm,
    create_branch_summary_message,
    create_compaction_summary_message,
    create_custom_message,
)
from agent.harness.prompt_templates import parse_command_args, substitute_args
from agent.harness.system_prompt import format_skills_for_system_prompt
from agent.harness.utils.shell_output import sanitize_binary_output
from agent.harness.utils.truncate import (
    format_size,
    truncate_head,
    truncate_line,
    truncate_tail,
)

from .helpers import assistant_message, user_message


def byte_length(content: str) -> int:
    return len(content.encode("utf-8"))


class TruncateTest(unittest.TestCase):
    def test_counts_utf8_bytes(self) -> None:
        content = "aé🙂\nb"
        result = truncate_head(content, {"maxBytes": 100, "maxLines": 10})
        self.assertFalse(result["truncated"])
        self.assertEqual(result["totalBytes"], byte_length(content))
        self.assertEqual(result["outputBytes"], byte_length(content))
        self.assertEqual(result["totalBytes"], 9)

    def test_truncates_head_on_utf8_byte_limits(self) -> None:
        result = truncate_head("éé\nabc", {"maxBytes": 4, "maxLines": 10})
        self.assertEqual(result["content"], "éé")
        self.assertTrue(result["truncated"])
        self.assertEqual(result["truncatedBy"], "bytes")
        self.assertEqual(result["outputBytes"], 4)
        self.assertFalse(result["firstLineExceedsLimit"])

    def test_head_first_line_exceeds_limit(self) -> None:
        result = truncate_head("éé\nabc", {"maxBytes": 3, "maxLines": 10})
        self.assertEqual(result["content"], "")
        self.assertTrue(result["truncated"])
        self.assertEqual(result["truncatedBy"], "bytes")
        self.assertTrue(result["firstLineExceedsLimit"])

    def test_truncates_tail_on_utf8_boundaries(self) -> None:
        result = truncate_tail("aé🙂b", {"maxBytes": 5, "maxLines": 10})
        self.assertEqual(result["content"], "🙂b")
        self.assertTrue(result["truncated"])
        self.assertEqual(result["truncatedBy"], "bytes")
        self.assertTrue(result["lastLinePartial"])
        self.assertEqual(result["outputBytes"], 5)

    def test_truncates_oversized_single_line_with_newline(self) -> None:
        input_ = "X" * 300_000 + "\n"
        result = truncate_tail(input_, {"maxBytes": 1024, "maxLines": 100})
        self.assertEqual(result["content"], "X" * 1024)
        self.assertEqual(result["outputBytes"], 1024)
        self.assertEqual(result["outputLines"], 1)
        self.assertTrue(result["lastLinePartial"])

    def test_drops_oversized_trailing_character(self) -> None:
        result = truncate_tail("abc🙂", {"maxBytes": 3, "maxLines": 10})
        self.assertEqual(result["content"], "")
        self.assertTrue(result["truncated"])
        self.assertTrue(result["lastLinePartial"])
        self.assertEqual(result["outputBytes"], 0)

    def test_line_limits(self) -> None:
        self.assertEqual(truncate_head("a\nb\nc", {"maxLines": 2})["content"], "a\nb")
        self.assertEqual(truncate_tail("a\nb\nc", {"maxLines": 2})["content"], "b\nc")
        self.assertEqual(truncate_tail("a\nb\n", {"maxLines": 2})["totalLines"], 2)

    def test_trailing_newline_is_not_an_extra_line(self) -> None:
        # 尾部换行不算多一行；否则 "a\n" 会被误判为超过 1 行限制而误报 truncated。
        result = truncate_head("a\n", {"maxLines": 1})
        self.assertEqual(result["totalLines"], 1)
        self.assertFalse(result["truncated"])
        self.assertEqual(result["content"], "a\n")
        self.assertEqual(truncate_head("", {"maxLines": 1})["totalLines"], 0)

    def test_format_size(self) -> None:
        self.assertEqual(format_size(1023), "1023B")
        self.assertEqual(format_size(1536), "1.5KB")
        self.assertEqual(format_size(5 * 1024 * 1024), "5.0MB")

    def test_truncate_line(self) -> None:
        self.assertEqual(
            truncate_line("short", 10), {"text": "short", "wasTruncated": False}
        )
        result = truncate_line("abcdef", 3)
        self.assertEqual(result["text"], "abc... [truncated]")
        self.assertTrue(result["wasTruncated"])

    def test_astral_characters_use_utf16_semantics(self) -> None:
        result = truncate_line("🙂🙂🙂", 2)
        self.assertEqual(result["text"], "🙂... [truncated]")
        self.assertTrue(result["wasTruncated"])


class UuidTest(unittest.TestCase):
    class FakeCrypto:
        def __init__(self, values):
            self.values = list(values)
            self.calls = 0

        def get_random_values(self, bytes_):
            self.calls += 1
            source = self.values.pop(0) if self.values else bytes(len(bytes_))
            bytes_[:] = source
            return bytes_

    def test_rfc9562_layout_and_monotonic_order(self) -> None:
        crypto = self.FakeCrypto(
            [
                bytes(
                    [
                        0,
                        0,
                        0,
                        0,
                        0,
                        0,
                        0xFF,
                        0xFF,
                        0xFF,
                        0xFE,
                        0x01,
                        0x11,
                        0x22,
                        0x33,
                        0x44,
                        0x55,
                    ]
                ),
                bytes(16),
                bytes(16),
            ]
        )
        original_crypto = uuid_module.crypto
        original_now = uuid_module.now_ms
        original_last_timestamp = uuid_module.last_timestamp
        original_sequence = uuid_module.sequence
        uuid_module.crypto = crypto
        uuid_module.now_ms = lambda: 0x0123456789AB
        # The generator is monotonic across calls, so other tests may already
        # have advanced the clock; start from a fresh state like a new process.
        uuid_module.last_timestamp = float("-inf")
        uuid_module.sequence = 0
        try:
            first = uuid_module.uuidv7()
            second = uuid_module.uuidv7()
            third = uuid_module.uuidv7()
        finally:
            uuid_module.crypto = original_crypto
            uuid_module.now_ms = original_now
            uuid_module.last_timestamp = original_last_timestamp
            uuid_module.sequence = original_sequence

        self.assertEqual(first, "01234567-89ab-7fff-bfff-f91122334455")
        self.assertEqual(second, "01234567-89ab-7fff-bfff-fc0000000000")
        self.assertEqual(third, "01234567-89ac-7000-8000-000000000000")
        self.assertTrue(first < second < third)


class MessagesTest(unittest.TestCase):
    def test_bash_execution_to_text(self) -> None:
        message = {
            "role": "bashExecution",
            "command": "ls",
            "output": "a\nb",
            "exitCode": 1,
            "cancelled": False,
            "truncated": False,
        }
        text = bash_execution_to_text(message)
        self.assertIn("Ran `ls`", text)
        self.assertIn("```\na\nb\n```", text)
        self.assertIn("Command exited with code 1", text)

    def test_bash_execution_to_text_variants(self) -> None:
        empty = {
            "role": "bashExecution",
            "command": "ls",
            "output": "",
            "cancelled": False,
        }
        self.assertIn("(no output)", bash_execution_to_text(empty))
        cancelled = {
            "role": "bashExecution",
            "command": "ls",
            "output": "x",
            "cancelled": True,
        }
        self.assertIn("(command cancelled)", bash_execution_to_text(cancelled))
        truncated = {
            "role": "bashExecution",
            "command": "ls",
            "output": "x",
            "cancelled": False,
            "truncated": True,
            "fullOutputPath": "/tmp/log",
        }
        self.assertIn(
            "[Output truncated. Full output: /tmp/log]",
            bash_execution_to_text(truncated),
        )

    def test_convert_to_llm(self) -> None:
        messages = [
            user_message("hello"),
            {
                "role": "bashExecution",
                "command": "ls",
                "output": "out",
                "exitCode": 0,
                "cancelled": False,
                "timestamp": 5,
            },
            {
                "role": "bashExecution",
                "command": "ls",
                "output": "out",
                "exitCode": 0,
                "cancelled": False,
                "timestamp": 5,
                "excludeFromContext": True,
            },
            create_custom_message(
                "note", "custom text", True, None, "2024-01-01T00:00:00.000Z"
            ),
            create_branch_summary_message("branch", "root", "2024-01-01T00:00:00.000Z"),
            create_compaction_summary_message(
                "compaction", 10, "2024-01-01T00:00:00.000Z"
            ),
            {"role": "notification", "text": "ui only"},
            assistant_message("reply"),
        ]
        converted = convert_to_llm(messages)
        self.assertEqual(
            [m["role"] for m in converted],
            ["user", "user", "user", "user", "user", "assistant"],
        )
        self.assertIn("Ran `ls`", converted[1]["content"][0]["text"])
        self.assertEqual(converted[2]["content"][0]["text"], "custom text")
        self.assertIn("branch", converted[3]["content"][0]["text"])
        self.assertIn("compaction", converted[4]["content"][0]["text"])

    def test_message_constructors(self) -> None:
        branch = create_branch_summary_message("s", "id", "2024-01-01T00:00:00.000Z")
        self.assertEqual(branch["timestamp"], 1704067200000)
        compaction = create_compaction_summary_message(
            "s", 42, "2024-01-01T00:00:00.000Z"
        )
        self.assertEqual(compaction["tokensBefore"], 42)
        custom = create_custom_message(
            "type", "content", True, {"a": 1}, "2024-01-01T00:00:00.000Z"
        )
        self.assertEqual(custom["details"], {"a": 1})
        self.assertEqual(custom["display"], True)


class PromptArgsTest(unittest.TestCase):
    def test_parse_command_args(self) -> None:
        self.assertEqual(parse_command_args("a \"b c\" 'd e'"), ["a", "b c", "d e"])
        self.assertEqual(parse_command_args("  a   b  "), ["a", "b"])
        self.assertEqual(parse_command_args(""), [])

    def test_substitute_args(self) -> None:
        content = "$1 $2 ${@:2} ${@:1:2} $ARGUMENTS $@"
        self.assertEqual(
            substitute_args(content, ["one", "two", "three"]),
            "one two two three one two one two three one two three",
        )

    def test_unknown_placeholder_is_empty(self) -> None:
        self.assertEqual(substitute_args("[$5]", ["a"]), "[]")


class FrontmatterTest(unittest.TestCase):
    def test_parses_mapping_and_body(self) -> None:
        parsed = parse_frontmatter("---\nname: x\ndescription: 描述\n---\n正文")
        self.assertEqual(parsed.frontmatter, {"name": "x", "description": "描述"})
        self.assertEqual(parsed.body, "正文")

    def test_without_frontmatter_returns_whole_content(self) -> None:
        parsed = parse_frontmatter("# 标题\n")
        self.assertEqual(parsed.frontmatter, {})
        self.assertEqual(parsed.body, "# 标题\n")

    def test_unclosed_frontmatter_returns_whole_content(self) -> None:
        parsed = parse_frontmatter("---\nname: x\n")
        self.assertEqual(parsed.frontmatter, {})
        self.assertEqual(parsed.body, "---\nname: x\n")

    def test_broken_yaml_keeps_body(self) -> None:
        # 坏 YAML 只降级元数据：正文仍返回，skill 不会因为一行坏 YAML 消失。
        parsed = parse_frontmatter("---\nname: [unclosed\n---\n正文")
        self.assertEqual(parsed.frontmatter, {})
        self.assertEqual(parsed.body, "正文")

    def test_non_mapping_document_degrades_to_empty(self) -> None:
        self.assertEqual(parse_frontmatter("---\n- a\n- b\n---\n").frontmatter, {})

    def test_strip_frontmatter(self) -> None:
        self.assertEqual(strip_frontmatter("---\nname: x\n---\n正文"), "正文")


class SystemPromptTest(unittest.TestCase):
    def test_format_skills(self) -> None:
        self.assertEqual(format_skills_for_system_prompt([]), "")
        hidden = [
            {
                "name": "hidden",
                "description": "d",
                "filePath": "/x",
                "content": "c",
                "disableModelInvocation": True,
            }
        ]
        self.assertEqual(format_skills_for_system_prompt(hidden), "")

        block = format_skills_for_system_prompt(
            [{"name": "a&b", "description": "<d>", "filePath": "/x", "content": "c"}]
        )
        self.assertIn("<name>a&amp;b</name>", block)
        self.assertIn("<description>&lt;d&gt;</description>", block)
        self.assertIn("<location>/x</location>", block)
        self.assertIn("</available_skills>", block)


class ShellOutputTest(unittest.TestCase):
    def test_sanitize_binary_output(self) -> None:
        self.assertEqual(sanitize_binary_output("a\x00b\x1fc\t\nd\re"), "abc\t\nd\re")
        self.assertEqual(sanitize_binary_output("ok\ufff9bad"), "okbad")


if __name__ == "__main__":
    unittest.main()
