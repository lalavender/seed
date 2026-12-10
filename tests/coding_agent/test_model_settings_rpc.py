"""桌面端模型目录、自定义模型与连接测试的 RPC 行为。"""

import asyncio
import json
import stat
from pathlib import Path

import pytest

from agent.harness.session import SessionManager
from ai.providers.faux import faux_assistant_message, faux_provider
from coding_agent.core.agent_session import AgentSession
from coding_agent.core.custom_models import (
    CustomModelsError,
    delete_custom_provider,
    save_custom_model,
)
from coding_agent.core.model_access import ModelRegistry
from coding_agent.core.resources import DefaultResourceLoader
from coding_agent.core.session import AuthStorage, create_agent_session
from coding_agent.core.settings import SettingsManager
from coding_agent.modes.rpc.desktop_rpc import (
    model_catalog_data,
    model_catalog_update_data,
)
from coding_agent.modes.rpc.desktop_rpc import test_model_data as probe_model_data

OPENAI_COMPLETIONS = "openai-completions"


def _write_config(path: Path, config: dict) -> None:
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")


def _registry(tmp_path: Path, config: dict | None = None):
    auth = AuthStorage.in_memory()
    auth.set("openai", {"type": "api_key", "key": "openai-test-key"})
    path = tmp_path / "models.json"
    if config is not None:
        _write_config(path, config)
    return ModelRegistry(auth, str(path)), path


def _custom_config() -> dict:
    return {
        "providers": {
            "my-provider": {
                "name": "My Provider",
                "baseUrl": "https://example.com/v1",
                "api": OPENAI_COMPLETIONS,
                "apiKey": "super-secret-key",
                "headers": {"X-Secret": "header-secret"},
                "compat": {"supportsDeveloperRole": True},
                "models": [
                    {
                        "id": "my-model",
                        "name": "My Model",
                        "contextWindow": 128000,
                        "maxTokens": 8192,
                        "reasoning": False,
                    }
                ],
            }
        }
    }


def test_catalog_lists_builtin_and_custom_without_secrets(tmp_path: Path) -> None:
    registry, _ = _registry(tmp_path, _custom_config())

    data = model_catalog_data(registry)

    assert "error" not in data
    built_in = [model for model in data["models"] if model["builtIn"]]
    assert built_in
    custom_model = next(
        model
        for model in data["models"]
        if model["provider"] == "my-provider" and model["id"] == "my-model"
    )
    assert custom_model["builtIn"] is False
    assert custom_model["configured"] is True
    assert custom_model["providerName"] == "My Provider"
    assert custom_model["name"] == "My Model"
    assert custom_model["contextWindow"] == 128000
    assert custom_model["maxTokens"] == 8192

    provider = next(item for item in data["providers"] if item["id"] == "my-provider")
    assert provider["builtIn"] is False
    assert provider["configured"] is True
    assert provider["name"] == "My Provider"

    custom = data["custom"][0]
    assert custom == {
        "id": "my-provider",
        "name": "My Provider",
        "baseUrl": "https://example.com/v1",
        "api": OPENAI_COMPLETIONS,
        "builtIn": False,
        "hasApiKey": True,
        "models": [
            {
                "id": "my-model",
                "name": "My Model",
                "contextWindow": 128000,
                "maxTokens": 8192,
                "reasoning": False,
            }
        ],
    }

    providers = data["providers"]
    sort_keys = [
        (not item["configured"], item["name"].casefold(), item["id"])
        for item in providers
    ]
    assert sort_keys == sorted(sort_keys)

    update = model_catalog_update_data(registry)
    assert update == {"catalog": data}

    serialized = json.dumps(data)
    assert "super-secret-key" not in serialized
    assert "header-secret" not in serialized
    assert '"apiKey"' not in serialized
    assert '"headers"' not in serialized


def test_catalog_keeps_builtins_when_models_json_is_invalid(tmp_path: Path) -> None:
    registry, path = _registry(tmp_path)
    path.write_text("{ not json", encoding="utf-8")
    registry.refresh()

    data = model_catalog_data(registry)

    assert data["models"]
    assert all(model["builtIn"] for model in data["models"])
    assert data["custom"] == []
    assert "Failed to parse models.json" in data["error"]


def test_catalog_works_without_models_json(tmp_path: Path) -> None:
    registry, _ = _registry(tmp_path)

    data = model_catalog_data(registry)

    assert data["models"]
    assert data["custom"] == []
    assert "error" not in data


