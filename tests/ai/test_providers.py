"""Checks for the built-in provider factories and their auth resolution."""

import asyncio
from typing import Any

from ai.auth.types import ApiKeyAuth, AuthContext
from ai.providers.all import get_builtin_provider
from ai.providers.amazon_bedrock import bedrock_auth
from ai.providers.anthropic import anthropic_api_key_auth
from ai.providers.github_copilot import filter_copilot_models
from ai.providers.google_vertex import VERTEX_ADC_PATH, vertex_auth
from ai.utils.abort import AbortController


class FakeAuthContext(AuthContext):
    def __init__(
        self, env: dict[str, str] | None = None, files: set[str] | None = None
    ) -> None:
        self._env = env or {}
        self._files = files or set()

    async def env(self, name: str) -> str | None:
        return self._env.get(name)

    async def file_exists(self, path: str) -> bool:
        return path in self._files


def _resolve(api_key: ApiKeyAuth, ctx: AuthContext, credential: Any = None) -> Any:
    signal = AbortController().signal

    async def run() -> Any:
        assert api_key.resolve is not None
        return await api_key.resolve(
            {
                "ctx": ctx,
                "signal": signal,
                **({"credential": credential} if credential else {}),
            }
        )

    return asyncio.run(run())


def test_env_api_key_auth_prefers_stored_then_env() -> None:
    provider = get_builtin_provider("openai")
    assert provider is not None
    auth = provider.auth.api_key
    assert auth is not None

    assert _resolve(auth, FakeAuthContext({"OPENAI_API_KEY": "sk-env"})) == {
        "auth": {"apiKey": "sk-env"},
        "source": "OPENAI_API_KEY",
    }
    assert _resolve(
        auth,
        FakeAuthContext({"OPENAI_API_KEY": "sk-env"}),
        {"type": "api_key", "key": "sk-stored"},
    ) == {"auth": {"apiKey": "sk-stored"}, "source": "stored credential"}
    assert _resolve(auth, FakeAuthContext()) is None


def test_provider_metadata() -> None:
    deepseek = get_builtin_provider("deepseek")
    assert deepseek is not None
    assert deepseek.id == "deepseek"
    assert deepseek.name == "DeepSeek"
    assert deepseek.base_url == "https://api.deepseek.com"
    assert len(deepseek.get_models()) > 0

    anthropic = get_builtin_provider("openai")
    assert anthropic is not None
    assert anthropic.auth.oauth is not None
    assert anthropic.auth.oauth.name == "OpenAI (ChatGPT subscription)"


def test_anthropic_auth_token_wins_and_federation_falls_back() -> None:
    auth = anthropic_api_key_auth()

    assert _resolve(
        auth,
        FakeAuthContext(
            {"ANTHROPIC_AUTH_TOKEN": "token", "ANTHROPIC_API_KEY": "sk-ant"}
        ),
    ) == {
        "auth": {"headers": {"Authorization": "Bearer token"}},
        "source": "ANTHROPIC_AUTH_TOKEN",
    }
    assert _resolve(auth, FakeAuthContext({"ANTHROPIC_API_KEY": "sk-ant"})) == {
        "auth": {"apiKey": "sk-ant"},
        "source": "ANTHROPIC_API_KEY",
    }

    federation = _resolve(
        auth,
        FakeAuthContext(
            {
                "ANTHROPIC_FEDERATION_RULE_ID": "rule",
                "ANTHROPIC_ORGANIZATION_ID": "org",
                "ANTHROPIC_IDENTITY_TOKEN_FILE": "/tmp/token",
                "ANTHROPIC_SERVICE_ACCOUNT_ID": "sa",
            }
        ),
    )
    assert federation["auth"] == {}
    assert federation["source"] == "workload identity federation"
    assert federation["env"] == {
        "ANTHROPIC_FEDERATION_RULE_ID": "rule",
        "ANTHROPIC_ORGANIZATION_ID": "org",
        "ANTHROPIC_IDENTITY_TOKEN_FILE": "/tmp/token",
        "ANTHROPIC_SERVICE_ACCOUNT_ID": "sa",
    }
    # A partial federation configuration resolves nothing.
    assert (
        _resolve(
            auth,
            FakeAuthContext({"ANTHROPIC_FEDERATION_RULE_ID": "rule"}),
        )
        is None
    )


def test_vertex_auth_key_adc_and_missing() -> None:
    auth = vertex_auth()

    assert _resolve(auth, FakeAuthContext({"GOOGLE_CLOUD_API_KEY": "key"})) == {
        "auth": {"apiKey": "key"},
        "source": "GOOGLE_CLOUD_API_KEY",
    }
    adc_env = {
        "GOOGLE_APPLICATION_CREDENTIALS": "/creds.json",
        "GOOGLE_CLOUD_PROJECT": "proj",
        "GOOGLE_CLOUD_LOCATION": "us-central1",
    }
    assert _resolve(auth, FakeAuthContext(adc_env, {"/creds.json"})) == {
        "auth": {},
        "source": "gcloud application default credentials",
    }
    assert _resolve(auth, FakeAuthContext(adc_env)) is None
    assert _resolve(
        auth,
        FakeAuthContext(
            {"GOOGLE_CLOUD_PROJECT": "proj", "GOOGLE_CLOUD_LOCATION": "us"},
            {VERTEX_ADC_PATH},
        ),
    ) == {"auth": {}, "source": "gcloud application default credentials"}


def test_bedrock_auth_sources() -> None:
    auth = bedrock_auth()

    assert _resolve(auth, FakeAuthContext({"AWS_BEARER_TOKEN_BEDROCK": "tok"})) == {
        "auth": {},
        "source": "AWS_BEARER_TOKEN_BEDROCK",
    }
    assert _resolve(auth, FakeAuthContext({"AWS_PROFILE": "work"})) == {
        "auth": {},
        "source": "AWS_PROFILE",
    }
    assert _resolve(
        auth,
        FakeAuthContext({"AWS_ACCESS_KEY_ID": "a", "AWS_SECRET_ACCESS_KEY": "b"}),
    ) == {"auth": {}, "source": "AWS access keys"}
    assert _resolve(auth, FakeAuthContext({})) is None


def test_github_copilot_filters_by_subscription_models() -> None:
    models: Any = [
        {"id": "gpt-4o", "provider": "github-copilot", "type": "chat", "api": "x"},
        {
            "id": "claude-sonnet",
            "provider": "github-copilot",
            "type": "chat",
            "api": "x",
        },
    ]
    credential: Any = {
        "type": "oauth",
        "refresh": "r",
        "access": "a",
        "expires": 0,
        "availableModelIds": ["gpt-4o"],
    }

    assert [model["id"] for model in filter_copilot_models(models, credential)] == [
        "gpt-4o"
    ]
    assert len(filter_copilot_models(models, None)) == 2
    assert (
        len(
            filter_copilot_models(
                models,
                {"type": "oauth", "refresh": "r", "access": "a", "expires": 0},
            )
        )
        == 2
    )


def test_builtin_providers_list_their_own_models() -> None:
    from ai.providers.all import builtin_providers

    providers = builtin_providers()
    assert len(providers) == 42
    ids = [provider.id for provider in providers]
    assert len(set(ids)) == len(ids)
    for provider in providers:
        models = list(provider.get_all_models()) if provider.get_all_models else []
        # Classifier-only providers (typesafe) list no chat models.
        assert models or provider.get_models(), provider.id
        for model in models:
            assert model["provider"] == provider.id, (
                provider.id,
                model["provider"],
                model["id"],
            )
