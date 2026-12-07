import unittest
import uuid

import agent.harness.session.uuid as uuid_module
from agent.harness.messages import (
    bash_execution_to_text,
    convert_to_llm,
    create_branch_summary_message,
    create_compaction_summary_message,
    create_custom_message,
)
from agent.harness.utils.truncate import (
    format_size,
    truncate_head,
    truncate_line,
    truncate_tail,
)

from .helpers import assistant_message, user_message


def byte_length(content: str) -> int:
    return len(content.encode("utf-8"))


class TestTruncate(unittest.TestCase):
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

    def test_partial_line_takes_priority_over_line_limit(self) -> None:
        # 单行超字节上限且 maxLines=1 时，截断原因是 bytes，不能因行数刚好为 1 改报 lines。
        result = truncate_tail("X" * 3000, {"maxBytes": 100, "maxLines": 1})
        self.assertTrue(result["lastLinePartial"])
        self.assertEqual(result["truncatedBy"], "bytes")
        self.assertEqual(result["content"], "X" * 100)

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


class TestUuid(unittest.TestCase):
    def test_uuidv7_is_version_seven_and_monotonic(self) -> None:
        ids = [uuid_module.uuidv7() for _ in range(50)]

        self.assertEqual(len(set(ids)), len(ids))
        self.assertTrue(all(uuid.UUID(value).version == 7 for value in ids))
        self.assertLessEqual(ids, sorted(ids))


class TestMessages(unittest.TestCase):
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
            {
                "role": "system",
                "content": "follow-up instructions",
                "timestamp": 6,
            },
            assistant_message("reply"),
        ]
        converted = convert_to_llm(messages)
        self.assertEqual(
            [m["role"] for m in converted],
            ["user", "user", "user", "user", "user", "system", "assistant"],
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


if __name__ == "__main__":
    unittest.main()
