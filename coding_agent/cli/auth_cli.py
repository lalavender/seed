"""``auth`` 子命令：无会话检查与导出凭据。"""

import json
import sys
from typing import Any

from ..core.model_access import AuthStorage


def _parse_auth_args(args: list[str]) -> dict[str, Any] | None:
    if not args or args[0] != "auth":
        return None
    parsed: dict[str, Any] = {"command": None, "provider": None, "json": False}
    if len(args) < 2:
        return parsed
    parsed["command"] = args[1]
    index = 2
    while index < len(args):
        arg = args[index]
        if arg == "--provider" and index + 1 < len(args):
            index += 1
            parsed["provider"] = args[index]
        elif arg == "--model" and index + 1 < len(args):
            index += 1
            model = args[index]
            if parsed["provider"] is None and "/" in model:
                parsed["provider"] = model.split("/", 1)[0]
        elif arg == "--json":
            parsed["json"] = True
        index += 1
    return parsed


def _print_usage() -> None:
    print(
        "Usage: seed auth <check|print-api-key|print-bearer-token> --provider <provider>",
        file=sys.stderr,
    )


async def run_auth_command(
    args: list[str], storage: AuthStorage | None = None
) -> int | None:
    """执行 auth 子命令；不是 auth 命令时返回 ``None``。"""
    parsed = _parse_auth_args(args)
    if parsed is None:
        return None
    command = parsed["command"]
    provider = parsed["provider"]
    if command not in ("check", "print-api-key", "print-bearer-token") or not provider:
        _print_usage()
        return 2

    auth = storage or AuthStorage.create()
    key = await auth.get_api_key(str(provider))
    if command == "check":
        ready = bool(key)
        if parsed["json"]:
            print(json.dumps({"provider": provider, "configured": ready}))
        else:
            print("ready" if ready else "not_ready")
        return 0 if ready else 1
    if not key:
        print(f"No credential for provider: {provider}", file=sys.stderr)
        return 1
    print(key)
    return 0
