"""桌面端 RPC fixtures 的 schema 校验与命令表对齐。"""

import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from coding_agent.modes.rpc.desktop_rpc import RPC_COMMANDS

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
