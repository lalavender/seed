"""Checks for the Application Default Credentials token source.

The RSA key below is a throwaway key generated only for these tests.
"""

import asyncio
import base64
import hashlib
import json
from typing import Any

import httpx
import pytest

from ai.utils import google_auth

PRIVATE_KEY = """-----BEGIN PRIVATE KEY-----
MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQDvzgCHdNbtGBba
qBnPGGArFGXBxEwF2h0eBzejiUn0wuluhTqvZYdpre8JdequHH8aYd0zrOEliT63
UvA76RvoXrxu0fwmvxszUl1XyKtBnEKRwATnqMo7gGLAL7VdeLDllonHTUuXAQ7E
F1L//rMLIMX+OQ10czy1AkV6c/3I4KnxJgv+NzaZnCIN9RYOXZjc5Uhu4pXEU/6J
QNCvVgpKwnMZQxfuLdXUmItsk/Ie69himVrYidoaH4hi9I7mSFj1I0xu/x7FD60f
76Lvl+81XaXP51rCnsUSyNIpFBQlIa1JG5oeOb9+tMn5OU4cV8VODsfiVxEQiRkK
zGK+dV7pAgMBAAECggEADvX97HWGE7/S2cNux6IirvaCGiKCUNYBxsFkOxpo5ch2
Hc1+W/D+oeY7FyECnHqAFT7apstlpIqUwhd+a2nfjbZ38IYH1MlLwrV/fsKw8j/z
5Ges3YVgdShxyeZLgavOF8ujiAoOV6i2O9aAHUepYDlbEy8c4+za4AQdjCHJ22Z9
Vq4I+zoSy5NkGbqToB0+vpn0T8jA8x/fm6CJGSDxOUb/USv5NTV6ui/zikmmOyHL
tmskUIWm/xufgUh4LgPigLIlxdY0cxbgAHXhIWgZyp8Ary6dqFjphxhH1f6Hnyl9
3AqyM99huuqDBnPArdOrOopAgQ3pWldL2TElpSIJ7QKBgQD5tkyGbgk2M0akleO+
AIlVMY38rrUt/hInVE4+ClJm5k6yN7MYWrguiO0+Iq/R7Kpii574+uSKDYiEtJT3
QujINTk3jRVIK8j15b81q5Co6xIH6dRGC8BN+u9Btbqoyc3zjBPk4siY3EqwMEgo
Cx0pwavHZcQTAYulisFHXwtsowKBgQD119Z1BHRbgyZ9PzEumQpMP2r4YvjGWiEl
vmpNj4ANQ27lKITNjAvabNr77rwn+5XaLvTF3kYg+v47KSNUyuUZ11XFRw8cIfIK
o/J8LRkiG/wbqhnTflS+8+Mcw2pQDPdfVsKIrg5G0yokdTxNC/4V9VscL7cO0pVF
mjA6T+ETAwKBgH8Nexg26mbyZfId9ZdZ7IY1RXoYZkT1bcUnBvxYAh8q9UWGQ5CT
r/y1XIht26li0jp7sbIa7ac0RY7H1reMCqa7NdaG6RokdQZwE/65wUvA9xahqYjO
N9U1ZQC49zUkIK7XSdP+c3QbOcE1f7EoHnl9eeplZAMLmULsO3UV7dkjAoGBAJWv
QC1pc+tQNDwoIKrtlZ6NMnVf1Xb345zWjmUBDYeF2lx+yjVYotLwWnjwh/GUNk5t
Lq3XQz3LdMXSq2dyTgHo4ZlHRcTsSjH+VqMS1m21OlAhxq3GCpVla4/Uz8ND0c5j
xfhwedLXuZ4PH5MNzTvTcxD7YGsO/sItOlYW0sS/AoGAA7vU32jbq+LA7uhJB4uD
Ll2OBFA7oIj2QmNrXFLbOylxDEifYU1p1tueYP1watLEgWPn/E7l/J1BnZciUGLc
OXwtlvWR2aGgCDrpW4E8VeKxm5WwwYLBxv53xwvabyV696bKnA8L55BAt5M7KcvQ
0iY7dn0fB1SzUFTxl+g500s=
-----END PRIVATE KEY-----
"""


def _b64urlDecode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _verifiesRs256(pem: str, signing_input: bytes, signature: bytes) -> bool:
    """Verify an RSASSA-PKCS1-v1_5 SHA-256 signature with the key's public half."""
    modulus, publicExponent, _privateExponent = google_auth._read_rsa_private_key(pem)
    digest_info = (
        google_auth._SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(signing_input).digest()
    )
    key_length = (modulus.bit_length() + 7) // 8
    encoded = (
        b"\x00\x01"
        + b"\xff" * (key_length - len(digest_info) - 3)
        + b"\x00"
        + digest_info
    )
    return pow(
        int.from_bytes(signature, "big"), publicExponent, modulus
    ) == int.from_bytes(encoded, "big")


