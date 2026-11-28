"""OpenAI ChatGPT 的 OAuth 浏览器流程。"""

import asyncio
import errno
import math
import re
import secrets
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, TypedDict, cast
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from ...utils.abort_signal import AbortController, AbortSignal
from ...utils.abort_signals import combine_abort_signals
from ...utils.clock import now_ms
from ...utils.oauth_page import oauth_error_html, oauth_success_html
from ...utils.provider_env import get_provider_env_value
from ..types import (
    AuthManualCodePrompt,
    LoginOptions,
    ModelAuth,
    OAuthAuth,
    OAuthCredential,
    ProviderAuthInteraction,
)
from .oauth_http import request
from .pkce import generate_pkce

# Every login registers a new client with this ID; OpenAI returns the issued
# client ID in the callback.
DYNAMIC_CLIENT_ID = "dynamic_agent_client"
AGENT_NAME_HINT = "Seed"
UUID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
RESOURCE = "https://api.openai.com/v1"
CALLBACK_HOST = get_provider_env_value("SEED_OAUTH_CALLBACK_HOST") or "127.0.0.1"
CALLBACK_PORT = 1455
CALLBACK_PATH = "/auth/callback"
REDIRECT_URI = f"http://127.0.0.1:{CALLBACK_PORT}{CALLBACK_PATH}"
DIRECT_TOKEN_SCOPE = "chatgpt.tokens.use.direct"
SCOPE = f"openid profile email offline_access resource.invoke {DIRECT_TOKEN_SCOPE}"
# Refresh this long before the real expiry so a request never starts with a token
# about to expire.
EXPIRY_MARGIN_MS = 3 * 60 * 1000


class AuthorizationResult(TypedDict):
    code: str
    clientId: str


class TokenResponse(TypedDict, total=False):
    access_token: Any
    refresh_token: Any
    expires_in: Any
    id_token: Any
    scope: Any


class ChatGPTTokenResponse(TypedDict):
    access: str
    refresh: str
    expires: float


class ChatGPTCredential(OAuthCredential, total=False):
    clientId: str
    scopes: list[str]


@dataclass
class CallbackServer:
    server: asyncio.AbstractServer
    result: asyncio.Future[AuthorizationResult]
    connections: set[asyncio.StreamWriter] = field(default_factory=set)


def random_value() -> str:
    return secrets.token_urlsafe(32)


def _query(url: str) -> dict[str, str]:
    return {
        key: values[0]
        for key, values in parse_qs(urlsplit(url).query, keep_blank_values=True).items()
    }


def authorization_result_from_callback(
    url: str, expected_state: str
) -> AuthorizationResult:
    query = _query(url)
    code = query.get("code")
    if not code:
        raise RuntimeError("Missing authorization code")
    state = query.get("state")
    if not state:
        raise RuntimeError("Missing OAuth state")
    if state != expected_state:
        raise RuntimeError("OAuth state mismatch")
    client_id = (query.get("client_id") or "").strip()
    if not client_id:
        raise RuntimeError(
            "OpenAI OAuth registration callback did not contain an issued client ID"
        )
    return {"code": code, "clientId": client_id}


def authorization_result_from_manual_input(
    input: str, expected_state: str
) -> AuthorizationResult:
    value = input.strip()
    try:
        parts = urlsplit(value)
    except ValueError:
        raise RuntimeError("Paste the full callback URL from the browser") from None
    expected = urlsplit(REDIRECT_URI)
    origin = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
    expected_origin = urlunsplit((expected.scheme, expected.netloc, "", "", ""))
    if origin != expected_origin or parts.path != expected.path:
        raise RuntimeError(f"The pasted callback URL must start with {REDIRECT_URI}")
    query = _query(value)
    error = query.get("error")
    if error:
        raise RuntimeError(f"ChatGPT authorization failed: {error}")
    return authorization_result_from_callback(value, expected_state)


