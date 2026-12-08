import unittest
from typing import Any

from agent.harness.compaction.branch_summarization import (
    collect_entries_for_branch_summary,
    generate_branch_summary,
    prepare_branch_entries,
)
from agent.harness.compaction.compactor import (
    calculate_context_tokens,
    compact,
    estimate_context_tokens,
    estimate_tokens,
    find_cut_point,
    find_turn_start_index,
    generate_summary,
    prepare_compaction,
    serialize_conversation,
    should_compact,
)
from agent.harness.session import SessionManager
from agent.harness.session.manager import build_session_context

from .helpers import FauxModels, assistant_message, model, tool_call, user_message

DEFAULT_COMPACTION_SETTINGS = {
    "enabled": True,
    "reserveTokens": 16384,
    "keepRecentTokens": 20000,
}


def get_or_throw(result):
    if result["ok"] is False:
        raise result["error"]
    return result["value"]


def usage(
    input_: int, output: int, cache_read: int = 0, cache_write: int = 0
) -> dict[str, Any]:
    return {
        "input": input_,
        "output": output,
        "cacheRead": cache_read,
        "cacheWrite": cache_write,
        "totalTokens": input_ + output + cache_read + cache_write,
        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0},
    }


class EntryFactory:
    def __init__(self) -> None:
        self.counter = 0

    def next_id(self) -> str:
        self.counter += 1
        return f"entry-{self.counter}"

    def message_entry(
        self, message: dict[str, Any], parent_id: str | None = None
    ) -> dict[str, Any]:
        return {
            "type": "message",
            "id": self.next_id(),
            "parentId": parent_id,
            "timestamp": "2026-01-01T00:00:00.000Z",
            "message": message,
        }

    def compaction_entry(
        self,
        summary: str,
        first_kept_entry_id: str,
        parent_id: str | None = None,
        **extra,
    ) -> dict[str, Any]:
        entry = {
            "type": "compaction",
            "id": self.next_id(),
            "parentId": parent_id,
            "timestamp": "2026-01-01T00:00:00.000Z",
            "summary": summary,
            "firstKeptEntryId": first_kept_entry_id,
            "tokensBefore": 100,
        }
        entry.update(extra)
        return entry

    def thinking_entry(
        self, thinking_level: str, parent_id: str | None = None
    ) -> dict[str, Any]:
        return {
            "type": "thinking_level_change",
            "id": self.next_id(),
            "parentId": parent_id,
            "timestamp": "2026-01-01T00:00:00.000Z",
            "thinkingLevel": thinking_level,
        }

    def model_change_entry(
        self, provider: str, model_id: str, parent_id: str | None = None
    ) -> dict[str, Any]:
        return {
            "type": "model_change",
            "id": self.next_id(),
            "parentId": parent_id,
            "timestamp": "2026-01-01T00:00:00.000Z",
            "provider": provider,
            "modelId": model_id,
        }