def _install_transport(
    monkeypatch: pytest.MonkeyPatch, handler: Any
) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    transport = httpx.MockTransport(recording)
    originalClient = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return originalClient(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    monkeypatch.setattr(google_auth, "_token_cache", {})
    return requests


def _writeCredentials(path: Any, credentials: dict[str, Any]) -> None:
    path.write_text(json.dumps(credentials), encoding="utf-8")


def test_authorized_user_token_is_refreshed_and_cached(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    credentials_path = tmp_path / "adc.json"
    _writeCredentials(
        credentials_path,
        {
            "type": "authorized_user",
            "client_id": "client",
            "client_secret": "secret",
            "refresh_token": "refresh",
            "token_uri": "https://oauth2.example.com/token",
        },
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})

    requests = _install_transport(monkeypatch, handler)
    env = {"GOOGLE_APPLICATION_CREDENTIALS": str(credentials_path)}

    async def run() -> tuple[str, str]:
        first = await google_auth.get_google_access_token(env)
        second = await google_auth.get_google_access_token(env)
        return first, second

    first, second = asyncio.run(run())

    assert first == second == "tok-1"
    assert len(requests) == 1
    assert requests[0].method == "POST"
    form = dict(httpx.QueryParams(requests[0].content.decode()))
    assert form == {
        "grant_type": "refresh_token",
        "client_id": "client",
        "client_secret": "secret",
        "refresh_token": "refresh",
    }


def test_service_account_jwt_is_signed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    credentials_path = tmp_path / "adc.json"
    _writeCredentials(
        credentials_path,
        {
            "type": "service_account",
            "client_email": "robot@example.iam.gserviceaccount.com",
            "private_key": PRIVATE_KEY,
            "token_uri": "https://oauth2.example.com/token",
        },
    )
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["form"] = dict(httpx.QueryParams(request.content.decode()))
        return httpx.Response(200, json={"access_token": "sa-tok", "expires_in": 3600})

    _install_transport(monkeypatch, handler)
    env = {"GOOGLE_APPLICATION_CREDENTIALS": str(credentials_path)}

    token = asyncio.run(google_auth.get_google_access_token(env))
    assert token == "sa-tok"

    form = captured["form"]
    assert form["grant_type"] == google_auth.JWT_BEARER_GRANT_TYPE
    header, claims, signature = form["assertion"].split(".")
    assert json.loads(_b64urlDecode(header)) == {"alg": "RS256", "typ": "JWT"}
    decodedClaims = json.loads(_b64urlDecode(claims))
    assert decodedClaims["iss"] == "robot@example.iam.gserviceaccount.com"
    assert decodedClaims["aud"] == "https://oauth2.example.com/token"
    assert decodedClaims["scope"] == google_auth.GOOGLE_CLOUD_PLATFORM_SCOPE
    assert (
        decodedClaims["exp"] - decodedClaims["iat"] == google_auth.JWT_LIFETIME_SECONDS
    )
    assert _verifiesRs256(
        PRIVATE_KEY, f"{header}.{claims}".encode(), _b64urlDecode(signature)
    )


def test_metadata_server_is_used_without_credentials_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(google_auth, "DEFAULT_ADC_PATH", tmp_path / "missing.json")
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"access_token": "meta-tok", "expires_in": 3600}
        )

    requests = _install_transport(monkeypatch, handler)

    assert asyncio.run(google_auth.get_google_access_token({})) == "meta-tok"
    assert requests[0].method == "GET"
    assert str(requests[0].url) == google_auth.METADATA_TOKEN_URL
    assert requests[0].headers["metadata-flavor"] == "Google"


def test_unsupported_credential_type_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    credentials_path = tmp_path / "adc.json"
    _writeCredentials(credentials_path, {"type": "external_account"})
    _install_transport(monkeypatch, lambda _request: httpx.Response(200))

    with pytest.raises(RuntimeError, match="Unsupported Google ADC credential type"):
        asyncio.run(
            google_auth.get_google_access_token(
                {"GOOGLE_APPLICATION_CREDENTIALS": str(credentials_path)}
            )
        )


def test_failed_token_response_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    credentials_path = tmp_path / "adc.json"
    _writeCredentials(
        credentials_path,
        {
            "type": "authorized_user",
            "client_id": "client",
            "client_secret": "secret",
            "refresh_token": "refresh",
            "token_uri": "https://oauth2.example.com/token",
        },
    )
    _install_transport(
        monkeypatch,
        lambda _request: httpx.Response(400, json={"error": "invalid_grant"}),
    )

    with pytest.raises(RuntimeError, match="HTTP 400"):
        asyncio.run(
            google_auth.get_google_access_token(
                {"GOOGLE_APPLICATION_CREDENTIALS": str(credentials_path)}
            )
        )
