"""用于查看和管理 provider 认证的小型 CLI。"""

import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from .auth.types import AuthPrompt, OAuthCredential, ProviderAuthInteraction
from .providers.all import builtin_providers
from .utils.abort_signal import AbortSignal

AUTH_FILE = "auth.json"

PROVIDERS = [
    provider for provider in builtin_providers() if provider.auth.oauth is not None
]


def prompt(question: str) -> str:
    return input(question)


def load_auth() -> dict[str, OAuthCredential]:
    path = Path(AUTH_FILE)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def save_auth(auth: dict[str, OAuthCredential]) -> None:
    Path(AUTH_FILE).write_text(json.dumps(auth, indent=2), encoding="utf-8")


def answer_prompt(auth_prompt: AuthPrompt) -> str:
    if auth_prompt["type"] == "select":
        print(f"\n{auth_prompt['message']}")
        options = auth_prompt.get("options") or []
        for index, option in enumerate(options):
            print(f"  {index + 1}. {option.get('label', '')}")
        choice = int(prompt(f"Enter number (1-{len(options)}): ")) - 1
        if choice < 0 or choice >= len(options):
            raise RuntimeError("Invalid selection")
        return options[choice]["id"]
    placeholder = (
        f" ({placeholder_value})"
        if (placeholder_value := auth_prompt.get("placeholder"))
        else ""
    )
    return prompt(f"{auth_prompt['message']}{placeholder}: ")


async def login(provider_id: str) -> None:
    provider = next((entry for entry in PROVIDERS if entry.id == provider_id), None)
    if provider is None:
        raise RuntimeError(f"Unknown provider: {provider_id}")
    oauth = provider.auth.oauth
    if oauth is None:
        raise RuntimeError(f"Unknown provider: {provider_id}")

    def notify(event: Any) -> None:
        event_type = event.get("type")
        if event_type == "auth_url":
            print(f"\nOpen this URL in your browser:\n{event.get('url')}")
            if instructions_value := event.get("instructions"):
                print(instructions_value)
        elif event_type == "device_code":
            print(f"\nOpen this URL in your browser:\n{event.get('verificationUri')}")
            print(f"Enter code: {event.get('userCode')}")
        elif event_type in ("info", "progress"):
            print(event.get("message", ""))

    interaction = ProviderAuthInteraction(
        signal=AbortSignal(),
        prompt=lambda auth_prompt: _async_value(answer_prompt(auth_prompt)),
        notify=notify,
    )
    credential = await oauth.login(
        interaction, {"getDeviceId": lambda: str(uuid.uuid4())}
    )
    auth = load_auth()
    auth[provider_id] = credential
    save_auth(auth)
    print(f"\nCredentials saved to {AUTH_FILE}")


async def _async_value(value: str) -> str:
    return value


async def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else None
    if not command or command in ("help", "--help", "-h"):
        provider_list = "\n".join(
            f"  {provider.id:<20} {provider.name}" for provider in PROVIDERS
        )
        print(
            "Usage: seed <command> [provider]\n\nCommands:\n"
            "  login [provider]  Login to an OAuth provider\n"
            "  list              List available providers\n\n"
            f"Providers:\n{provider_list}"
        )
        return
    if command == "list":
        for provider in PROVIDERS:
            print(f"{provider.id:<20} {provider.name}")
        return
    if command == "login":
        provider_id = args[1] if len(args) > 1 else None
        if not provider_id:
            for index, provider in enumerate(PROVIDERS):
                print(f"  {index + 1}. {provider.name}")
            index = int(prompt(f"Enter number (1-{len(PROVIDERS)}): ")) - 1
            provider_id = PROVIDERS[index].id if 0 <= index < len(PROVIDERS) else None
        if not provider_id or not any(
            provider.id == provider_id for provider in PROVIDERS
        ):
            raise RuntimeError(f"Unknown provider: {provider_id or ''}")
        await login(provider_id)
        return
    raise RuntimeError(f"Unknown command: {command}")


def run() -> None:
    """Entry point: run ``main`` and exit non-zero on failure."""
    try:
        asyncio.run(main())
    except Exception as error:
        print(f"Error: {error}", file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    run()
