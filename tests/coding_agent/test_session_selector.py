"""TUI 会话选择器：内部子会话隐藏、级联删除只处理非空 kind、fork 不受影响。"""

import asyncio
import json
import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from agent.harness.session import CURRENT_SESSION_VERSION, SessionInfo
from coding_agent.modes.interactive.components.selectors.session_selector import (
    delete_session_file,
    visible_sessions,
)


def _write_session(
    directory: Path,
    session_id: str,
    parent_file: str | None = None,
    kind: str | None = "subagent",
) -> str:
    """写一个最小会话文件：头部可按需带 parentSession 与 parentSessionKind。"""
    header: dict[str, object] = {
        "type": "session",
        "version": CURRENT_SESSION_VERSION,
        "id": session_id,
        "timestamp": "2026-12-07T09:00:00+00:00",
        "cwd": "/tmp/work",
    }
    if parent_file is not None:
        header["parentSession"] = parent_file
        if kind is not None:
            header["parentSessionKind"] = kind
    path = directory / f"{session_id}.jsonl"
    path.write_text(f"{json.dumps(header, separators=(',', ':'))}\n", encoding="utf-8")
    return str(path)


def _info(path: str, kind: str | None = None) -> SessionInfo:
    """构造选择器需要的会话元数据。"""
    info: SessionInfo = {
        "path": path,
        "id": Path(path).stem,
        "cwd": "/tmp/work",
        "created": datetime(2026, 12, 7, 9, 0, tzinfo=UTC),
        "modified": datetime(2026, 12, 7, 9, 0, tzinfo=UTC),
        "messageCount": 2,
        "firstMessage": "hi",
    }
    if kind is not None:
        info["parentSessionKind"] = kind
    return info


def _delete_without_trash(path: str) -> dict[str, object]:
    """trash 不可用时走 unlink 分支，才能真正观察到文件消失。"""
    with mock.patch("subprocess.run", side_effect=FileNotFoundError):
        return asyncio.run(delete_session_file(path))


class TestVisibleSessions(unittest.TestCase):
    def test_hides_every_internal_child_session(self) -> None:
        sessions = [
            _info("/tmp/parent.jsonl"),
            # 宿主只认「非空 kind = 内部子会话」，不解释具体值。
            _info("/tmp/child.jsonl", "subagent"),
            _info("/tmp/plugin-child.jsonl", "some-plugin"),
            # 空 kind 是用户可见分支（fork 与旧数据）。
            _info("/tmp/forked.jsonl", ""),
            _info("/tmp/plain.jsonl", None),
        ]

        visible = visible_sessions(sessions)

        self.assertEqual(
            [session["path"] for session in visible],
            ["/tmp/parent.jsonl", "/tmp/forked.jsonl", "/tmp/plain.jsonl"],
        )


class TestCascadeDelete(unittest.TestCase):
    def test_deleting_a_parent_removes_its_descendants(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parent = _write_session(root, "parent", None)
            child = _write_session(root, "child", parent)
            grandchild = _write_session(root, "grandchild", child)
            sibling = _write_session(root, "sibling", None)
            # 另一种插件的内部子会话同样参与级联删除。
            plugin_child = _write_session(
                root, "plugin-child", parent, kind="some-plugin"
            )
            # fork 分支同样写 parentSession，但 kind 为空，不能被级联删除。
            forked = _write_session(root, "forked", parent, kind=None)

            result = _delete_without_trash(parent)

            self.assertEqual(result, {"ok": True, "method": "unlink"})
            self.assertFalse(Path(parent).exists())
            self.assertFalse(Path(child).exists())
            self.assertFalse(Path(grandchild).exists())
            self.assertFalse(Path(plugin_child).exists())
            # 不是子会话的文件不受影响。
            self.assertTrue(Path(sibling).exists())
            self.assertTrue(Path(forked).exists())

    def test_child_deletion_failure_aborts_the_parent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parent = _write_session(root, "parent", None)
            child = _write_session(root, "child", parent)

            real_unlink = os.unlink

            def fake_unlink(path: str) -> None:
                if path.endswith("child.jsonl"):
                    raise OSError("权限不足")
                real_unlink(path)

            with (
                mock.patch("subprocess.run", side_effect=FileNotFoundError),
                mock.patch("os.unlink", side_effect=fake_unlink),
            ):
                result = asyncio.run(delete_session_file(parent))

            self.assertFalse(result["ok"])
            self.assertIn("权限不足", result.get("error", ""))
            # 子会话没删掉，父会话必须保留，避免留下无法回看的子文件。
            self.assertTrue(Path(parent).exists())
            self.assertTrue(Path(child).exists())

    def test_self_referencing_parent_does_not_recurse_forever(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # 损坏的父指针：文件把自己记为父会话。
            path = str(root / "loop.jsonl")
            _write_session(root, "loop", path)

            result = _delete_without_trash(path)

            self.assertEqual(result, {"ok": True, "method": "unlink"})
            self.assertFalse(Path(path).exists())