def test_save_upserts_models_and_preserves_secret_and_unknown_fields(
    tmp_path: Path,
) -> None:
    config = {
        "providers": {
            "my-provider": {
                "name": "Old Name",
                "baseUrl": "https://old.example/v1",
                "api": OPENAI_COMPLETIONS,
                "apiKey": "preserved-key",
                "headers": {"X-Key": "$MY_KEY"},
                "compat": {"supportsDeveloperRole": True},
                "modelOverrides": {"m1": {"name": "Override"}},
                "models": [
                    {
                        "id": "m1",
                        "name": "M1",
                        "contextWindow": 1000,
                        "maxTokens": 100,
                        "headers": {"X-Model": "model-header"},
                    },
                    {"id": "keep", "name": "Keep"},
                ],
            }
        },
        "defaultModel": "m1",
    }
    registry, path = _registry(tmp_path, config)

    save_custom_model(
        registry,
        {
            "id": "my-provider",
            "name": "My Provider",
            "baseUrl": "https://new.example/v1",
            "api": OPENAI_COMPLETIONS,
        },
        {
            "id": "m1",
            "name": "M1 updated",
            "contextWindow": 200000,
            "maxTokens": 16000,
            "reasoning": True,
        },
    )

    saved = json.loads(path.read_text(encoding="utf-8"))
    provider = saved["providers"]["my-provider"]
    assert saved["defaultModel"] == "m1"
    assert provider["apiKey"] == "preserved-key"
    assert provider["headers"] == {"X-Key": "$MY_KEY"}
    assert provider["compat"] == {"supportsDeveloperRole": True}
    assert provider["modelOverrides"] == {"m1": {"name": "Override"}}
    assert provider["name"] == "My Provider"
    assert provider["baseUrl"] == "https://new.example/v1"
    models = {item["id"]: item for item in provider["models"]}
    assert models["keep"]["name"] == "Keep"
    assert models["m1"]["name"] == "M1 updated"
    assert models["m1"]["contextWindow"] == 200000
    assert models["m1"]["maxTokens"] == 16000
    assert models["m1"]["reasoning"] is True
    assert models["m1"]["headers"] == {"X-Model": "model-header"}
    assert registry.find("my-provider", "m1")["contextWindow"] == 200000

    save_custom_model(
        registry,
        {
            "id": "my-provider",
            "baseUrl": "https://new.example/v1",
            "api": OPENAI_COMPLETIONS,
        },
        {"id": "m2", "contextWindow": "64000", "maxTokens": 4096},
    )

    saved = json.loads(path.read_text(encoding="utf-8"))
    provider = saved["providers"]["my-provider"]
    assert provider["apiKey"] == "preserved-key"
    assert provider["name"] == "My Provider"
    models = {item["id"]: item for item in provider["models"]}
    assert models["m2"]["name"] == "m2"
    assert models["m2"]["contextWindow"] == 64000
    assert models["m2"]["maxTokens"] == 4096
    assert registry.find("my-provider", "m2")["maxTokens"] == 4096
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    save_custom_model(
        registry,
        {
            "id": "my-provider",
            "baseUrl": "https://new.example/v1",
            "api": OPENAI_COMPLETIONS,
        },
        {"id": "m3", "contextWindow": 0, "maxTokens": 0},
    )
    saved = json.loads(path.read_text(encoding="utf-8"))
    models = {item["id"]: item for item in saved["providers"]["my-provider"]["models"]}
    assert "contextWindow" not in models["m3"]
    assert "maxTokens" not in models["m3"]
    assert registry.find("my-provider", "m3")["contextWindow"] == 128000


def test_invalid_save_leaves_models_json_unchanged(tmp_path: Path) -> None:
    registry, path = _registry(tmp_path, _custom_config())
    before = path.read_bytes()

    with pytest.raises(CustomModelsError, match="Unsupported API"):
        save_custom_model(
            registry,
            {
                "id": "my-provider",
                "baseUrl": "https://example.com/v1",
                "api": "not-a-real-api",
            },
            {"id": "m2"},
        )
    assert path.read_bytes() == before

    with pytest.raises(CustomModelsError, match="contextWindow"):
        save_custom_model(
            registry,
            {
                "id": "my-provider",
                "baseUrl": "https://example.com/v1",
                "api": OPENAI_COMPLETIONS,
            },
            {"id": "m2", "contextWindow": -1},
        )
    assert path.read_bytes() == before

    with pytest.raises(CustomModelsError, match="baseUrl"):
        save_custom_model(
            registry,
            {"id": "new-provider", "api": OPENAI_COMPLETIONS},
            {"id": "m2"},
        )
    assert path.read_bytes() == before