class TestCompaction(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.entries = EntryFactory()

    async def test_calculates_total_context_tokens(self) -> None:
        self.assertEqual(calculate_context_tokens(usage(1000, 500, 200, 100)), 1800)
        self.assertEqual(calculate_context_tokens(usage(0, 0)), 0)

    async def test_threshold(self) -> None:
        settings = {"enabled": True, "reserveTokens": 10000, "keepRecentTokens": 20000}
        self.assertTrue(should_compact(95000, 100000, settings))
        self.assertFalse(should_compact(89000, 100000, settings))
        self.assertFalse(should_compact(95000, 100000, {**settings, "enabled": False}))

    async def test_find_cut_point(self) -> None:
        entries = []
        parent_id = None
        for index in range(10):
            user_entry = self.entries.message_entry(
                user_message(f"User {index}"), parent_id
            )
            entries.append(user_entry)
            assistant_entry = self.entries.message_entry(
                assistant_message(
                    f"Assistant {index}", usage=usage(0, 100, (index + 1) * 1000, 0)
                ),
                user_entry["id"],
            )
            entries.append(assistant_entry)
            parent_id = assistant_entry["id"]
        result = find_cut_point(entries, 0, len(entries), 2500)
        self.assertEqual(entries[result["firstKeptEntryIndex"]]["type"], "message")

    async def test_cut_point_and_turn_start_edge_cases(self) -> None:
        thinking = self.entries.thinking_entry("high")
        model_change = self.entries.model_change_entry(
            "openai", "gpt-4", thinking["id"]
        )
        self.assertEqual(
            find_cut_point([thinking, model_change], 0, 2, 1),
            {"firstKeptEntryIndex": 0, "turnStartIndex": -1, "isSplitTurn": False},
        )

        branch_summary = {
            "type": "branch_summary",
            "id": self.entries.next_id(),
            "parentId": model_change["id"],
            "timestamp": "2026-01-01T00:00:00.000Z",
            "fromId": "branch",
            "summary": "branch summary",
        }
        custom_message = {
            "type": "custom_message",
            "id": self.entries.next_id(),
            "parentId": branch_summary["id"],
            "timestamp": "2026-01-01T00:00:00.000Z",
            "customType": "note",
            "content": "custom content",
            "display": True,
        }
        self.assertEqual(find_turn_start_index([thinking, branch_summary], 1, 0), 1)
        self.assertEqual(find_turn_start_index([thinking, custom_message], 1, 0), 1)
        self.assertEqual(find_turn_start_index([thinking, model_change], 1, 0), -1)
        self.assertEqual(
            find_cut_point([thinking, branch_summary, custom_message], 0, 3, 1)[
                "firstKeptEntryIndex"
            ],
            0,
        )

        tool_result = self.entries.message_entry(
            {
                "role": "toolResult",
                "toolCallId": "call-1",
                "toolName": "read",
                "content": [{"type": "text", "text": "tool output"}],
                "isError": False,
                "timestamp": 1,
            }
        )
        self.assertEqual(
            find_cut_point([tool_result], 0, 1, 1),
            {"firstKeptEntryIndex": 0, "turnStartIndex": -1, "isSplitTurn": False},
        )

        user_entry = self.entries.message_entry(user_message("user"))
        compaction = self.entries.compaction_entry(
            "summary", user_entry["id"], user_entry["id"]
        )
        assistant_entry = self.entries.message_entry(
            assistant_message("assistant"), compaction["id"]
        )
        self.assertEqual(
            find_cut_point([user_entry, compaction, assistant_entry], 0, 3, 1)[
                "firstKeptEntryIndex"
            ],
            2,
        )

    async def test_estimates_tokens_tolerates_malformed_content(self) -> None:
        # 会话 JSONL 可被手工编辑，content 的形状不受类型系统保证。
        messages = [
            {"role": "user", "content": None, "timestamp": 1},
            {"role": "assistant", "content": "plain text", "timestamp": 1},
            {"role": "assistant", "content": [{"type": "text"}], "timestamp": 1},
            {
                "role": "assistant",
                "content": [None, "x", {"type": "text", "text": 5}],
                "timestamp": 1,
            },
            {
                "role": "toolResult",
                "content": [{"type": "image"}, {"type": "text", "text": None}],
                "timestamp": 1,
            },
            {"role": "bashExecution", "command": 5, "output": None, "timestamp": 1},
        ]
        for message in messages:
            self.assertGreaterEqual(estimate_tokens(message), 0)
        self.assertGreaterEqual(estimate_tokens("not-a-message"), 0)

    async def test_estimates_tokens_for_all_roles(self) -> None:
        assistant = assistant_message("assistant", usage=usage(10, 5, 3, 2))
        assistant_with_thinking_and_tool = {**assistant}
        assistant_with_thinking_and_tool["content"] = [
            {"type": "thinking", "thinking": "thinking"},
            tool_call("call-1", "read", {"path": "file.ts"}),
        ]
        custom_string = {
            "role": "custom",
            "customType": "note",
            "content": "custom text",
            "display": True,
            "timestamp": 1,
        }
        tool_result_with_image = {
            "role": "toolResult",
            "toolCallId": "call-1",
            "toolName": "read",
            "content": [
                {"type": "text", "text": "tool text"},
                {"type": "image", "mimeType": "image/png", "data": "abc"},
            ],
            "isError": False,
            "timestamp": 1,
        }
        bash_execution = {
            "role": "bashExecution",
            "command": "npm run check",
            "output": "ok",
            "exitCode": 0,
            "cancelled": False,
            "truncated": False,
            "timestamp": 1,
        }
        branch_summary_message = {
            "role": "branchSummary",
            "summary": "branch",
            "fromId": "x",
            "timestamp": 1,
        }
        compaction_summary_message = {
            "role": "compactionSummary",
            "summary": "compact",
            "tokensBefore": 123,
            "timestamp": 1,
        }

        self.assertGreater(
            estimate_tokens({"role": "user", "content": "plain user", "timestamp": 1}),
            0,
        )
        self.assertGreater(estimate_tokens(assistant_with_thinking_and_tool), 0)
        self.assertGreater(estimate_tokens(custom_string), 0)
        self.assertGreater(estimate_tokens(tool_result_with_image), 1000)
        self.assertGreater(estimate_tokens(bash_execution), 0)
        self.assertGreater(estimate_tokens(branch_summary_message), 0)
        self.assertGreater(estimate_tokens(compaction_summary_message), 0)
        self.assertEqual(estimate_tokens({"role": "unknown", "timestamp": 1}), 0)

        self.assertIsNone(
            estimate_context_tokens([user_message("no usage")])["lastUsageIndex"]
        )
        self.assertEqual(
            estimate_context_tokens([assistant, user_message("tail")])["usageTokens"],
            20,
        )
        estimate = estimate_context_tokens(
            [
                user_message("Hello"),
                assistant,
                user_message("continue"),
                assistant_message("Partial thinking", usage=usage(0, 0)),
            ]
        )
        self.assertEqual(estimate["usageTokens"], 20)
        self.assertEqual(estimate["lastUsageIndex"], 1)
        self.assertGreater(estimate["trailingTokens"], 0)
        self.assertEqual(estimate["tokens"], 20 + estimate["trailingTokens"])

    async def test_build_session_context_with_compaction(self) -> None:
        u1 = self.entries.message_entry(user_message("1"))
        a1 = self.entries.message_entry(assistant_message("a"), u1["id"])
        u2 = self.entries.message_entry(user_message("2"), a1["id"])
        a2 = self.entries.message_entry(assistant_message("b"), u2["id"])
        compaction = self.entries.compaction_entry(
            "Summary of 1,a,2,b", u2["id"], a2["id"]
        )
        u3 = self.entries.message_entry(user_message("3"), compaction["id"])
        a3 = self.entries.message_entry(assistant_message("c"), u3["id"])
        loaded = build_session_context([u1, a1, u2, a2, compaction, u3, a3])
        self.assertEqual(len(loaded["messages"]), 5)
        self.assertEqual(loaded["messages"][0]["role"], "compactionSummary")

    async def test_tracks_model_and_thinking_level(self) -> None:
        user_entry = self.entries.message_entry(user_message("1"))
        model_change = self.entries.model_change_entry(
            "openai", "gpt-4", user_entry["id"]
        )
        assistant_entry = self.entries.message_entry(
            assistant_message("a"), model_change["id"]
        )
        thinking_change = self.entries.thinking_entry("high", assistant_entry["id"])
        loaded = build_session_context(
            [user_entry, model_change, assistant_entry, thinking_change]
        )
        self.assertEqual(loaded["model"], {"provider": "faux", "modelId": "faux-1"})
        self.assertEqual(loaded["thinkingLevel"], "high")

    async def test_serializes_conversation_tolerates_malformed_blocks(self) -> None:
        result = serialize_conversation(
            [
                {"role": "user", "content": [{"type": "text"}]},
                {
                    "role": "assistant",
                    "content": [None, {"type": "toolCall", "arguments": {}}],
                },
                {
                    "role": "toolResult",
                    "content": [{"type": "text", "text": 5}],
                },
            ]
        )
        self.assertIsInstance(result, str)

    async def test_prepares_compaction_with_previous_summary(self) -> None:
        u1 = self.entries.message_entry(user_message("user msg 1"))
        a1 = self.entries.message_entry(assistant_message("assistant msg 1"), u1["id"])
        u2 = self.entries.message_entry(user_message("user msg 2"), a1["id"])
        a2 = self.entries.message_entry(
            assistant_message("assistant msg 2", usage=usage(5000, 1000)), u2["id"]
        )
        compaction1 = self.entries.compaction_entry("First summary", u2["id"], a2["id"])
        u3 = self.entries.message_entry(user_message("user msg 3"), compaction1["id"])
        a3 = self.entries.message_entry(
            assistant_message("assistant msg 3", usage=usage(8000, 2000)), u3["id"]
        )
        path_entries = [u1, a1, u2, a2, compaction1, u3, a3]
        preparation = get_or_throw(
            prepare_compaction(path_entries, DEFAULT_COMPACTION_SETTINGS)
        )
        self.assertIsNotNone(preparation)
        self.assertEqual(preparation["previousSummary"], "First summary")
        self.assertTrue(preparation["firstKeptEntryId"])
        self.assertEqual(
            preparation["tokensBefore"],
            estimate_context_tokens(build_session_context(path_entries)["messages"])[
                "tokens"
            ],
        )

    async def test_prepare_compaction_ignores_non_dict_details(self) -> None:
        u1 = self.entries.message_entry(user_message("user msg 1"))
        a1 = self.entries.message_entry(assistant_message("assistant msg 1"), u1["id"])
        compaction = self.entries.compaction_entry(
            "First summary", u1["id"], a1["id"], details="not-a-dict"
        )
        u2 = self.entries.message_entry(user_message("user msg 2"), compaction["id"])
        a2 = self.entries.message_entry(assistant_message("assistant msg 2"), u2["id"])
        preparation = get_or_throw(
            prepare_compaction(
                [u1, a1, compaction, u2, a2],
                {"enabled": True, "reserveTokens": 100, "keepRecentTokens": 1},
            )
        )
        self.assertEqual(preparation["previousSummary"], "First summary")
        self.assertEqual(
            preparation["fileOps"], {"read": set(), "written": set(), "edited": set()}
        )

    async def test_prepares_split_turn_with_file_operations(self) -> None:
        u1 = self.entries.message_entry(user_message("user msg 1"))
        assistant_with_tool = assistant_message("assistant msg 1")
        assistant_with_tool["content"] = [
            tool_call("tool-1", "write", {"path": "written.ts"})
        ]
        a1 = self.entries.message_entry(assistant_with_tool, u1["id"])
        compaction1 = self.entries.compaction_entry(
            "First summary",
            u1["id"],
            a1["id"],
            details={"readFiles": ["old-read.ts"], "modifiedFiles": ["old-edit.ts"]},
        )
        u2 = self.entries.message_entry(user_message("large turn"), compaction1["id"])
        a2 = self.entries.message_entry(
            assistant_message("large assistant message"), u2["id"]
        )
        preparation = get_or_throw(
            prepare_compaction(
                [u1, a1, compaction1, u2, a2],
                {"enabled": True, "reserveTokens": 100, "keepRecentTokens": 1},
            )
        )
        self.assertEqual(preparation["previousSummary"], "First summary")
        self.assertTrue(preparation["isSplitTurn"])
        self.assertEqual(
            [message["role"] for message in preparation["turnPrefixMessages"]], ["user"]
        )
        self.assertIn("old-read.ts", preparation["fileOps"]["read"])
        self.assertIn("old-edit.ts", preparation["fileOps"]["edited"])
        self.assertIn("written.ts", preparation["fileOps"]["written"])

    async def test_prepares_custom_and_branch_summary_entries(self) -> None:
        branch_summary = {
            "type": "branch_summary",
            "id": self.entries.next_id(),
            "parentId": None,
            "timestamp": "2026-01-01T00:00:00.000Z",
            "fromId": "branch",
            "summary": "branch summary",
        }
        custom_message = {
            "type": "custom_message",
            "id": self.entries.next_id(),
            "parentId": branch_summary["id"],
            "timestamp": "2026-01-01T00:00:00.000Z",
            "customType": "note",
            "content": "custom content",
            "display": True,
        }
        user_entry = self.entries.message_entry(
            user_message("keep"), custom_message["id"]
        )
        assistant_entry = self.entries.message_entry(
            assistant_message("assistant"), user_entry["id"]
        )
        preparation = get_or_throw(
            prepare_compaction(
                [branch_summary, custom_message, user_entry, assistant_entry],
                {"enabled": True, "reserveTokens": 100, "keepRecentTokens": 1},
            )
        )
        self.assertEqual(
            [message["role"] for message in preparation["messagesToSummarize"]],
            ["branchSummary", "custom"],
        )

    async def test_prepare_returns_none_when_nothing_to_compact(self) -> None:
        compaction = self.entries.compaction_entry("already compacted", "entry-keep")
        self.assertIsNone(
            get_or_throw(prepare_compaction([compaction], DEFAULT_COMPACTION_SETTINGS))
        )
        self.assertIsNone(
            get_or_throw(prepare_compaction([], DEFAULT_COMPACTION_SETTINGS))
        )

    async def test_serialize_omits_thinking_blocks(self) -> None:
        message = assistant_message(
            "visible",
            content=[
                {"type": "thinking", "thinking": "hidden reasoning"},
                {"type": "text", "text": "visible"},
            ],
            usage=usage(1, 1),
        )

        serialized = serialize_conversation([message])

        self.assertNotIn("hidden reasoning", serialized)
        self.assertNotIn("[Assistant thinking]", serialized)
        self.assertIn("visible", serialized)

    async def test_serializes_conversation_with_truncated_tool_results(self) -> None:
        long_content = "x" * 5000
        result = serialize_conversation(
            [
                {
                    "role": "toolResult",
                    "toolCallId": "tc1",
                    "toolName": "read",
                    "content": [{"type": "text", "text": long_content}],
                    "isError": False,
                    "timestamp": 1,
                }
            ]
        )
        self.assertIn("[Tool result]:", result)
        self.assertIn("[... 3000 more characters truncated]", result)

    async def test_generate_summary_reasoning_options(self) -> None:
        messages = [user_message("Summarize this.")]
        reasoning_model = model(reasoning=True)
        models = FauxModels(completions=[assistant_message("## Goal\nTest summary")])
        get_or_throw(
            await generate_summary(
                messages, models, reasoning_model, 2000, None, None, None, "medium"
            )
        )
        self.assertEqual(models.complete_calls[0]["options"]["reasoning"], "medium")

        off_model = model(reasoning=True)
        models = FauxModels(completions=[assistant_message("## Goal\nTest summary")])
        get_or_throw(
            await generate_summary(
                messages, models, off_model, 2000, None, None, None, "off"
            )
        )
        self.assertNotIn("reasoning", models.complete_calls[0]["options"])

        non_reasoning_model = model(reasoning=False)
        models = FauxModels(completions=[assistant_message("## Goal\nTest summary")])
        get_or_throw(
            await generate_summary(
                messages, models, non_reasoning_model, 2000, None, None, None, "medium"
            )
        )
        self.assertNotIn("reasoning", models.complete_calls[0]["options"])

    async def test_generate_summary_prompt_content(self) -> None:
        messages = [user_message("Summarize this.")]
        models = FauxModels(completions=[assistant_message("## Goal\nTest summary")])
        summary = get_or_throw(
            await generate_summary(
                messages, models, model(), 2000, None, "focus", "old summary"
            )
        )
        self.assertIn("Test summary", summary)
        prompt_text = models.complete_calls[0]["context"]["messages"][0]["content"][0][
            "text"
        ]
        self.assertIn(
            "<previous-summary>\nold summary\n</previous-summary>", prompt_text
        )
        self.assertIn("Additional focus: focus", prompt_text)

    async def test_generate_summary_error_results(self) -> None:
        messages = [user_message("Summarize this.")]
        models = FauxModels(
            completions=[
                assistant_message("", stop_reason="error", error_message="boom")
            ]
        )
        result = await generate_summary(messages, models, model(), 2000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"].code, "summarization_failed")
        self.assertEqual(str(result["error"]), "Summarization failed: boom")

        models = FauxModels(
            completions=[
                assistant_message("", stop_reason="aborted", error_message="stopped")
            ]
        )
        result = await generate_summary(messages, models, model(), 2000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"].code, "aborted")
        self.assertEqual(str(result["error"]), "stopped")

    async def test_compact_leaves_output_limit_to_provider(self) -> None:
        messages = [user_message("Summarize this.")]
        capped_model = model(maxTokens=128000)
        models = FauxModels(
            completions=[
                assistant_message("## Goal\nTest summary"),
                assistant_message("## Original Request\nPrefix"),
            ]
        )
        preparation = {
            "firstKeptEntryId": "entry-keep",
            "messagesToSummarize": messages,
            "turnPrefixMessages": messages,
            "isSplitTurn": True,
            "tokensBefore": 600000,
            "fileOps": {"read": set(), "written": set(), "edited": set()},
            "settings": {
                "enabled": True,
                "reserveTokens": 500000,
                "keepRecentTokens": 20000,
            },
        }
        get_or_throw(await compact(preparation, models, capped_model))
        self.assertEqual(
            [("maxTokens" in call["options"]) for call in models.complete_calls],
            [False, False],
        )

    async def test_compact_reports_summary_usage(self) -> None:
        messages = [user_message("Summarize this.")]
        models = FauxModels(
            completions=[
                assistant_message("## Goal\nTest summary", usage=usage(10, 5, 3, 2)),
                assistant_message("## Original Request\nPrefix", usage=usage(1, 1)),
            ]
        )
        preparation = {
            "firstKeptEntryId": "entry-keep",
            "messagesToSummarize": messages,
            "turnPrefixMessages": messages,
            "isSplitTurn": True,
            "tokensBefore": 1000,
            "fileOps": {"read": set(), "written": set(), "edited": set()},
            "settings": {
                "enabled": True,
                "reserveTokens": 2000,
                "keepRecentTokens": 100,
            },
        }

        result = get_or_throw(await compact(preparation, models, model()))

        self.assertEqual(result["usage"]["input"], 11)
        self.assertEqual(result["usage"]["output"], 6)
        self.assertEqual(result["usage"]["cacheRead"], 3)
        self.assertEqual(result["usage"]["cacheWrite"], 2)
        self.assertEqual(result["usage"]["totalTokens"], 22)

    async def test_compact_error_results(self) -> None:
        messages = [user_message("Summarize this.")]
        preparation = {
            "firstKeptEntryId": "entry-keep",
            "messagesToSummarize": messages,
            "turnPrefixMessages": [],
            "isSplitTurn": False,
            "tokensBefore": 100,
            "fileOps": {"read": set(), "written": set(), "edited": set()},
            "settings": {
                "enabled": True,
                "reserveTokens": 2000,
                "keepRecentTokens": 20,
            },
        }
        models = FauxModels(
            completions=[
                assistant_message(
                    "", stop_reason="error", error_message="history failed"
                )
            ]
        )
        result = await compact(preparation, models, model())
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"].code, "summarization_failed")

        invalid = await compact(
            {**preparation, "messagesToSummarize": [], "firstKeptEntryId": ""},
            FauxModels(),
            model(),
        )
        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["error"].code, "invalid_session")

    async def test_compact_passes_reasoning_for_turn_prefix(self) -> None:
        messages = [user_message("Summarize this.")]
        models = FauxModels(
            completions=[assistant_message("## Original Request\nTest summary")]
        )
        preparation = {
            "firstKeptEntryId": "entry-keep",
            "messagesToSummarize": [],
            "turnPrefixMessages": messages,
            "isSplitTurn": True,
            "tokensBefore": 100,
            "fileOps": {"read": set(), "written": set(), "edited": set()},
            "settings": {
                "enabled": True,
                "reserveTokens": 2000,
                "keepRecentTokens": 20,
            },
        }
        get_or_throw(
            await compact(
                preparation, models, model(reasoning=True), None, None, "high"
            )
        )
        self.assertEqual(models.complete_calls[0]["options"]["reasoning"], "high")

    async def test_compact_turn_prefix_errors(self) -> None:
        messages = [user_message("Summarize this.")]
        preparation = {
            "firstKeptEntryId": "entry-keep",
            "messagesToSummarize": [],
            "turnPrefixMessages": messages,
            "isSplitTurn": True,
            "tokensBefore": 100,
            "fileOps": {"read": set(), "written": set(), "edited": set()},
            "settings": {
                "enabled": True,
                "reserveTokens": 2000,
                "keepRecentTokens": 20,
            },
        }
        models = FauxModels(
            completions=[
                assistant_message(
                    "", stop_reason="error", error_message="prefix failed"
                )
            ]
        )
        result = await compact(preparation, models, model())
        self.assertEqual(result["error"].code, "summarization_failed")

        models = FauxModels(
            completions=[
                assistant_message(
                    "", stop_reason="aborted", error_message="prefix stopped"
                )
            ]
        )
        result = await compact(preparation, models, model())
        self.assertEqual(result["error"].code, "aborted")
        self.assertEqual(str(result["error"]), "prefix stopped")

    async def test_compact_returns_file_details(self) -> None:
        u1 = self.entries.message_entry(user_message("read a file"))
        assistant_with_tool = assistant_message("calling tool", usage=usage(1000, 200))
        assistant_with_tool["content"] = [
            tool_call("tool-1", "read", {"path": "src/index.ts"})
        ]
        a1 = self.entries.message_entry(assistant_with_tool, u1["id"])
        u2 = self.entries.message_entry(user_message("continue"), a1["id"])
        a2 = self.entries.message_entry(
            assistant_message("done", usage=usage(4000, 500)), u2["id"]
        )
        preparation = get_or_throw(
            prepare_compaction([u1, a1, u2, a2], DEFAULT_COMPACTION_SETTINGS)
        )
        models = FauxModels(completions=[assistant_message("## Goal\nTest summary")])
        result = get_or_throw(await compact(preparation, models, model()))
        self.assertGreater(len(result["summary"]), 0)
        self.assertTrue(result["firstKeptEntryId"])
        self.assertIn("readFiles", result["details"])

    def test_excluded_bash_execution_does_not_count_toward_context(self) -> None:
        bash = {
            "role": "bashExecution",
            "command": "ls",
            "output": "x" * 4000,
            "excludeFromContext": True,
            "timestamp": 1,
        }
        included = {**bash, "excludeFromContext": False}
        assistant = assistant_message("ok", usage=usage(10, 5))

        self.assertEqual(estimate_tokens(bash), 0)
        self.assertGreater(estimate_tokens(included), 0)
        self.assertEqual(
            estimate_context_tokens([assistant, bash])["trailingTokens"], 0
        )


class BranchSummaryTest(unittest.IsolatedAsyncioTestCase):
    async def test_collects_entries_and_common_ancestor(self) -> None:
        session = SessionManager.in_memory()
        root = session.append_message(user_message("root"))
        session.append_message(user_message("branch"))
        branch_assistant = session.append_message(assistant_message("branch reply"))
        session.branch(root)
        target = session.append_message(assistant_message("main"))

        collected = await collect_entries_for_branch_summary(
            session, branch_assistant, target
        )
        self.assertEqual(
            [entry["message"]["content"][0]["text"] for entry in collected["entries"]],
            ["branch", "branch reply"],
        )
        self.assertEqual(collected["commonAncestorId"], root)

    async def test_empty_old_leaf(self) -> None:
        session = SessionManager.in_memory()
        collected = await collect_entries_for_branch_summary(session, None, "x")
        self.assertEqual(collected, {"entries": [], "commonAncestorId": None})

    async def test_prepare_branch_entries_keeps_chronological_order(self) -> None:
        session = SessionManager.in_memory()
        session.append_message(user_message("first"))
        session.append_message(assistant_message("second"))
        session.append_message(user_message("third"))
        prepared = prepare_branch_entries(session.get_branch())
        self.assertEqual(
            [message["content"][0]["text"] for message in prepared["messages"]],
            ["first", "second", "third"],
        )

    async def test_prepare_branch_entries_respects_budget(self) -> None:
        session = SessionManager.in_memory()
        session.append_message(user_message("a" * 100))
        session.append_message(assistant_message("b" * 100))
        entries = session.get_branch()
        prepared = prepare_branch_entries(entries, 10)
        self.assertEqual(len(prepared["messages"]), 0)
        full = prepare_branch_entries(entries)
        self.assertEqual(len(full["messages"]), 2)
        self.assertGreater(full["totalTokens"], 0)

    async def test_generate_branch_summary(self) -> None:
        session = SessionManager.in_memory()
        session.append_message(user_message("explore this"))
        session.append_message(assistant_message("did it"))
        entries = session.get_branch()
        models = FauxModels(completions=[assistant_message("## Goal\nBranch summary")])
        result = get_or_throw(
            await generate_branch_summary(
                entries,
                {"models": models, "model": model(), "signal": None},
            )
        )
        self.assertIn("Branch summary", result["summary"])
        self.assertIn(
            "The user explored a different conversation branch", result["summary"]
        )
        self.assertNotIn("maxTokens", models.complete_calls[0]["options"])

    async def test_generate_branch_summary_reports_usage(self) -> None:
        session = SessionManager.in_memory()
        session.append_message(user_message("explore this"))
        session.append_message(assistant_message("did it"))
        models = FauxModels(
            completions=[
                assistant_message("## Goal\nBranch summary", usage=usage(7, 3))
            ]
        )
        result = get_or_throw(
            await generate_branch_summary(
                session.get_branch(),
                {"models": models, "model": model(), "signal": None},
            )
        )

        self.assertEqual(result["usage"]["input"], 7)
        self.assertEqual(result["usage"]["output"], 3)

    async def test_generate_branch_summary_no_content(self) -> None:
        result = get_or_throw(
            await generate_branch_summary(
                [], {"models": FauxModels(), "model": model(), "signal": None}
            )
        )
        self.assertEqual(result["summary"], "No content to summarize")

    async def test_generate_branch_summary_errors(self) -> None:
        session = SessionManager.in_memory()
        session.append_message(user_message("explore"))
        entries = session.get_branch()
        models = FauxModels(
            completions=[
                assistant_message("", stop_reason="error", error_message="boom")
            ]
        )
        result = await generate_branch_summary(
            entries, {"models": models, "model": model(), "signal": None}
        )
        self.assertEqual(result["error"].code, "summarization_failed")

        models = FauxModels(
            completions=[
                assistant_message("", stop_reason="aborted", error_message="stopped")
            ]
        )
        result = await generate_branch_summary(
            entries, {"models": models, "model": model(), "signal": None}
        )
        self.assertEqual(result["error"].code, "aborted")

    async def test_custom_instructions_replace_prompt(self) -> None:
        session = SessionManager.in_memory()
        session.append_message(user_message("explore"))
        entries = session.get_branch()
        models = FauxModels(completions=[assistant_message("custom")])
        await generate_branch_summary(
            entries,
            {
                "models": models,
                "model": model(),
                "signal": None,
                "customInstructions": "Focus on X",
                "replaceInstructions": True,
            },
        )
        prompt_text = models.complete_calls[0]["context"]["messages"][0]["content"][0][
            "text"
        ]
        self.assertIn("Focus on X", prompt_text)
        self.assertNotIn("Create a structured summary", prompt_text)


if __name__ == "__main__":
    unittest.main()
