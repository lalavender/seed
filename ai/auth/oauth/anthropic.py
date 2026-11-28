"""Anthropic OAuth 流程。"""

import base64
import json
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from ...utils.abort_signal import AbortSignal
from ...utils.clock import now_ms
from ...utils.provider_env import get_provider_env_value
from ..types import (
    LoginOptions,
    ModelAuth,
    OAuthAuth,
    OAuthCredential,
    ProviderAuthInteraction,
)
from .callback_server import (
    OAuthCallbackServer,
    OAuthCallbackServerOptions,
    start_o_auth_callback_server,
    wait_for_callback_or_manual_input,
)
from .oauth_http import request
from .pkce import generate_pkce

CLIENT_ID = base64.b64decode("OWQxYzI1MGEtZTYxYi00NGQ5LTg4ZWQtNTk0NGQxOTYyZjVl").decode(
    "ascii"
)
AUTHORIZE_URL = "https://claude.ai/oauth/authorize"
TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
CALLBACK_HOST = get_provider_env_value("SEED_OAUTH_CALLBACK_HOST") or "127.0.0.1"
# Preferred so the port can be forwarded into containers or over SSH. Anthropic
# accepts any loopback port, so login falls back to a free port when this one
# cannot be bound.
CALLBACK_PORT = 53692
CALLBACK_PATH = "/callback"
REDIRECT_URI = f"http://localhost:{CALLBACK_PORT}{CALLBACK_PATH}"
COPY_CODE_REDIRECT_URI = "https://platform.claude.com/oauth/code/callback"
ANTHROPIC_BROWSER_LOGIN_METHOD = "browser"
ANTHROPIC_COPY_CODE_LOGIN_METHOD = "copy_code"
SCOPES = "org:create_api_key user:profile user:inference user:sessions:claude_code user:mcp_servers user:file_upload"


def parse_authorization_input(input: str) -> dict[str, str]:
    """Parse a pasted redirect URL, ``code#state`` pair, query string, or bare code."""
    value = input.strip()
    if not value:
        return {}

    try:
        parts = urlsplit(value)
    except ValueError:
        parts = None
    if parts is not None and (parts.scheme or parts.netloc) and parts.query:
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        parsed: dict[str, str] = {}
        if code_value := query.get("code"):
            parsed["code"] = code_value
        if state_value := query.get("state"):
            parsed["state"] = state_value
        return parsed

    if "#" in value:
        code, _, state = value.partition("#")
        parsed = {"code": code}
        if state:
            parsed["state"] = state
        return parsed

    if "code=" in value:
        query = {key: values[0] for key, values in parse_qs(value.lstrip("?")).items()}
        parsed = {}
        if code_value := query.get("code"):
            parsed["code"] = code_value
        if state_value := query.get("state"):
            parsed["state"] = state_value
        return parsed

    return {"code": value}


def format_error_details(error: BaseException) -> str:
    details: list[str] = [f"{type(error).__name__}: {error}"]
    code = getattr(error, "code", None)
    if code:
        details.append(f"code={code}")
    errno = getattr(error, "errno", None)
    if errno is not None:
        details.append(f"errno={errno}")
    cause = getattr(error, "cause", None)
    if cause is not None:
        details.append(
            f"cause={format_error_details(cause) if isinstance(cause, BaseException) else cause}"
        )
    return "; ".join(details)


async def post_json(url: str, body: dict[str, str | int], signal: AbortSignal) -> str:
    response = await request(
        "POST",
        url,
        json_body=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        signal=signal,
        timeout_ms=30_000,
    )
    if not response.ok:
        raise RuntimeError(
            f"HTTP request failed. status={response.status}; url={url}; body={response.text}"
        )
    return response.text


async def exchange_authorization_code(
    code: str, state: str, verifier: str, redirect_uri: str, signal: AbortSignal
) -> OAuthCredential:
    try:
        response_body = await post_json(
            TOKEN_URL,
            {
                "grant_type": "authorization_code",
                "client_id": CLIENT_ID,
                "code": code,
                "state": state,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            },
            signal,
        )
    except Exception as error:
        raise RuntimeError(
            f"Token exchange request failed. url={TOKEN_URL}; redirect_uri={redirect_uri}; "
            f"response_type=authorization_code; details={format_error_details(error)}"
        ) from error

    try:
        token_data = json_loads(response_body)
    except ValueError as error:
        raise RuntimeError(
            f"Token exchange returned invalid JSON. url={TOKEN_URL}; body={response_body}; "
            f"details={format_error_details(error)}"
        ) from error

    return {
        "type": "oauth",
        "refresh": str(token_data["refresh_token"]),
        "access": str(token_data["access_token"]),
        "expires": now_ms() + float(token_data["expires_in"]) * 1000 - 5 * 60 * 1000,
    }


