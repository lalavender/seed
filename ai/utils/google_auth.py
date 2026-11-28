"""Google 凭据处理。"""

import base64
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from ..types import ProviderEnv
from .abort_signal import AbortSignal
from .http import HttpResponse
from .http import request as http_request
from .provider_env import get_provider_env_value

GOOGLE_CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
DEFAULT_ADC_PATH = (
    Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
)
METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/"
    "service-accounts/default/token"
)
JWT_BEARER_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:jwt-bearer"

# Refresh this long before expiry, the way google-auth-library does.
EXPIRY_MARGIN_MS = 60_000
JWT_LIFETIME_SECONDS = 3600
DEFAULT_TOKEN_LIFETIME_SECONDS = 3600.0
TOKEN_REQUEST_TIMEOUT_MS = 30_000
METADATA_REQUEST_TIMEOUT_MS = 10_000

# PKCS#1 v1.5 DigestInfo prefix for SHA-256 (RFC 8017 section 9.2).
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

# key: credential file path, or the metadata URL when no file is configured.
_token_cache: dict[str, tuple[str, float]] = {}


async def get_google_access_token(
    env: ProviderEnv | None = None, signal: AbortSignal | None = None
) -> str:
    """An OAuth access token for the ``cloud-platform`` scope."""
    credentials_path = resolve_credentials_path(env)
    cache_key = (
        str(credentials_path) if credentials_path is not None else METADATA_TOKEN_URL
    )
    now_ms = time.time() * 1000
    cached = _token_cache.get(cache_key)
    if cached is not None and cached[1] - EXPIRY_MARGIN_MS > now_ms:
        return cached[0]

    if credentials_path is None:
        access_token, expires_in_seconds = await _fetch_metadata_token(signal)
    else:
        credentials = _read_credentials(credentials_path)
        access_token, expires_in_seconds = await _exchange_credentials(
            credentials, signal
        )
    _token_cache[cache_key] = (access_token, now_ms + expires_in_seconds * 1000)
    return access_token


def resolve_credentials_path(env: ProviderEnv | None = None) -> Path | None:
    """The configured ADC file, else the gcloud well-known path, else None."""
    explicit_path = get_provider_env_value("GOOGLE_APPLICATION_CREDENTIALS", env)
    if explicit_path:
        return Path(explicit_path).expanduser()
    return DEFAULT_ADC_PATH if DEFAULT_ADC_PATH.exists() else None


def _read_credentials(path: Path) -> dict[str, Any]:
    try:
        credentials = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise RuntimeError(
            f"Could not read Google ADC credentials at {path}: {error}"
        ) from error
    except ValueError as error:
        raise RuntimeError(
            f"Google ADC credentials at {path} are not valid JSON"
        ) from error
    if not isinstance(credentials, dict):
        raise TypeError(f"Google ADC credentials at {path} are not a JSON object")
    return credentials


async def _exchange_credentials(
    credentials: dict[str, Any], signal: AbortSignal | None
) -> tuple[str, float]:
    credential_type = credentials.get("type")
    if credential_type == "authorized_user":
        return await _refresh_authorized_user(credentials, signal)
    if credential_type == "service_account":
        return await _exchange_service_account(credentials, signal)
    raise RuntimeError(
        f"Unsupported Google ADC credential type: {credential_type!r}. "
        "Use authorized_user or service_account credentials."
    )