def test_delete_removes_only_the_requested_provider(tmp_path: Path) -> None:
    config = {
        "providers": {
            "first": {
                "name": "First",
                "baseUrl": "https://first.example/v1",
                "api": OPENAI_COMPLETIONS,
                "apiKey": "first-key",
                "models": [{"id": "first-model"}],
            },
            "second": {
                "name": "Second",
                "baseUrl": "https://second.example/v1",
                "api": OPENAI_COMPLETIONS,
                "models": [{"id": "second-model"}],
            },
        }
    }
    registry, path = _registry(tmp_path, config)

    delete_custom_provider(registry, "first")

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert set(saved["providers"]) == {"second"}
    assert registry.find("first", "first-model") is None
    assert registry.find("second", "second-model") is not None

    before = path.read_bytes()
    with pytest.raises(CustomModelsError, match="Provider not found"):
        delete_custom_provider(registry, "missing")
    assert path.read_bytes() == before


async def _faux_session(tmp_path: Path):
    handle = faux_provider()
    auth = AuthStorage.in_memory()
    registry = ModelRegistry.in_memory(auth)
    definition = handle.models[0]
    registry.register_provider(
        "faux",
        {
            "name": "Faux",
            "api": handle.api,
            "baseUrl": "http://faux.local",
            "apiKey": "test",
            "streamSimple": handle.provider.stream_simple,
            "models": [
                {
                    "id": definition["id"],
                    "name": definition["name"],
                    "api": handle.api,
                    "baseUrl": "http://faux.local",
                    "contextWindow": definition["contextWindow"],
                    "maxTokens": definition["maxTokens"],
                }
            ],
        },
    )
    model = registry.find("faux", definition["id"])
    assert model is not None

    settings = SettingsManager.in_memory()
    loader = DefaultResourceLoader(
        {
            "cwd": str(tmp_path),
            "agentDir": str(tmp_path / "agent"),
            "settingsManager": settings,
            "noExtensions": True,
            "noSkills": True,
            "noPromptTemplates": True,
            "noThemes": True,
            "noContextFiles": True,
        }
    )
    await loader.reload()
    result = await create_agent_session(
        {
            "cwd": str(tmp_path),
            "model": model,
            "modelRegistry": registry,
            "authStorage": auth,
            "settingsManager": settings,
            "resourceLoader": loader,
            "sessionManager": SessionManager.in_memory(),
            "tools": [],
        }
    )
    return result["session"], handle, model


def test_model_probe_returns_ok_without_mutating_transcript(tmp_path: Path) -> None:
    async def run() -> None:
        session: AgentSession
        session, handle, model = await _faux_session(tmp_path)
        captured: dict = {}

        def respond(context, options, _state, _model):
            captured["options"] = options
            captured["messages"] = context["messages"]
            return faux_assistant_message("pong")

        handle.set_responses([respond])
        before_messages = list(session.state.messages)
        before_branch = list(session.sessionManager.get_branch())

        try:
            data, message = await probe_model_data(session, "faux", model["id"])

            assert message is None
            assert data is not None
            assert data["ok"] is True
            assert data["message"] == "连接成功"
            assert data["text"] == "pong"
            assert isinstance(data["latencyMs"], int)
            assert handle.state.call_count == 1
            assert captured["options"]["maxTokens"] == 16
            assert captured["messages"][-1]["content"][0]["text"] == "ping"
            assert session.state.messages == before_messages
            assert session.sessionManager.get_branch() == before_branch
            assert session.isStreaming is False
        finally:
            session.dispose()

    asyncio.run(run())


def test_model_probe_reports_missing_unconfigured_and_model_errors(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        session: AgentSession
        session, handle, model = await _faux_session(tmp_path)

        try:
            missing, message = await probe_model_data(session, "faux", "missing")
            assert message is None
            assert missing is not None
            assert missing["ok"] is False
            assert "Model not found" in missing["error"]
            assert missing["latencyMs"] == 0

            invalid, invalid_message = await probe_model_data(session, "", "")
            assert invalid is None
            assert invalid_message

            unconfigured = {
                **model,
                "provider": "unconfigured",
                "id": "unconfigured-model",
                "name": "Unconfigured",
            }
            session.modelRegistry.models.append(unconfigured)
            unavailable, _ = await probe_model_data(
                session, "unconfigured", "unconfigured-model"
            )
            assert unavailable is not None
            assert unavailable["ok"] is False
            assert "No API key" in unavailable["error"]
            assert handle.state.call_count == 0

            handle.set_responses(
                [
                    faux_assistant_message(
                        "", {"stopReason": "error", "errorMessage": "boom"}
                    )
                ]
            )
            failed, _ = await probe_model_data(session, "faux", model["id"])
            assert failed is not None
            assert failed["ok"] is False
            assert failed["error"] == "boom"
            assert handle.state.call_count == 1
        finally:
            session.dispose()

    asyncio.run(run())
