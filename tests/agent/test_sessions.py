"""``agent.harness.session.SessionManager`` 的树、上下文与持久化行为。"""

import json
import os
import shutil
import tempfile
import unittest

from agent.harness.session import SessionManager

from .helpers import assistant_message, user_message


class InMemorySessionTest(unittest.TestCase):
    def test_appends_messages_and_builds_context(self) -> None:
        session = SessionManager.in_memory()
        session.append_message(user_message("one"))
        session.append_message(assistant_message("two"))
        context = session.build_session_context()
        self.assertEqual(
            [message["role"] for message in context["messages"]],
            ["user", "assistant"],
        )

    def test_tracks_model_and_thinking_level(self) -> None:
        session = SessionManager.in_memory()
        session.append_message(user_message("one"))
        session.append_model_change("openai", "gpt-4.1")
        session.append_thinking_level_change("high")
        context = session.build_session_context()
        self.assertEqual(context["thinkingLevel"], "high")
        self.assertEqual(context["model"], {"provider": "openai", "modelId": "gpt-4.1"})

    def test_supports_branching(self) -> None:
        session = SessionManager.in_memory()
        user1 = session.append_message(user_message("one"))
        assistant1 = session.append_message(assistant_message("two"))
        session.append_message(user_message("three"))
        session.branch(user1)
        session.append_message(assistant_message("branched"))
        branch_ids = [entry["id"] for entry in session.get_branch()]
        self.assertIn(user1, branch_ids)
        self.assertNotIn(assistant1, branch_ids)
        context = session.build_session_context()
        self.assertEqual(
            [message["role"] for message in context["messages"]],
            ["user", "assistant"],
        )

    def test_supports_resetting_leaf_to_root(self) -> None:
        session = SessionManager.in_memory()
        session.append_message(user_message("one"))
        session.reset_leaf()
        self.assertIsNone(session.get_leaf_id())
        self.assertEqual(session.build_session_context()["messages"], [])

    def test_reconstructs_compaction_summaries(self) -> None:
        session = SessionManager.in_memory()
        session.append_message(user_message("one"))
        session.append_message(assistant_message("two"))
        user2 = session.append_message(user_message("three"))
        session.append_message(assistant_message("four"))
        session.append_compaction("summary", user2, 1234)
        session.append_message(user_message("five"))
        context = session.build_session_context()
        self.assertEqual(context["messages"][0]["role"], "compactionSummary")
        self.assertEqual(len(context["messages"]), 4)

    def test_supports_branch_summary(self) -> None:
        session = SessionManager.in_memory()
        user1 = session.append_message(user_message("one"))
        summary_id = session.branch_with_summary(user1, "summary text")
        summary_entry = session.get_entry(summary_id)
        self.assertIsNotNone(summary_entry)
        assert summary_entry is not None
        self.assertEqual(summary_entry["type"], "branch_summary")
        self.assertEqual(summary_entry["parentId"], user1)
        self.assertEqual(summary_entry["fromId"], user1)
        context = session.build_session_context()
        self.assertEqual(context["messages"][1]["role"], "branchSummary")

    def test_supports_custom_message_entries(self) -> None:
        session = SessionManager.in_memory()
        session.append_message(user_message("one"))
        session.append_custom_message_entry("custom", "hello", True, {"ok": True})
        context = session.build_session_context()
        self.assertEqual(context["messages"][1]["role"], "custom")

    def test_normalizes_session_names(self) -> None:
        session = SessionManager.in_memory()
        session.append_session_info(" hello\nworld\r\nagain ")
        self.assertEqual(session.get_session_name(), "hello world again")

    def test_labels(self) -> None:
        session = SessionManager.in_memory()
        user1 = session.append_message(user_message("one"))
        session.append_label_change(user1, "checkpoint")
        self.assertEqual(session.get_label(user1), "checkpoint")
        session.append_label_change(user1, None)
        self.assertIsNone(session.get_label(user1))

    def test_ignores_assistant_message_without_model_fields(self) -> None:
        session = SessionManager.in_memory()
        session.append_message({"role": "assistant", "content": [], "timestamp": 2})
        context = session.build_session_context()
        self.assertIsNone(context["model"])

    def test_tree_exposes_children_and_labels(self) -> None:
        session = SessionManager.in_memory()
        user1 = session.append_message(user_message("one"))
        assistant1 = session.append_message(assistant_message("two"))
        session.append_label_change(assistant1, "checkpoint")
        roots = session.get_tree()
        self.assertEqual([node["entry"]["id"] for node in roots], [user1])
        self.assertEqual(roots[0]["children"][0]["entry"]["id"], assistant1)
        self.assertEqual(roots[0]["children"][0].get("label"), "checkpoint")


class JsonlSessionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="seed-agent-session-")
        self.addCleanup(self._cleanup)

    def _cleanup(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_persists_and_reopens(self) -> None:
        session = SessionManager.create(self.temp_dir, self.temp_dir)
        user1 = session.append_message(user_message("one"))
        session_file = session.get_session_file()
        assert session_file is not None
        self.assertFalse(os.path.exists(session_file))

        assistant1 = session.append_message(assistant_message("two"))
        session.append_label_change(user1, "checkpoint")
        session.append_session_info("name")
        session.branch(user1)
        session.append_message(assistant_message("branched"))

        reopened = SessionManager.open(session_file, self.temp_dir)
        context = reopened.build_session_context()
        self.assertEqual(
            [message["role"] for message in context["messages"]],
            ["user", "assistant"],
        )
        self.assertEqual(reopened.get_label(user1), "checkpoint")
        self.assertEqual(reopened.get_session_name(), "name")
        self.assertNotEqual(reopened.get_leaf_id(), assistant1)

    def test_rejects_unsupported_session_version(self) -> None:
        path = os.path.join(self.temp_dir, "old.jsonl")
        with open(path, "w", encoding="utf-8") as file:
            file.write(
                json.dumps(
                    {
                        "type": "session",
                        "version": 2,
                        "id": "old",
                        "timestamp": "2026-01-01T00:00:00.000Z",
                        "cwd": self.temp_dir,
                    }
                )
                + "\n"
            )

        with self.assertRaises(RuntimeError):
            SessionManager.open(path, self.temp_dir)

    def test_branched_session_keeps_retained_labels_and_parent(self) -> None:
        session = SessionManager.create(self.temp_dir, self.temp_dir)
        user1 = session.append_message(user_message("one"))
        assistant1 = session.append_message(assistant_message("two"))
        session.append_label_change(user1, "checkpoint")
        source_file = session.get_session_file()
        assert source_file is not None

        branch_file = session.create_branched_session(assistant1)
        assert branch_file is not None
        self.assertTrue(os.path.exists(branch_file))

        reopened = SessionManager.open(branch_file, self.temp_dir)
        self.assertEqual(reopened.get_label(user1), "checkpoint")
        header = reopened.get_header()
        assert header is not None
        self.assertEqual(header.get("parentSession"), source_file)
        self.assertEqual(
            [
                message["role"]
                for message in reopened.build_session_context()["messages"]
            ],
            ["user", "assistant"],
        )

    def test_writes_header_and_tree_entries(self) -> None:
        session = SessionManager.create(self.temp_dir, self.temp_dir)
        session.append_message(user_message("one"))
        session.append_message(assistant_message("two"))
        session_file = session.get_session_file()
        assert session_file is not None
        with open(session_file, encoding="utf-8") as file:
            lines = [line for line in file.read().split("\n") if line]
        header = json.loads(lines[0])
        self.assertEqual(header["type"], "session")
        self.assertEqual(header["version"], 3)
        entries = [json.loads(line) for line in lines[1:]]
        for entry in entries:
            self.assertIsInstance(entry["id"], str)
            self.assertIn("parentId", entry)