async def _refresh_authorized_user(
    credentials: dict[str, Any], signal: AbortSignal | None
) -> tuple[str, float]:
    response = await http_request(
        "POST",
        _token_uri(credentials),
        form={
            "grant_type": "refresh_token",
            "client_id": _credential_string(credentials, "client_id"),
            "client_secret": _credential_string(credentials, "client_secret"),
            "refresh_token": _credential_string(credentials, "refresh_token"),
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        signal=signal,
        timeout_ms=TOKEN_REQUEST_TIMEOUT_MS,
    )
    return _parse_token_response(response)


async def _exchange_service_account(
    credentials: dict[str, Any], signal: AbortSignal | None
) -> tuple[str, float]:
    token_uri = _token_uri(credentials)
    response = await http_request(
        "POST",
        token_uri,
        form={
            "grant_type": JWT_BEARER_GRANT_TYPE,
            "assertion": _create_jwt_assertion(credentials, token_uri),
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        signal=signal,
        timeout_ms=TOKEN_REQUEST_TIMEOUT_MS,
    )
    return _parse_token_response(response)


async def _fetch_metadata_token(
    signal: AbortSignal | None,
) -> tuple[str, float]:
    response = await http_request(
        "GET",
        METADATA_TOKEN_URL,
        headers={"Metadata-Flavor": "Google"},
        signal=signal,
        timeout_ms=METADATA_REQUEST_TIMEOUT_MS,
    )
    return _parse_token_response(response)


def _parse_token_response(response: HttpResponse) -> tuple[str, float]:
    if not response.ok:
        raise RuntimeError(
            f"Google ADC token request failed with HTTP {response.status}: "
            f"{response.text[:500]}"
        )
    body: dict[str, Any] = response.body if isinstance(response.body, dict) else {}
    access_token = body.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise RuntimeError("Google ADC token response did not include an access token")
    expires_in = body.get("expires_in")
    expires_in_seconds = (
        float(expires_in)
        if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool)
        else DEFAULT_TOKEN_LIFETIME_SECONDS
    )
    return access_token, expires_in_seconds


def _token_uri(credentials: dict[str, Any]) -> str:
    token_uri = credentials.get("token_uri")
    return token_uri if isinstance(token_uri, str) and token_uri else DEFAULT_TOKEN_URI


def _credential_string(credentials: dict[str, Any], name: str) -> str:
    value = credentials.get(name)
    if not isinstance(value, str) or not value:
        raise RuntimeError(f"Google ADC credentials are missing {name}")
    return value


def _create_jwt_assertion(credentials: dict[str, Any], audience: str) -> str:
    issued_at = int(time.time())
    claims = {
        "iss": _credential_string(credentials, "client_email"),
        "scope": GOOGLE_CLOUD_PLATFORM_SCOPE,
        "aud": audience,
        "iat": issued_at,
        "exp": issued_at + JWT_LIFETIME_SECONDS,
    }
    signing_input = (
        f"{_base64url_json({'alg': 'RS256', 'typ': 'JWT'})}.{_base64url_json(claims)}"
    ).encode()
    modulus, _public_exponent, private_exponent = _read_rsa_private_key(
        _credential_string(credentials, "private_key")
    )
    signature = _rsa_sha256_sign(modulus, private_exponent, signing_input)
    return f"{signing_input.decode()}.{_base64url(signature)}"


def _base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _base64url_json(value: Any) -> str:
    return _base64url(json.dumps(value, separators=(",", ":")).encode())


def _pem_to_der(pem: str) -> bytes:
    match = re.search(r"-----BEGIN [^-]+-----(.*?)-----END [^-]+-----", pem, re.DOTALL)
    if match is None:
        raise RuntimeError("Google service account private_key is not PEM encoded")
    return base64.b64decode("".join(match.group(1).split()))


def _read_der_elements(data: bytes) -> list[tuple[int, bytes]]:
    """Split one DER body into ``(tag, content)`` elements."""
    elements: list[tuple[int, bytes]] = []
    offset = 0
    while offset < len(data):
        if offset + 2 > len(data):
            raise RuntimeError("Malformed DER: truncated element header")
        tag = data[offset]
        length_byte = data[offset + 1]
        offset += 2
        if length_byte & 0x80:
            length_bytes = length_byte & 0x7F
            if not length_bytes or offset + length_bytes > len(data):
                raise RuntimeError("Malformed DER: bad length")
            length = int.from_bytes(data[offset : offset + length_bytes], "big")
            offset += length_bytes
        else:
            length = length_byte
        if offset + length > len(data):
            raise RuntimeError("Malformed DER: truncated element body")
        elements.append((tag, data[offset : offset + length]))
        offset += length
    return elements


def _read_rsa_private_key(pem: str) -> tuple[int, int, int]:
    """``(modulus, publicExponent, privateExponent)`` from a PKCS#1 or PKCS#8 PEM."""
    tag, body = _read_der_elements(_pem_to_der(pem))[0]
    if tag != 0x30:
        raise RuntimeError("Google service account private_key is not an RSA key")
    elements = _read_der_elements(body)
    # PKCS#8 wraps the PKCS#1 key in an OCTET STRING; a PKCS#1 key starts with
    # the version INTEGER followed directly by the modulus INTEGER.
    if len(elements) > 2 and elements[1][0] == 0x30:
        if elements[2][0] != 0x04:
            raise RuntimeError("Google service account private_key is not an RSA key")
        # The OCTET STRING holds the DER-encoded PKCS#1 key.
        inner_tag, inner_body = _read_der_elements(elements[2][1])[0]
        if inner_tag != 0x30:
            raise RuntimeError("Google service account private_key is not an RSA key")
        return _read_rsa_private_key_elements(_read_der_elements(inner_body))
    return _read_rsa_private_key_elements(elements)


def _read_rsa_private_key_elements(
    elements: list[tuple[int, bytes]],
) -> tuple[int, int, int]:
    if len(elements) < 4 or any(tag != 0x02 for tag, _content in elements[:4]):
        raise RuntimeError("Google service account private_key is not an RSA key")
    values = [int.from_bytes(content, "big") for _tag, content in elements]
    return values[1], values[2], values[3]


def _rsa_sha256_sign(modulus: int, private_exponent: int, message: bytes) -> bytes:
    """RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017 section 8.2)."""
    digest_info = _SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(message).digest()
    key_length = (modulus.bit_length() + 7) // 8
    padding_length = key_length - len(digest_info) - 3
    if padding_length < 8:
        raise RuntimeError("Google service account RSA key is too small to sign")
    encoded = b"\x00\x01" + b"\xff" * padding_length + b"\x00" + digest_info
    signature = pow(int.from_bytes(encoded, "big"), private_exponent, modulus)
    return signature.to_bytes(key_length, "big")
