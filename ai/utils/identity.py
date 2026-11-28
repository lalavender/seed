"""客户端身份信息。"""

import platform
import sys
from typing import Any, Literal, NotRequired, TypedDict, cast
from urllib.parse import urlsplit

from .version import SEED_AI_VERSION


class CustomUserAgent(TypedDict):
    custom: str


# "detailed": `seed/<version> (<platform>; <runtime>/<runtime version>; <arch>)`;
# "short": `seed`; `{custom}`: the given value.
type UserAgentMode = Literal["short", "detailed"] | CustomUserAgent


class ClientAttribution(TypedDict):
    """Who requests are attributed to. ``getAttributionHeaders()`` maps the fields to each provider's headers."""

    # App name: OpenRouter app title, NVIDIA invoke origin (first letter upper-cased), OpenCode client.
    name: str
    # App URL: OpenRouter `HTTP-Referer`, the app's identity in OpenRouter's rankings, grouped by origin.
    url: str
    # App categories, e.g. ``["cli-agent"]``: OpenRouter `X-OpenRouter-Categories`, comma-separated.
    categories: NotRequired[list[str]]


# seed's attribution, used by pi-agent-core, pi-durable, and the coding agent.
SEED_ATTRIBUTION: ClientAttribution = {
    "name": "seed",
    "url": "https://pi.dev",
    "categories": ["cli-agent"],
}


class ClientIdentity(TypedDict, total=False):
    """How pi-ai identifies the calling app to providers.

    Every field is optional; absent fields use pi-ai's defaults: a detailed
    ``User-Agent`` with pi-ai's version and no attribution headers. Plain JSON, so
    it can be persisted.
    """

    # Default: "detailed".
    userAgent: UserAgentMode
    # Provider attribution headers. Absent or None: none; None also turns off
    # attribution set by a merged identity.
    attribution: ClientAttribution | None
    # Version in the detailed `User-Agent`. Default: the pi-ai version.
    version: str


class ClientIdentityTarget(TypedDict):
    """The provider and endpoint a request goes to."""

    provider: str
    baseUrl: str


NVIDIA_NIM_HOST = "integrate.api.nvidia.com"
OPENCODE_HOST = "opencode.ai"


def merge_client_identity(*sources: ClientIdentity | None) -> ClientIdentity | None:
    """Merge identities field by field; later sources win and absent fields are skipped."""
    merged: ClientIdentity | None = None
    for source in sources:
        if not source:
            continue
        current: ClientIdentity = (
            cast("ClientIdentity", dict(merged)) if merged is not None else {}
        )
        if "userAgent" in source:
            current["userAgent"] = source["userAgent"]
        if "attribution" in source:
            current["attribution"] = source["attribution"]
        if "version" in source:
            current["version"] = source["version"]
        merged = current
    return merged


def get_client_version(identity: ClientIdentity | None = None) -> str:
    """The version in the detailed ``User-Agent``."""
    return (identity or {}).get("version") or SEED_AI_VERSION


def _runtime_description() -> str | None:
    """The runtime part of the detailed ``User-Agent``.

    Upstream reports ``node/<version>`` or ``bun/<version>``; this port runs on the
    Python runtime, so it reports that instead.
    """
    return f"cpython/{platform.python_version()}"


def format_user_agent(identity: ClientIdentity | None = None) -> str:
    """The ``User-Agent`` value of an identity."""
    mode: Any = (identity or {}).get("userAgent") or "detailed"
    if isinstance(mode, dict):
        return str(mode["custom"])
    if mode == "short":
        return "seed"
    product = f"seed/{get_client_version(identity)}"
    runtime = _runtime_description()
    if not runtime:
        return f"{product} (browser)"
    return f"{product} ({_platform()}; {runtime}; {_machine()})"


def _matches_host(base_url: str, expected_host: str) -> bool:
    try:
        return urlsplit(base_url).hostname == expected_host
    except ValueError:
        return False


def _is_open_router(target: ClientIdentityTarget) -> bool:
    return target["provider"] == "openrouter" or "openrouter.ai" in target["baseUrl"]


def _is_nvidia_nim(target: ClientIdentityTarget) -> bool:
    return target["provider"] == "nvidia" or _matches_host(
        target["baseUrl"], NVIDIA_NIM_HOST
    )


def _is_open_code(target: ClientIdentityTarget) -> bool:
    return target["provider"] in ("opencode", "opencode-go") or _matches_host(
        target["baseUrl"], OPENCODE_HOST
    )


def get_attribution_headers(
    target: ClientIdentityTarget, identity: ClientIdentity | None = None
) -> dict[str, str]:
    """Provider attribution headers of an identity for a request target; empty when attribution is off."""
    attribution = (identity or {}).get("attribution")
    if not attribution:
        return {}
    name = attribution["name"]
    url = attribution["url"]
    categories = attribution.get("categories")
    if _is_open_router(target):
        headers = {"HTTP-Referer": url, "X-OpenRouter-Title": name}
        if categories:
            headers["X-OpenRouter-Categories"] = ",".join(categories)
        return headers
    # NVIDIA expects a capitalized origin, such as `Seed`.
    if _is_nvidia_nim(target):
        return {"X-BILLING-INVOKE-ORIGIN": name[:1].upper() + name[1:]}
    if _is_open_code(target):
        return {"x-opencode-client": name}
    return {}


def get_open_code_session_headers(
    target: ClientIdentityTarget, session_id: str | None
) -> dict[str, str] | None:
    """OpenCode's per-conversation routing header, for requests to OpenCode only."""
    return (
        {"x-opencode-session": session_id}
        if session_id and _is_open_code(target)
        else None
    )


def get_identity_headers(
    target: ClientIdentityTarget, identity: ClientIdentity | None = None
) -> dict[str, str]:
    """Default headers an identity adds to a request: ``User-Agent`` and provider attribution.

    APIs apply them below model, provider, and request headers, so configured
    headers override them and ``None`` request headers remove them.
    """
    return {
        "User-Agent": format_user_agent(identity),
        **get_attribution_headers(target, identity),
    }


# ``withClientIdentity()`` wraps a ``Models`` instance and is ported together with
# ``ai/model/models.py``, which does not exist yet. It only reassigns ``identity`` in
# every option object, so nothing else in this module depends on it.


def _platform() -> str:
    return sys.platform


def _machine() -> str:
    return platform.machine() or "unknown"