async def start_callback_server(expected_state: str) -> CallbackServer:
    loop = asyncio.get_running_loop()
    result: asyncio.Future[AuthorizationResult] = loop.create_future()
    result.add_done_callback(lambda future: future.cancelled() or future.exception())
    connections: set[asyncio.StreamWriter] = set()

    async def send_html(writer: asyncio.StreamWriter, status: int, body: str) -> None:
        payload = body.encode("utf-8")
        head = (
            f"HTTP/1.1 {status} {_STATUS_TEXT.get(status, 'OK')}\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(payload)}\r\n"
            "Connection: close\r\n\r\n"
        )
        writer.write(head.encode("ascii") + payload)
        with suppress(ConnectionError, asyncio.CancelledError):
            await writer.drain()

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        connections.add(writer)
        try:
            request_line = await reader.readline()
            while True:
                header = await reader.readline()
                if header in (b"\r\n", b"\n", b""):
                    break
            parts = request_line.decode("latin-1").split()
            target = parts[1] if len(parts) >= 2 else "/"
            url = urlsplit(target)
            if url.path != CALLBACK_PATH:
                await send_html(
                    writer, 404, oauth_error_html("Callback route not found.")
                )
                return

            query = {
                key: values[0]
                for key, values in parse_qs(url.query, keep_blank_values=True).items()
            }
            error = query.get("error")
            if error:
                await send_html(
                    writer,
                    400,
                    oauth_error_html("ChatGPT was not connected.", f"Error: {error}"),
                )
                if not result.done():
                    result.set_exception(
                        RuntimeError(f"ChatGPT authorization failed: {error}")
                    )
                return

            try:
                authorization_result = authorization_result_from_callback(
                    target, expected_state
                )
            except RuntimeError as failure:
                await send_html(writer, 400, oauth_error_html(str(failure)))
                return

            await send_html(
                writer,
                200,
                oauth_success_html(
                    "ChatGPT authentication completed. You can close this window."
                ),
            )
            if not result.done():
                result.set_result(authorization_result)
        except Exception:  # noqa: BLE001 - the browser only sees a page
            await send_html(
                writer,
                500,
                oauth_error_html("Internal error while processing the callback."),
            )
        finally:
            connections.discard(writer)
            writer.close()
            with suppress(ConnectionError, asyncio.CancelledError):
                await writer.wait_closed()

    server = await asyncio.start_server(handle, host=CALLBACK_HOST, port=CALLBACK_PORT)
    return CallbackServer(server=server, result=result, connections=connections)


async def request_token(form: dict[str, str], signal: AbortSignal) -> TokenResponse:
    response = await request(
        "POST",
        TOKEN_URL,
        form=form,
        headers={
            "accept": "application/json",
            "content-type": "application/x-www-form-urlencoded",
        },
        signal=signal,
    )
    if not response.ok:
        raise RuntimeError(
            f"OpenAI OAuth token request failed ({response.status}): "
            f"{response.text or response.status_text}"
        )
    data = response.body
    if not isinstance(data, dict):
        raise RuntimeError("OpenAI OAuth token response must be an object")  # noqa: TRY004 - response validation
    return cast("TokenResponse", data)


def require_token_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(f"OpenAI OAuth token response has invalid {field}")
    return value


def credential_from_token_response(
    token: TokenResponse, client_id: str
) -> ChatGPTCredential:
    access = require_token_string(token.get("access_token"), "access_token")
    refresh = require_token_string(token.get("refresh_token"), "refresh_token")
    scope = require_token_string(token.get("scope"), "scope")
    expires_in = token.get("expires_in")
    if (
        not isinstance(expires_in, (int, float))
        or not math.isfinite(expires_in)
        or expires_in <= 0
    ):
        raise RuntimeError("OpenAI OAuth token response has invalid expires_in")
    scopes = [entry for entry in re.split(r"\s+", scope.strip()) if entry]
    if DIRECT_TOKEN_SCOPE not in scopes:
        raise RuntimeError(f"OpenAI OAuth grant did not include {DIRECT_TOKEN_SCOPE}")
    return {
        "type": "oauth",
        "access": access,
        "refresh": refresh,
        "expires": now_ms() + expires_in * 1000 - EXPIRY_MARGIN_MS,
        "clientId": client_id,
        "scopes": scopes,
    }


async def exchange_authorization_code(
    code: str, verifier: str, client_id: str, signal: AbortSignal
) -> ChatGPTCredential:
    token = await request_token(
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": REDIRECT_URI,
            "resource": RESOURCE,
        },
        signal,
    )
    # Seed does not use the ID token; the presence check is part of the contract.
    id_token = token.get("id_token")
    if not isinstance(id_token, str) or not id_token.strip():
        raise RuntimeError("OpenAI OAuth token response did not contain an ID token")
    return credential_from_token_response(token, client_id)


