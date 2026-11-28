"""AWS SigV4 签名。"""

import hashlib
import hmac
import re
from datetime import UTC, datetime
from typing import NotRequired, TypedDict
from urllib.parse import parse_qsl, quote, urlsplit

_ALGORITHM = "AWS4-HMAC-SHA256"
_UNRESERVED_EXTRA = "-_.~"
_SEQUENTIAL_WHITESPACE = re.compile(r"\s+")


class AwsSigningCredentials(TypedDict):
    """The credential fields SigV4 needs."""

    accessKeyId: str
    secretAccessKey: str
    sessionToken: NotRequired[str]


def _uri_encode(value: str, *, encode_slash: bool = True) -> str:
    safe = "" if encode_slash else "/"
    return quote(value, safe=_UNRESERVED_EXTRA + safe)


def _canonical_query_string(query: str) -> str:
    pairs = parse_qsl(query, keep_blank_values=True)
    encoded = sorted((_uri_encode(key), _uri_encode(value)) for key, value in pairs)
    return "&".join(f"{key}={value}" for key, value in encoded)


def _canonical_headers(headers: dict[str, str]) -> tuple[str, str]:
    normalized: dict[str, str] = {}
    for name, value in headers.items():
        lowered = name.lower()
        normalized[lowered] = _SEQUENTIAL_WHITESPACE.sub(" ", value.strip())
    names = sorted(normalized)
    canonical = "".join(f"{name}:{normalized[name]}\n" for name in names)
    return canonical, ";".join(names)


def _host_header(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port is not None and parts.port not in (80, 443):
        return f"{host}:{parts.port}"
    return host


def _signing_key(
    secret_access_key: str, date_stamp: str, region: str, service: str
) -> bytes:
    key = f"AWS4{secret_access_key}".encode()
    for part in (date_stamp, region, service, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return key


def sign_aws_request(
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    payload: bytes,
    region: str,
    service: str,
    credentials: AwsSigningCredentials,
    now: datetime | None = None,
) -> dict[str, str]:
    """Return ``headers`` plus ``x-amz-date``, session token, and ``authorization``.

    ``headers`` must be the headers that will actually be sent: every entry
    except ``user-agent``-style client headers is signed.
    """
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    amz_date = moment.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = moment.strftime("%Y%m%d")

    signed: dict[str, str] = {"host": _host_header(url), **headers}
    signed["x-amz-date"] = amz_date
    if session_token_value := credentials.get("sessionToken"):
        signed["x-amz-security-token"] = session_token_value

    parts = urlsplit(url)
    canonical_request = "\n".join(
        [
            method.upper(),
            parts.path or "/",
            _canonical_query_string(parts.query),
            *(_canonical_headers(signed)),
            hashlib.sha256(payload).hexdigest(),
        ]
    )

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            _ALGORITHM,
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode()).hexdigest(),
        ]
    )
    signature = hmac.new(
        _signing_key(credentials["secretAccessKey"], date_stamp, region, service),
        string_to_sign.encode(),
        hashlib.sha256,
    ).hexdigest()

    _canonical, signed_headers = _canonical_headers(signed)
    signed["authorization"] = (
        f"{_ALGORITHM} Credential={credentials['accessKeyId']}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return signed
