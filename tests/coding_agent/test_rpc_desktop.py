"""``modes.rpc.desktop_rpc`` 的响应数据投影。"""

import importlib.metadata
import tempfile
import unittest
from datetime import UTC, datetime
from unittest import mock

from agent.harness.session import SessionInfo
from coding_agent.app_config import VERSION
from coding_agent.core.model_access import AuthStatus
from coding_agent.core.settings import ProjectTrustStore
from coding_agent.modes.rpc.desktop_rpc import (
    RPC_COMMANDS,
    auth_status_data,
    hello_data,
    list_sessions_data,
    package_version,
    session_entry,
    trust_data,
)


def session_info(
    path: str,
    modified: datetime,
    message_count: int = 3,
) -> SessionInfo:
    return {
        "path": path,
        "id": path.rsplit("/", 1)[-1],
        "cwd": "/tmp/work",
        "created": datetime(2026, 11, 24, 9, 0, tzinfo=UTC),
        "modified": modified,
        "messageCount": message_count,
        "firstMessage": "hi",
        "allMessagesText": "hi there",
        "status": "completed",
    }


class _ProviderAuth:
    def __init__(self, statuses: dict[str, AuthStatus]) -> None:
        self._statuses = statuses
        self.asked: list[str] = []

    def get_provider_auth_status(self, provider: str) -> AuthStatus:
        self.asked.append(provider)
        return self._statuses.get(provider, {"configured": False})

    def get_provider_display_name(self, provider: str) -> str:
        return provider.title()


class TestPackageVersion(unittest.TestCase):
    def test_falls_back_to_project_version(self) -> None:
        with mock.patch(
            "importlib.metadata.version",
            side_effect=importlib.metadata.PackageNotFoundError,
        ):
            self.assertEqual(package_version(), VERSION)


class TestHelloData(unittest.TestCase):
    def test_advertises_protocol_and_all_commands(self) -> None:
        data = hello_data()
        self.assertEqual(data["protocolVersion"], 1)
        self.assertEqual(set(data["commands"]), set(RPC_COMMANDS))
        self.assertIn("list_sessions", data["commands"])
        self.assertIn("set_trust", data["commands"])
        self.assertIn("get_session_messages", data["commands"])
        self.assertNotIn("list_subagents", data["commands"])
        self.assertNotIn("get_subagent_messages", data["commands"])


class TestSessionEntries(unittest.TestCase):
    def test_projects_contract_fields_only(self) -> None:
        info = session_info(
            "/tmp/a.jsonl", datetime(2026, 11, 24, 10, 30, tzinfo=UTC), 7
        )
        entry = session_entry(info)

        self.assertNotIn("allMessagesText", entry)
        self.assertEqual(entry["messageCount"], 7)
        self.assertEqual(entry["status"], "completed")
        self.assertNotIn("model", entry)
        self.assertEqual(
            datetime.fromisoformat(entry["modified"]),
            datetime(2026, 11, 24, 10, 30, tzinfo=UTC),
        )
        self.assertEqual(entry.get("firstMessage"), "hi")

    def test_projects_status_and_model(self) -> None:
        info = session_info("/tmp/talk.jsonl", datetime(2026, 11, 24, 10, tzinfo=UTC))
        info["status"] = "failed"
        info["model"] = {"provider": "faux", "id": "faux-1"}

        entry = session_entry(info)

        self.assertEqual(entry["status"], "failed")
        self.assertEqual(entry["model"], {"provider": "faux", "id": "faux-1"})

    def test_projects_parent_session_kind(self) -> None:
        info = session_info("/tmp/child.jsonl", datetime(2026, 11, 24, 10, tzinfo=UTC))
        info["parentSessionPath"] = "/tmp/parent.jsonl"
        info["parentSessionKind"] = "subagent"

        entry = session_entry(info)

        self.assertEqual(entry["parentSessionPath"], "/tmp/parent.jsonl")
        self.assertEqual(entry["parentSessionKind"], "subagent")

    def test_listing_is_newest_first(self) -> None:
        older = session_info("/tmp/older.jsonl", datetime(2026, 11, 23, tzinfo=UTC))
        newer = session_info("/tmp/newer.jsonl", datetime(2026, 11, 24, tzinfo=UTC))

        data = list_sessions_data([older, newer])

        self.assertEqual(
            [entry["path"] for entry in data["sessions"]],
            ["/tmp/newer.jsonl", "/tmp/older.jsonl"],
        )


class TestAuthStatus(unittest.TestCase):
    def test_configured_providers_come_first(self) -> None:
        source = _ProviderAuth(
            {
                "anthropic": {
                    "configured": True,
                    "source": "oauth",
                    "label": "ada@example.com",
                }
            }
        )

        providers = auth_status_data(source)["providers"]

        self.assertEqual(providers[0]["id"], "anthropic")
        self.assertTrue(providers[0]["configured"])
        self.assertEqual(providers[0].get("source"), "oauth")
        self.assertEqual(providers[0].get("label"), "ada@example.com")
        self.assertTrue(any(not entry["configured"] for entry in providers))
        self.assertTrue(source.asked)


class TestTrustData(unittest.TestCase):
    def test_reads_and_writes_the_trust_store(self) -> None:
        with tempfile.TemporaryDirectory() as agent_dir:
            store = ProjectTrustStore(agent_dir)
            cwd = "/tmp/work"

            self.assertEqual(trust_data(store, cwd), {"path": cwd, "trusted": None})

            store.set(cwd, True)

            self.assertEqual(trust_data(store, cwd), {"path": cwd, "trusted": True})