async def refresh_access_token(
    credential: OAuthCredential, signal: AbortSignal
) -> ChatGPTCredential:
    client_id = credential.get("clientId") if isinstance(credential, dict) else None
    if not isinstance(client_id, str) or not client_id.strip():
        raise RuntimeError(
            "Stored OpenAI OAuth credential does not contain an issued client ID; reconnect ChatGPT"
        )
    token = await request_token(
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": credential["refresh"],
            "resource": RESOURCE,
        },
        signal,
    )
    return credential_from_token_response(token, client_id)


def agent_host_id(device_id: str | None) -> str:
    """OpenAI identifies each installation ("agent host") by a stable URI such as ``urn:uuid:<uuid>``."""
    if not device_id or not UUID_PATTERN.match(device_id):
        raise RuntimeError(
            "Sign in with ChatGPT requires a device ID (UUID) for this installation"
        )
    return f"urn:uuid:{device_id.lower()}"


async def login_open_ai_chat_gpt(
    interaction: ProviderAuthInteraction, options: LoginOptions | None = None
) -> ChatGPTCredential:
    get_device_id = (options or {}).get("getDeviceId")
    host_id = agent_host_id(get_device_id() if get_device_id is not None else None)
    pkce = generate_pkce()
    state = random_value()
    nonce = random_value()
    # Without this server, the browser's callback would reach whatever else holds
    # the port (another pending login or the Codex CLI), which rejects it as a
    # state mismatch. Fail with a clear error instead.
    try:
        callback = await start_callback_server(state)
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            raise RuntimeError(
                f"Port {CALLBACK_PORT} is in use, probably by an unfinished login in another seed "
                "session or by the Codex CLI. Cancel that login and try again."
            ) from error
        raise

    authorization_url = (
        AUTHORIZE_URL
        + "?"
        + urlencode(
            {
                "client_id": DYNAMIC_CLIENT_ID,
                "agent_name_hint": (options or {}).get("agentName") or AGENT_NAME_HINT,
                "ext_agent_host_id": host_id,
                "response_type": "code",
                "redirect_uri": REDIRECT_URI,
                "resource": RESOURCE,
                "scope": SCOPE,
                "state": state,
                "code_challenge": pkce["challenge"],
                "code_challenge_method": "S256",
                "nonce": nonce,
            }
        )
    )
    interaction.notify(
        {
            "type": "auth_url",
            "url": authorization_url,
            "instructions": (
                "Complete sign-in in your browser. If the callback does not complete, paste the "
                "final redirect URL here."
            ),
        }
    )

    manual_abort = AbortController()
    combined = combine_abort_signals([manual_abort.signal, interaction.signal])
    manual_signal: AbortSignal = combined.signal or interaction.signal

    async def manual() -> AuthorizationResult:
        manual_prompt: AuthManualCodePrompt = {
            "type": "manual_code",
            "message": "Complete login in your browser, or paste the final redirect URL here:",
            "placeholder": REDIRECT_URI,
            "signal": manual_signal,
        }
        input = await interaction.prompt(manual_prompt)
        return authorization_result_from_manual_input(input, state)

    manual_task = asyncio.ensure_future(manual())
    try:
        await asyncio.wait(
            {callback.result, manual_task}, return_when=asyncio.FIRST_COMPLETED
        )
        authorization_result = (
            callback.result.result() if callback.result.done() else manual_task.result()
        )
        interaction.notify(
            {
                "type": "progress",
                "message": "Exchanging authorization code for tokens...",
            }
        )
        return await exchange_authorization_code(
            authorization_result["code"],
            pkce["verifier"],
            authorization_result["clientId"],
            interaction.signal,
        )
    except Exception:
        if interaction.signal.aborted:
            raise RuntimeError("Login cancelled") from None
        raise
    finally:
        manual_abort.abort()
        combined.cleanup()
        if not manual_task.done():
            manual_task.cancel()
        callback.server.close()
        for writer in list(callback.connections):
            writer.close()


async def _refresh(credential: OAuthCredential, signal: AbortSignal) -> OAuthCredential:
    return await refresh_access_token(credential, signal)


async def _to_auth(credential: OAuthCredential) -> ModelAuth:
    return {"apiKey": credential["access"]}


openai_chat_gpto_auth = OAuthAuth(
    name="OpenAI (ChatGPT subscription)",
    is_subscription=True,
    login_label="Sign in with ChatGPT",
    login=login_open_ai_chat_gpt,
    refresh=_refresh,
    to_auth=_to_auth,
)


_STATUS_TEXT: dict[int, str] = {
    200: "OK",
    400: "Bad Request",
    404: "Not Found",
    500: "Internal Server Error",
}
