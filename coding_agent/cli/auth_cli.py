"""``auth`` 子命令：无会话检查与导出凭据。"""

import contextlib
import getpass
import json
import sys
import webbrowser
from typing import Any

from ai.auth.extension_oauth_types import (
    OAuthAuthInfo,
    OAuthDeviceCodeInfo,
    OAuthPrompt,
    OAuthSelectPrompt,
)

from ..core.model_access import AuthStorage


def _parse_auth_args(args: list[str]) -> dict[str, Any] | None:
    if not args or args[0] != "auth":
        return None
    parsed: dict[str, Any] = {
        "command": None,
        "provider": None,
        "json": False,
        "apiKey": False,
        "noBrowser": False,
    }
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
        elif arg == "--api-key":
            parsed["apiKey"] = True
        elif arg == "--no-browser":
            parsed["noBrowser"] = True
        index += 1
    return parsed


def _print_usage() -> None:
    print(
        "Usage: seed auth <check|login|logout|print-api-key|print-bearer-token> --provider <provider>",
        file=sys.stderr,
    )


class _CliOAuthCallbacks:
    """无会话登录的最小交互：打印链接、读取输入。"""

    signal = None

    def __init__(self, no_browser: bool = False) -> None:
        self.no_browser = no_browser

    def _open(self, url: str) -> None:
        if url and not self.no_browser:
            with contextlib.suppress(Exception):
                webbrowser.open(url)

    def on_auth(self, info: OAuthAuthInfo) -> None:
        url = info.get("url") or ""
        if url:
            print(f"Open: {url}")
            self._open(url)
        instructions = info.get("instructions")
        if instructions:
            print(instructions)

    def on_device_code(self, info: OAuthDeviceCodeInfo) -> None:
        print(
            f"Code: {info.get('userCode') or ''}  URL: {info.get('verificationUri') or ''}"
        )
        self._open(str(info.get("verificationUri") or ""))

    async def on_prompt(self, prompt: OAuthPrompt) -> str:
        return input(f"{prompt.get('message') or 'Value'}: ")

    def on_progress(self, message: str) -> None:
        print(message)

    async def on_manual_code_input(self) -> str:
        return input("Paste the authorization code: ")

    async def on_select(self, prompt: OAuthSelectPrompt) -> str | None:
        options = prompt.get("options") or []
        for index, option in enumerate(options):
            print(f"{index + 1}. {option.get('label') or option.get('id')}")
        answer = input("Choose: ").strip()
        if not answer.isdigit() or not 1 <= int(answer) <= len(options):
            return None
        return str(options[int(answer) - 1].get("id") or "")


async def run_auth_command(
    args: list[str], storage: AuthStorage | None = None
) -> int | None:
    """执行 auth 子命令；不是 auth 命令时返回 ``None``。"""
    parsed = _parse_auth_args(args)
    if parsed is None:
        return None
    command = parsed["command"]
    provider = parsed["provider"]
    if (
        command
        not in (
            "check",
            "print-api-key",
            "print-bearer-token",
            "logout",
            "login",
        )
        or not provider
    ):
        _print_usage()
        return 2

    auth = storage or AuthStorage.create()
    if command == "logout":
        auth.logout(str(provider))
        print(f"Logged out {provider}")
        return 0
    if command == "login":
        if parsed["apiKey"]:
            key_input = getpass.getpass(f"API key for {provider}: ")
            if not key_input:
                return 1
            auth.set(str(provider), {"type": "api_key", "key": key_input})
            print(f"Saved API key for {provider}")
            return 0
        try:
            await auth.login(str(provider), _CliOAuthCallbacks(parsed["noBrowser"]))
        except Exception as error:  # noqa: BLE001
            print(f"Login failed for {provider}: {error}", file=sys.stderr)
            return 1
        print(f"Logged in {provider}")
        return 0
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
