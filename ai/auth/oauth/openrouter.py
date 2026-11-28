"""OpenRouter OAuth 流程。"""

import uuid
from typing import Any, cast
from urllib.parse import parse_qs, urlencode, urlsplit

from ...utils.abort_signal import AbortController, AbortError, AbortSignal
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
from .oauth_http import HttpResponse, request
from .pkce import generate_pkce

AUTHORIZE_URL = "https://openrouter.ai/auth"
TOKEN_URL = "https://openrouter.ai/api/v1/auth/keys"
LOGIN_TIMEOUT_MS = 5 * 60 * 1000
TOKEN_EXCHANGE_TIMEOUT_MS = 30_000
MAX_SAFE_INTEGER = 2**53 - 1


def get_callback_host() -> str:
    return get_provider_env_value("SEED_OAUTH_CALLBACK_HOST") or "127.0.0.1"


def parse_authorization_input(input: str) -> str | None:
    """Extract the authorization code from a pasted redirect URL, query string, or code."""
    value = input.strip()
    if not value:
        return None

    try:
        parts = urlsplit(value)
    except ValueError:
        parts = None
    if parts is not None and parts.query:
        code = parse_qs(parts.query).get("code")
        if code:
            return str(code[0])
    elif "code=" in value:
        code = parse_qs(value.lstrip("?")).get("code")
        if code:
            return str(code[0])
        return None
    return value


def error_detail(body: Any) -> str | None:
    if not isinstance(body, dict):
        return None
    for name in ("error_description", "message", "error"):
        value = body.get(name)
        if isinstance(value, str):
            return value
    nested = body.get("error")
    if isinstance(nested, dict):
        message = nested.get("message")
        if isinstance(message, str):
            return message
    return None


async def exchange_authorization_code(
    code: str, verifier: str, signal: AbortSignal
) -> OAuthCredential:
    if signal.aborted:
        raise RuntimeError("Login cancelled")

    controller = AbortController()

    def on_abort() -> None:
        controller.abort(signal.reason)

    signal.add_event_listener("abort", on_abort, once=True)

    try:
        response: HttpResponse = await request(
            "POST",
            TOKEN_URL,
            json_body={
                "code": code,
                "code_verifier": verifier,
                "code_challenge_method": "S256",
            },
            headers={"accept": "application/json", "content-type": "application/json"},
            signal=controller.signal,
            timeout_ms=TOKEN_EXCHANGE_TIMEOUT_MS,
        )
    except AbortError as error:
        if signal.aborted:
            raise RuntimeError("Login cancelled") from error
        raise RuntimeError("OpenRouter OAuth token exchange timed out") from error
    except Exception as error:
        if signal.aborted:
            raise RuntimeError("Login cancelled") from error
        if controller.signal.aborted:
            raise RuntimeError("OpenRouter OAuth token exchange timed out") from error
        raise
    finally:
        signal.remove_event_listener("abort", on_abort)

    body: Any = response.body if isinstance(response.body, dict) else {}
    if response.ok and not response.json_valid:
        raise RuntimeError("OpenRouter OAuth returned invalid JSON")
    if not response.ok:
        detail = error_detail(body)
        raise RuntimeError(
            f"OpenRouter OAuth key exchange failed (HTTP {response.status})"
            + (f": {detail}" if detail else "")
        )

    key = body.get("key")
    if not isinstance(key, str) or not key:
        raise RuntimeError('OpenRouter OAuth response carries no "key"')

    return {"type": "oauth", "access": key, "refresh": "", "expires": MAX_SAFE_INTEGER}


async def login_open_router(
    interaction: ProviderAuthInteraction, _options: LoginOptions | None = None
) -> OAuthCredential:
    pkce = generate_pkce()
    verifier = pkce["verifier"]
    # OpenRouter sends no `state`; the random path keeps stray requests from
    # completing the sign-in.
    callback_options: OAuthCallbackServerOptions[OAuthCredential] = (
        OAuthCallbackServerOptions(
            provider_name="OpenRouter",
            host=get_callback_host(),
            port=0,
            path=f"/oauth/callback/{uuid.uuid4()}",
            complete=lambda code: exchange_authorization_code(
                code, verifier, interaction.signal
            ),
            signal=interaction.signal,
            timeout_ms=LOGIN_TIMEOUT_MS,
        )
    )
    callback: OAuthCallbackServer[OAuthCredential] = await start_o_auth_callback_server(
        callback_options
    )

    try:
        authorize_url = (
            AUTHORIZE_URL
            + "?"
            + urlencode(
                {
                    "callback_url": callback.redirect_uri,
                    "code_challenge": pkce["challenge"],
                    "code_challenge_method": "S256",
                }
            )
        )
        interaction.notify(
            {
                "type": "progress",
                "message": f"Listening for OpenRouter OAuth callback on {callback.redirect_uri}",
            }
        )
        interaction.notify(
            {
                "type": "auth_url",
                "url": authorize_url,
                "instructions": (
                    "Complete sign-in in your browser. If the browser is on another machine, "
                    "paste the final redirect URL here."
                ),
            }
        )

        result = await wait_for_callback_or_manual_input(
            interaction,
            callback,
            {
                "message": (
                    "Complete sign-in in your browser, or paste the authorization code / "
                    "redirect URL here:"
                ),
                "placeholder": callback.redirect_uri,
            },
        )
        if result["type"] == "callback":
            return cast("OAuthCredential", result["value"])
        code = parse_authorization_input(result["input"])
        if not code:
            raise RuntimeError("Missing authorization code")
        interaction.notify(
            {
                "type": "progress",
                "message": "Exchanging authorization code for an API key...",
            }
        )
        return await exchange_authorization_code(code, verifier, interaction.signal)
    finally:
        callback.close()


async def _refresh(
    credential: OAuthCredential, _signal: AbortSignal
) -> OAuthCredential:
    return credential


async def _to_auth(credential: OAuthCredential) -> ModelAuth:
    return {"apiKey": credential["access"]}


open_router_o_auth = OAuthAuth(
    name="OpenRouter OAuth",
    login_label="Sign in with OpenRouter",
    login=login_open_router,
    refresh=_refresh,
    to_auth=_to_auth,
    is_subscription=False,
)
