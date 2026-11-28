"""Interfaces with optional members (``ApiKeyAuth``, ``OAuthAuth``) are dataclasses
whose callbacks are nullable, because Python protocols cannot express optional
members. Everything that is a plain data shape is a ``TypedDict``.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Literal, NotRequired, Required, TypedDict

from ..types import ProviderEnv, ProviderHeaders
from ..utils.abort_signal import AbortSignal


class ModelAuth(TypedDict, total=False):
    """Request auth for a single model request.

    A value that cannot be expressed as ``apiKey``, ``headers``, or ``baseUrl``
    is provider config, not auth.
    """

    apiKey: str
    headers: ProviderHeaders
    baseUrl: str


class ApiKeyCredential(TypedDict, total=False):
    """Stored api-key credential.

    ``env`` holds provider-scoped environment/config values such as Cloudflare
    account/gateway ids.
    """

    type: Required[Literal["api_key"]]
    key: str
    env: ProviderEnv


class OAuthCredentials(TypedDict):
    """OAuth token data. Extra provider-specific keys are allowed."""

    refresh: str
    access: str
    expires: float


class OAuthCredential(OAuthCredentials):
    """Stored canonical OAuth credential."""

    type: Literal["oauth"]


# One type-tagged credential per provider — the shape of today's auth.json.
type Credential = ApiKeyCredential | OAuthCredential


class CredentialInfo(TypedDict):
    """Non-secret credential metadata for account/status enumeration."""

    providerId: str
    type: Literal["api_key", "oauth"]


class AuthOperationOptions(TypedDict, total=False):
    """Optional cancellation for public auth and credential operations."""

    signal: AbortSignal


type CredentialModifier = Callable[[Credential | None], Awaitable[Credential | None]]


class CredentialStore:
    """App-owned credential storage, keyed by ``Provider.id``, one credential per provider.

    ``modify`` is the only write path, so every mutation is a serialized
    read-modify-write; ``Models.getAuth()`` runs OAuth refresh inside ``modify``
    so concurrent requests cannot double-refresh a rotated token. The app
    persists a credential after login via ``modify(provider.id, ...)``.
    Login/logout orchestration is app-owned.

    Error semantics: ``read`` resolves ``None`` for missing entries. Methods
    reject only on storage failure; ``Models`` wraps such rejections in
    ``ModelsError`` with code "auth".
    """

    async def read(
        self, provider_id: str, options: AuthOperationOptions | None = None
    ) -> Credential | None:
        raise NotImplementedError

    async def list(
        self, options: AuthOperationOptions | None = None
    ) -> Sequence[CredentialInfo]:
        """List stored credential metadata without resolving or exposing secrets."""
        raise NotImplementedError

    async def modify(
        self,
        provider_id: str,
        fn: CredentialModifier,
        options: AuthOperationOptions | None = None,
    ) -> Credential | None:
        """Serialized write — the only write path.

        ``fn`` sees the current credential; return the new credential, or None
        to leave the entry unchanged. Mutual exclusion is per provider id.
        """
        raise NotImplementedError

    async def delete(
        self, provider_id: str, options: AuthOperationOptions | None = None
    ) -> None:
        """Remove a credential (logout); serialized against ``modify``."""
        raise NotImplementedError


class AuthContext:
    """Environment access for auth resolution. Injectable for tests and browsers."""

    async def env(self, name: str) -> str | None:
        raise NotImplementedError

    async def file_exists(self, path: str) -> bool:
        """Whether a file exists; supports a leading ``~``. Always False in browsers."""
        raise NotImplementedError


class AuthResult(TypedDict, total=False):
    """Result of resolving auth for a model."""

    auth: Required[ModelAuth]
    # Provider-scoped environment/config values resolved from credentials and
    # ambient context.
    env: ProviderEnv
    # Human-readable label for status UI: "ANTHROPIC_API_KEY", "OAuth", ... .
    source: str


class AuthCheck(TypedDict, total=False):
    source: str
    type: Literal["api_key", "oauth"]


type AuthType = Literal["api_key", "oauth"]

type AuthPrompt = (
    AuthTextPrompt | AuthSecretPrompt | AuthSelectPrompt | AuthManualCodePrompt
)


class AuthPromptOption(TypedDict, total=False):
    id: Required[str]
    label: Required[str]
    description: str


class _AuthPromptBase(TypedDict, total=False):
    # Lets the flow cancel a pending prompt when an out-of-band event resolves
    # the step, e.g. a manual_code prompt raced against a callback server.
    signal: AbortSignal


class AuthTextPrompt(_AuthPromptBase):
    type: Literal["text"]
    message: str
    placeholder: NotRequired[str]


class AuthSecretPrompt(_AuthPromptBase):
    type: Literal["secret"]
    message: str
    placeholder: NotRequired[str]


class AuthSelectPrompt(_AuthPromptBase):
    type: Literal["select"]
    message: str
    options: list[AuthPromptOption]


class AuthManualCodePrompt(_AuthPromptBase):
    type: Literal["manual_code"]
    message: str
    placeholder: NotRequired[str]


class AuthInfoLink(TypedDict, total=False):
    url: str
    label: str


class AuthInfoEvent(TypedDict, total=False):
    type: Literal["info"]
    message: str
    links: list[AuthInfoLink]


class AuthUrlEvent(TypedDict, total=False):
    type: Literal["auth_url"]
    url: Required[str]
    instructions: str


class AuthDeviceCodeEvent(TypedDict):
    type: Literal["device_code"]
    userCode: str
    verificationUri: str
    # Offer best-effort browser opening on user confirmation. Defaults to true.
    openBrowserOnConfirm: NotRequired[bool]
    # Offer copying of userCode on user confirmation. Defaults to true.
    copyCodeOnConfirm: NotRequired[bool]
    intervalSeconds: NotRequired[float]
    expiresInSeconds: NotRequired[float]


class AuthProgressEvent(TypedDict, total=False):
    type: Literal["progress"]
    message: str


type AuthEvent = AuthInfoEvent | AuthUrlEvent | AuthDeviceCodeEvent | AuthProgressEvent


class AuthInteraction:
    """Login interaction callbacks serving both api-key and OAuth flows.

    ``prompt()`` returns the entered/selected string (``select`` returns the
    option id) and rejects on cancel/abort. ``signal`` aborts the whole login
    flow; per-prompt cancellation uses ``AuthPrompt["signal"]``.
    """

    signal: AbortSignal | None

    async def prompt(self, prompt: AuthPrompt) -> str:
        raise NotImplementedError

    def notify(self, event: AuthEvent) -> None:
        raise NotImplementedError


@dataclass
class ProviderAuthInteraction:
    """Normalized interaction passed to provider login implementations."""

    signal: AbortSignal
    prompt: Callable[[AuthPrompt], Awaitable[str]]
    notify: Callable[[AuthEvent], None]


class ApiKeyAuthInput(TypedDict, total=False):
    ctx: Required[AuthContext]
    credential: ApiKeyCredential
    signal: Required[AbortSignal]


class AuthCheckInput(TypedDict, total=False):
    ctx: Required[AuthContext]
    credential: ApiKeyCredential
    signal: Required[AbortSignal]


@dataclass
class ApiKeyAuth:
    """Api-key auth: stored key/provider env plus ambient sources (env vars, AWS profiles, ADC files).

    Ambient-only providers omit ``login``.
    """

    # Display name, e.g. "Anthropic API key".
    name: str

    # Resolve auth from the stored credential and/or ambient sources. None = not
    # configured. Resolution is provider-scoped; model-specific endpoint
    # preparation happens after auth has been resolved.
    resolve: Callable[[ApiKeyAuthInput], Awaitable[AuthResult | None]] | None = None

    # Interactive setup (prompt for key/provider env). None = ambient-only.
    login: Callable[[ProviderAuthInteraction], Awaitable[ApiKeyCredential]] | None = (
        None
    )

    # Optional side-effect-free availability check. Use this when ``resolve()``
    # may execute commands or perform other request-time work. None means Models
    # checks availability by resolving auth.
    check: Callable[[AuthCheckInput], Awaitable[AuthCheck | None]] | None = None


class LoginOptions(TypedDict, total=False):
    """App-supplied context for ``Models.login``."""

    # Returns the stable ID of this app installation, e.g. sent to OpenAI as its
    # agent host ID. Called only by login flows that need it.
    getDeviceId: Callable[[], str]
    # Name this app introduces itself with during login. Defaults to seed's name.
    agentName: str


@dataclass
class OAuthAuth:
    """OAuth auth.

    The ``refresh``/``toAuth`` split lets ``Models`` own the locked refresh
    pattern: ``refresh`` produces a credential, ``toAuth`` derives request auth
    from whatever credential ends up stored.
    """

    # Display name, e.g. "Anthropic (Claude Pro/Max)".
    name: str

    login: Callable[
        [ProviderAuthInteraction, LoginOptions | None], Awaitable[OAuthCredential]
    ]

    # Exchange the refresh token. Network call; raises on failure (invalid_grant
    # etc.). ``Models`` runs this under the store lock.
    refresh: Callable[[OAuthCredential, AbortSignal], Awaitable[OAuthCredential]]

    # Side-effect-free derivation of request auth from a valid credential.
    # Covers per-credential baseUrl (GitHub Copilot). Async so lazy wrappers can
    # load the implementation on first use.
    to_auth: Callable[[OAuthCredential], Awaitable[ModelAuth]]

    # Whether access through this auth method is backed by a provider subscription.
    is_subscription: bool | None = None
    # Selector label for the OAuth login option.
    login_label: str | None = None


@dataclass
class ProviderAuth:
    """Provider auth. At least one of ``apiKey``/``oauth`` must be present."""

    api_key: ApiKeyAuth | None = None
    oauth: OAuthAuth | None = None
