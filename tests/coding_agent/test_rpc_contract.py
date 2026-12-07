"""桌面端 RPC fixtures 的 schema 校验、命令表对齐与 extension_ui_request 行形状。"""

import asyncio
import json
import tempfile
import unittest
import uuid
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from agent.harness.session import (
    CURRENT_SESSION_VERSION,
    SessionManager,
    list_sessions_from_dir,
)
from coding_agent.modes.rpc.desktop_rpc import (
    RPC_COMMANDS,
    list_sessions_data,
    session_messages_data,
)
from coding_agent.modes.rpc.rpc_mode import _RpcExtensionUIContext

ROOT = Path(__file__).resolve().parents[2] / "ui/desktop/internal/rpc"


def load(relative: str) -> dict:
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


class TestContractFixtures(unittest.TestCase):
    def test_every_fixture_line_matches_schema(self) -> None:
        rpc = load("schemas/rpc.schema.json")
        payloads = {
            "hello": load("schemas/hello.schema.json"),
            "list_sessions": load("schemas/list_sessions.schema.json"),
            "get_auth_status": load("schemas/auth_trust.schema.json")["$defs"][
                "authStatus"
            ],
            "get_trust": load("schemas/auth_trust.schema.json")["$defs"]["trust"],
            "set_trust": load("schemas/auth_trust.schema.json")["$defs"]["trust"],
        }
        record = Draft202012Validator(rpc, format_checker=FormatChecker())

        for path in sorted((ROOT / "fixtures").glob("*/*.jsonl")):
            for lineno, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1
            ):
                row = json.loads(line)
                with self.subTest(
                    fixture=path.name, scenario=path.parent.name, line=lineno
                ):
                    self.assertEqual(
                        list(record.iter_errors(row)),
                        [],
                        f"{path.relative_to(ROOT)}:{lineno}",
                    )
                    if row.get("type") != "response" or not row.get("success"):
                        continue
                    payload_schema = payloads.get(row["command"])
                    if payload_schema is None:
                        continue
                    validator = Draft202012Validator(
                        payload_schema, format_checker=FormatChecker()
                    )
                    self.assertEqual(
                        list(validator.iter_errors(row.get("data"))),
                        [],
                        f"{path.relative_to(ROOT)}:{lineno} data",
                    )

    def test_hello_advertises_the_implemented_commands(self) -> None:
        rows = [
            json.loads(line)
            for line in (ROOT / "fixtures/hello/server.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        hello = next(row for row in rows if row.get("command") == "hello")

        self.assertEqual(hello["data"]["commands"], list(RPC_COMMANDS))
        self.assertIn("get_session_messages", hello["data"]["commands"])
        self.assertNotIn("list_subagents", hello["data"]["commands"])
        self.assertNotIn("get_subagent_messages", hello["data"]["commands"])


class TestExtensionUICustomEvent(unittest.TestCase):
    """扩展 UI 的 customEvent 行：字段名与取值按跨语言契约逐字对齐。"""

    def test_custom_event_row(self) -> None:
        lines: list[dict] = []
        context = _RpcExtensionUIContext(lines.append, {})
        payload = {
            "id": "0199d1f0-6a2b-7c3d-9e4f-5a6b7c8d9e0f",
            "description": "inspect the auth flow",
            "status": "running",
            "sessionPath": "/tmp/sessions/child.jsonl",
        }

        context.emitCustomEvent("subagent", payload)

        self.assertEqual(len(lines), 1)
        row = lines[0]
        self.assertEqual(set(row), {"type", "id", "method", "customType", "payload"})
        self.assertEqual(row["type"], "extension_ui_request")
        self.assertEqual(row["method"], "customEvent")
        self.assertEqual(row["customType"], "subagent")
        self.assertEqual(row["payload"], payload)
        # id 每行新生成，且是标准 uuid 字符串。
        self.assertEqual(str(uuid.UUID(row["id"])), row["id"])


def _assistant(
    stop_reason: str, provider: str = "faux", model_id: str = "faux-1"
) -> dict:
    return {
        "role": "assistant",
        "content": [{"type": "text", "text": "done"}],
        "api": "faux",
        "provider": provider,
        "model": model_id,
        "stopReason": stop_reason,
        "timestamp": 0,
    }


def _write_session(
    directory: Path,
    session_id: str,
    created: str,
    parent_file: str | None,
    name: str,
    messages: list[dict],
    kind: str | None = None,
    version: int = CURRENT_SESSION_VERSION,
) -> str:
    """按会话文件格式直接写一个会话：头、session_info、若干消息条目。"""
    header: dict[str, object] = {
        "type": "session",
        "version": version,
        "id": session_id,
        "timestamp": created,
        "cwd": "/tmp/work",
    }
    if parent_file is not None:
        header["parentSession"] = parent_file
    if kind is not None:
        header["parentSessionKind"] = kind
    entries: list[dict] = [header]
    parent_id: str | None = None
    if name:
        entries.append(
            {
                "type": "session_info",
                "id": f"{session_id}-info",
                "parentId": None,
                "timestamp": created,
                "name": name,
            }
        )
        parent_id = f"{session_id}-info"
    for index, message in enumerate(messages):
        entry_id = f"{session_id}-{index}"
        entries.append(
            {
                "type": "message",
                "id": entry_id,
                "parentId": parent_id,
                "timestamp": created,
                "message": message,
            }
        )
        parent_id = entry_id
    path = directory / f"{session_id}.jsonl"
    path.write_text(
        "".join(
            f"{json.dumps(entry, separators=(',', ':'), ensure_ascii=False)}\n"
            for entry in entries
        ),
        encoding="utf-8",
    )
    return str(path)


class TestListSessionMetadata(unittest.TestCase):
    """``list_sessions`` 的 status/model 是通用会话属性，不绑定任何插件。"""

    def test_infers_status_and_model_from_the_last_assistant(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parent = str(root / "parent.jsonl")
            user = {"role": "user", "content": [{"type": "text", "text": "hi"}]}
            _write_session(
                root,
                "done",
                "2026-11-24T09:00:00+00:00",
                parent,
                "done task",
                [user, _assistant("stop")],
            )
            _write_session(
                root,
                "failed",
                "2026-11-24T10:00:00+00:00",
                parent,
                "failed task",
                [user, _assistant("error", provider="other", model_id="other-1")],
            )
            _write_session(
                root,
                "aborted",
                "2026-11-24T11:00:00+00:00",
                parent,
                "aborted task",
                [user, _assistant("aborted")],
            )
            _write_session(
                root,
                "quiet",
                "2026-11-24T12:00:00+00:00",
                parent,
                "quiet task",
                [user],
            )
            # 模型取最后一条 assistant；状态也由它决定。
            _write_session(
                root,
                "switched",
                "2026-11-24T13:00:00+00:00",
                parent,
                "switched task",
                [
                    user,
                    _assistant("stop", provider="faux", model_id="faux-1"),
                    _assistant("stop", provider="other", model_id="other-2"),
                ],
            )

            infos = asyncio.run(list_sessions_from_dir(str(root)))
            data = list_sessions_data(infos)
            by_id = {entry["id"]: entry for entry in data["sessions"]}

            # 行为等价：旧的 list_subagents 用 build_session_context() 取模型，
            # 单次扫描得到的 model 必须与它一致（同一批文件、同一条 assistant）。
            for session_id in ("done", "failed", "switched"):
                context = SessionManager.open(
                    by_id[session_id]["path"]
                ).build_session_context()
                context_model = context["model"]
                self.assertIsNotNone(context_model)
                assert context_model is not None
                self.assertEqual(
                    by_id[session_id]["model"],
                    {
                        "provider": context_model["provider"],
                        "id": context_model["modelId"],
                    },
                )
        self.assertEqual(set(by_id), {"done", "failed", "aborted", "quiet", "switched"})
        self.assertEqual(by_id["done"]["status"], "completed")
        self.assertEqual(by_id["done"]["model"], {"provider": "faux", "id": "faux-1"})
        self.assertEqual(by_id["failed"]["status"], "failed")
        self.assertEqual(
            by_id["failed"]["model"], {"provider": "other", "id": "other-1"}
        )
        # aborted 同样属于失败终态；没有 assistant 的会话为 failed 且无 model。
        self.assertEqual(by_id["aborted"]["status"], "failed")
        self.assertEqual(by_id["quiet"]["status"], "failed")
        self.assertNotIn("model", by_id["quiet"])
        self.assertEqual(
            by_id["switched"]["model"], {"provider": "other", "id": "other-2"}
        )
        # 子会话与普通会话一样出现在 list_sessions，过滤是客户端投影。
        self.assertEqual(by_id["done"]["parentSessionPath"], parent)
        for entry in data["sessions"]:
            self.assertIn("status", entry)
            self.assertNotIn("allMessagesText", entry)


def _write_tree(root: Path) -> dict[str, str]:
    """写一棵会话树：父、直接子（内部会话）、孙、fork 与无父子会话。"""
    user = {"role": "user", "content": [{"type": "text", "text": "hi"}]}
    parent = _write_session(
        root, "parent", "2026-11-24T09:00:00+00:00", None, "parent", [user]
    )
    child = _write_session(
        root,
        "child",
        "2026-11-24T09:10:00+00:00",
        parent,
        "child task",
        [user, _assistant("stop")],
        kind="subagent",
    )
    grandchild = _write_session(
        root,
        "grandchild",
        "2026-11-24T09:20:00+00:00",
        child,
        "grandchild task",
        [user, _assistant("stop")],
        kind="subagent",
    )
    forked = _write_session(
        root,
        "forked",
        "2026-11-24T09:30:00+00:00",
        parent,
        "forked work",
        [user, _assistant("stop")],
    )
    stranger = _write_session(
        root,
        "stranger",
        "2026-11-24T09:40:00+00:00",
        None,
        "stranger",
        [user, _assistant("stop")],
    )
    return {
        "parent": parent,
        "child": child,
        "grandchild": grandchild,
        "forked": forked,
        "stranger": stranger,
    }


class TestGetSessionMessages(unittest.TestCase):
    """``get_session_messages`` 用通用后代规则校验，允许 fork 与内部子会话。"""

    def test_returns_direct_child_and_grandchild_messages(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = _write_tree(root)

            child_data, child_error = session_messages_data(
                str(root), tree["parent"], tree["child"]
            )
            grandchild_data, grandchild_error = session_messages_data(
                str(root), tree["parent"], tree["grandchild"]
            )

        self.assertEqual(child_error, "")
        assert child_data is not None
        self.assertEqual(child_data["name"], "child task")
        self.assertEqual(
            [message["role"] for message in child_data["messages"]],
            ["user", "assistant"],
        )
        self.assertEqual(grandchild_error, "")
        assert grandchild_data is not None
        self.assertEqual(grandchild_data["name"], "grandchild task")

    def test_allows_fork_children(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = _write_tree(root)

            data, error = session_messages_data(
                str(root), tree["parent"], tree["forked"]
            )

        self.assertEqual(error, "")
        assert data is not None
        self.assertEqual(data["name"], "forked work")

    def test_rejects_paths_outside_the_session_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = _write_tree(root)
            outside = Path(directory).parent / "outside.jsonl"

            data, error = session_messages_data(str(root), tree["parent"], str(outside))

        self.assertIsNone(data)
        self.assertIn("session 目录", error)

    def test_rejects_missing_files_without_creating_them(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = _write_tree(root)
            missing = root / "missing.jsonl"

            data, error = session_messages_data(str(root), tree["parent"], str(missing))

            self.assertFalse(missing.exists())

        self.assertIsNone(data)
        self.assertIn("文件不存在", error)

    def test_rejects_non_descendants(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = _write_tree(root)
            # 子会话看另一个fork：不是它的后代。
            data, error = session_messages_data(
                str(root), tree["child"], tree["forked"]
            )
            sibling_data, sibling_error = session_messages_data(
                str(root), tree["parent"], tree["stranger"]
            )

        self.assertIsNone(data)
        self.assertIn("不是当前会话的后代会话", error)
        self.assertIsNone(sibling_data)
        self.assertIn("不是当前会话的后代会话", sibling_error)

    def test_rejects_the_parent_session_itself(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = _write_tree(root)

            data, error = session_messages_data(
                str(root), tree["parent"], tree["parent"]
            )

        self.assertIsNone(data)
        self.assertIn("不是当前会话的后代会话", error)

    def test_rejects_cyclic_parent_pointers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = _write_tree(root)
            cycle_a = str(root / "cycle-a.jsonl")
            cycle_b = str(root / "cycle-b.jsonl")
            user = {"role": "user", "content": [{"type": "text", "text": "hi"}]}
            _write_session(
                root, "cycle-a", "2026-11-24T10:00:00+00:00", cycle_b, "a", [user]
            )
            _write_session(
                root, "cycle-b", "2026-11-24T10:10:00+00:00", cycle_a, "b", [user]
            )

            data, error = session_messages_data(str(root), tree["parent"], cycle_a)

        self.assertIsNone(data)
        self.assertIn("不是当前会话的后代会话", error)