async def login_anthropic(
    interaction: ProviderAuthInteraction, _options: LoginOptions | None = None
) -> OAuthCredential:
    pkce = generate_pkce()
    verifier = pkce["verifier"]

    async def try_start_callback_server(port: int) -> OAuthCallbackServer[str]:
        options: OAuthCallbackServerOptions[str] = OAuthCallbackServerOptions(
            provider_name="Anthropic",
            host=CALLBACK_HOST,
            port=port,
            path=CALLBACK_PATH,
            redirect_host="localhost",
            state=verifier,
            complete=lambda code: _identity(code),
            signal=interaction.signal,
        )
        return await start_o_auth_callback_server(options)

    # Without a callback server, login continues with the pasted redirect URL.
    callback: OAuthCallbackServer[str] | None
    try:
        callback = await try_start_callback_server(CALLBACK_PORT)
    except OSError:
        try:
            callback = await try_start_callback_server(0)
        except OSError:
            callback = None
    redirect_uri = callback.redirect_uri if callback is not None else REDIRECT_URI

    try:
        auth_params = urlencode(
            {
                "code": "true",
                "client_id": CLIENT_ID,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": SCOPES,
                "code_challenge": pkce["challenge"],
                "code_challenge_method": "S256",
                "state": verifier,
            }
        )
        interaction.notify(
            {
                "type": "auth_url",
                "url": f"{AUTHORIZE_URL}?{auth_params}",
                "instructions": (
                    "Complete login in your browser. If the browser is on another machine, "
                    "paste the final redirect URL here."
                ),
            }
        )

        result = await wait_for_callback_or_manual_input(
            interaction,
            callback,
            {
                "message": (
                    "Complete login in your browser, or paste the authorization code / "
                    "redirect URL here:"
                ),
                "placeholder": redirect_uri,
            },
        )
        code: str | None = None
        state = verifier
        if result["type"] == "callback":
            code = result["value"]
        else:
            parsed = parse_authorization_input(result["input"])
            if parsed.get("state") and parsed["state"] != verifier:
                raise RuntimeError("OAuth state mismatch")
            code = parsed.get("code")
            state = parsed.get("state") or verifier

        if not code:
            raise RuntimeError("Missing authorization code")
        interaction.notify(
            {
                "type": "progress",
                "message": "Exchanging authorization code for tokens...",
            }
        )
        return await exchange_authorization_code(
            code, state, verifier, redirect_uri, interaction.signal
        )
    finally:
        if callback is not None:
            callback.close()


async def login_anthropic_copy_code(
    interaction: ProviderAuthInteraction, _options: LoginOptions | None = None
) -> OAuthCredential:
    pkce = generate_pkce()
    verifier = pkce["verifier"]
    auth_params = urlencode(
        {
            "code": "true",
            "client_id": CLIENT_ID,
            "response_type": "code",
            "redirect_uri": COPY_CODE_REDIRECT_URI,
            "scope": SCOPES,
            "code_challenge": pkce["challenge"],
            "code_challenge_method": "S256",
            "state": verifier,
        }
    )
    interaction.notify(
        {
            "type": "auth_url",
            "url": f"{AUTHORIZE_URL}?{auth_params}",
            "instructions": (
                "Complete login in your browser, then copy the code Anthropic shows and paste it here."
            ),
        }
    )

    input = await interaction.prompt(
        {
            "type": "manual_code",
            "message": "Paste the code Anthropic shows after you sign in:",
            "placeholder": "code#state",
            "signal": interaction.signal,
        }
    )
    parsed = parse_authorization_input(input)
    if parsed.get("state") and parsed["state"] != verifier:
        raise RuntimeError("OAuth state mismatch")
    if not parsed.get("code"):
        raise RuntimeError("Missing authorization code")
    interaction.notify(
        {"type": "progress", "message": "Exchanging authorization code for tokens..."}
    )
    return await exchange_authorization_code(
        parsed["code"],
        parsed.get("state") or verifier,
        verifier,
        COPY_CODE_REDIRECT_URI,
        interaction.signal,
    )


async def refresh_anthropic_token(
    refresh_token: str, signal: AbortSignal
) -> OAuthCredential:
    try:
        response_body = await post_json(
            TOKEN_URL,
            {
                "grant_type": "refresh_token",
                "client_id": CLIENT_ID,
                "refresh_token": refresh_token,
            },
            signal,
        )
    except Exception as error:
        raise RuntimeError(
            f"Anthropic token refresh request failed. url={TOKEN_URL}; "
            f"details={format_error_details(error)}"
        ) from error

    try:
        data = json_loads(response_body)
    except ValueError as error:
        raise RuntimeError(
            f"Anthropic token refresh returned invalid JSON. url={TOKEN_URL}; body={response_body}; "
            f"details={format_error_details(error)}"
        ) from error

    return {
        "type": "oauth",
        "refresh": str(data["refresh_token"]),
        "access": str(data["access_token"]),
        "expires": now_ms() + float(data["expires_in"]) * 1000 - 5 * 60 * 1000,
    }


async def _login(
    interaction: ProviderAuthInteraction, options: LoginOptions | None = None
) -> OAuthCredential:
    method = await interaction.prompt(
        {
            "type": "select",
            "message": "Select Anthropic login method:",
            "options": [
                {
                    "id": ANTHROPIC_BROWSER_LOGIN_METHOD,
                    "label": "Browser login (default)",
                },
                {
                    "id": ANTHROPIC_COPY_CODE_LOGIN_METHOD,
                    "label": "Copy code login (headless)",
                },
            ],
        }
    )
    if method == ANTHROPIC_COPY_CODE_LOGIN_METHOD:
        return await login_anthropic_copy_code(interaction, options)
    if method != ANTHROPIC_BROWSER_LOGIN_METHOD:
        raise RuntimeError(f"Unknown Anthropic login method: {method}")
    return await login_anthropic(interaction, options)


async def _refresh(credential: OAuthCredential, signal: AbortSignal) -> OAuthCredential:
    return await refresh_anthropic_token(credential["refresh"], signal)


async def _to_auth(credential: OAuthCredential) -> ModelAuth:
    return {"apiKey": credential["access"]}


async def _identity(code: str) -> str:
    return code


anthropic_o_auth = OAuthAuth(
    name="Anthropic (Claude Pro/Max)",
    is_subscription=True,
    login=_login,
    refresh=_refresh,
    to_auth=_to_auth,
)


def json_loads(text: str) -> dict[str, Any]:
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object")  # noqa: TRY004 - callers catch ValueError
    return parsed
