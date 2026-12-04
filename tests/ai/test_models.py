"""Checks for the model registry."""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from ai.auth.types import ApiKeyAuth, ProviderAuth
from ai.model.registry import (
    CreateModelsOptions,
    CreateProviderOptions,
    Models,
    create_models,
    create_provider,
    has_api,
    merge_headers,
    models_are_equal,
)
from ai.model.store import InMemoryModelsStore
from ai.types import AssistantMessage
from ai.utils.streaming import AssistantMessageEventStream

CONTEXT: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}


def _chat_model(
    model_id: str = "test-model",
    api: str = "test-api",
    provider: str = "test-provider",
    **overrides: Any,
) -> Any:
    model: Any = {
        "id": model_id,
        "name": model_id,
        "api": api,
        "provider": provider,
        "baseUrl": "https://api.example.com",
        "reasoning": False,
        "input": ["text"],
        "cost": {"input": 1.0, "output": 2.0, "cacheRead": 0.0, "cacheWrite": 0.0},
        "contextWindow": 100000,
        "maxTokens": 4096,
        "type": "chat",
    }
    model.update(overrides)
    return model


def _done_message(model: Any, text: str = "ok") -> AssistantMessage:
    return {
        "role": "assistant",
        "content": [{"type": "text", "text": text}],
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "usage": {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0,
            "totalTokens": 0,
            "cost": {
                "input": 0,
                "output": 0,
                "cacheRead": 0,
                "cacheWrite": 0,
                "total": 0,
            },
        },
        "stopReason": "stop",
        "timestamp": 1,
    }


def _done_stream(model: Any) -> AssistantMessageEventStream:
    stream = AssistantMessageEventStream()
    message = _done_message(model)
    stream.push({"type": "done", "reason": "stop", "message": message})
    stream.end()
    return stream


@dataclass
class FakeStreams:
    """A ``ProviderStreams`` implementation that records its calls."""

    calls: list[tuple[str, Any, Any, Any]] = field(default_factory=list)

    def stream(self, model: Any, context: Any, options: Any = None) -> Any:
        self.calls.append(("stream", model, context, options))
        return _done_stream(model)

    def stream_simple(self, model: Any, context: Any, options: Any = None) -> Any:
        self.calls.append(("streamSimple", model, context, options))
        return _done_stream(model)


def _auth(
    api_key: str | None = "key-1",
    *,
    headers: dict[str, str] | None = None,
    base_url: str | None = None,
    env: dict[str, str] | None = None,
) -> ProviderAuth:
    async def resolve(_input: Any) -> Any:
        if api_key is None:
            return None
        auth: dict[str, Any] = {"apiKey": api_key}
        if headers is not None:
            auth["headers"] = headers
        if base_url is not None:
            auth["baseUrl"] = base_url
        result: dict[str, Any] = {"auth": auth, "source": "TEST_KEY"}
        if env is not None:
            result["env"] = env
        return result

    return ProviderAuth(api_key=ApiKeyAuth(name="API key", resolve=resolve))


async def _collect(stream: Any) -> list[dict[str, Any]]:
    return [event async for event in stream]


def _run(create: Any) -> Any:
    async def run() -> Any:
        return create()

    return asyncio.run(run())


def _run_stream(create: Any) -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        return await _collect(create())

    return asyncio.run(run())


def test_stream_applies_auth_and_dispatches() -> None:
    streams = FakeStreams()
    models = create_models()
    models.set_provider(
        create_provider(
            CreateProviderOptions(
                id="test-provider",
                auth=_auth(),
                models=[_chat_model()],
                api=streams,
            )
        )
    )

    events = _run_stream(lambda: models.stream(_chat_model(), CONTEXT))

    assert events[-1]["type"] == "done"
    assert streams.calls[0][0] == "stream"
    _kind, request_model, transcript, options = streams.calls[0]
    assert request_model["api"] == "test-api"
    assert options["apiKey"] == "key-1"
    assert transcript["messages"][0]["content"] == "hi"


def test_auth_base_url_overrides_model_and_env_merges() -> None:
    streams = FakeStreams()
    models = create_models()
    models.set_provider(
        create_provider(
            CreateProviderOptions(
                id="test-provider",
                auth=_auth(base_url="https://proxy.example.com", env={"A": "auth"}),
                models=[_chat_model()],
                api=streams,
            )
        )
    )

    _run_stream(
        lambda: models.stream(
            _chat_model(), CONTEXT, {"env": {"B": "request"}, "apiKey": "explicit"}
        )
    )

    _kind, request_model, _transcript, options = streams.calls[0]
    assert request_model["baseUrl"] == "https://proxy.example.com"
    assert options["apiKey"] == "explicit"
    assert options["env"] == {"A": "auth", "B": "request"}


def test_get_auth_merges_model_headers() -> None:
    models = create_models()
    models.set_provider(
        create_provider(
            CreateProviderOptions(
                id="test-provider",
                auth=_auth(headers={"x-auth": "a"}),
                models=[_chat_model()],
                api=FakeStreams(),
            )
        )
    )
    model = _chat_model(headers={"x-model": "m"})

    result = asyncio.run(models.get_auth(model))

    assert result["auth"]["apiKey"] == "key-1"
    assert result["auth"]["headers"] == {"x-auth": "a", "x-model": "m"}
    assert asyncio.run(models.get_auth("missing")) is None


def test_get_auth_merges_provider_headers() -> None:
    models = create_models()
    models.set_provider(
        create_provider(
            CreateProviderOptions(
                id="test-provider",
                auth=_auth(headers={"x-auth": "a"}),
                models=[_chat_model()],
                headers={"x-provider": "p"},
                api=FakeStreams(),
            )
        )
    )
    model = _chat_model(headers={"x-model": "m"})

    result = asyncio.run(models.get_auth(model))

    assert result["auth"]["headers"] == {
        "x-auth": "a",
        "x-provider": "p",
        "x-model": "m",
    }
    provider_result = asyncio.run(models.get_auth("test-provider"))
    assert provider_result["auth"]["headers"] == {
        "x-auth": "a",
        "x-provider": "p",
    }


def test_model_reads_and_unknown_provider() -> None:
    models = create_models()
    models.set_provider(
        create_provider(
            CreateProviderOptions(
                id="test-provider",
                auth=_auth(),
                models=[_chat_model(), _chat_model("second")],
                api=FakeStreams(),
            )
        )
    )

    assert [model["id"] for model in models.get_models()] == ["test-model", "second"]
    assert models.get_model("test-provider", "second")["id"] == "second"
    assert models.get_model("unknown", "second") is None
    assert models.get_models("unknown") == []

    events = _run_stream(
        lambda: models.stream(_chat_model(provider="unknown-provider"), CONTEXT)
    )
    assert events[-1]["type"] == "error"
    assert "Unknown provider" in events[-1]["error"]["errorMessage"]


def test_missing_api_implementation_streams_an_error() -> None:
    other = FakeStreams()
    models = create_models()
    models.set_provider(
        create_provider(
            CreateProviderOptions(
                id="test-provider",
                auth=_auth(),
                models=[_chat_model()],
                api={"other-api": other},
            )
        )
    )

    events = _run_stream(lambda: models.stream(_chat_model(), CONTEXT))

    assert events[-1]["type"] == "error"
    assert "no API implementation" in events[-1]["error"]["errorMessage"]


def test_get_available_requires_auth_and_applies_filter() -> None:
    models = create_models()
    models.set_provider(
        create_provider(
            CreateProviderOptions(
                id="configured",
                auth=_auth(),
                models=[
                    _chat_model(provider="configured"),
                    _chat_model("b", provider="configured"),
                ],
                api=FakeStreams(),
                filter_models=lambda listed, _credential: list(listed)[:1],
            )
        )
    )
    models.set_provider(
        create_provider(
            CreateProviderOptions(
                id="unconfigured",
                auth=_auth(api_key=None),
                models=[_chat_model(provider="unconfigured")],
                api=FakeStreams(),
            )
        )
    )

    available = asyncio.run(models.get_available())

    assert [model["provider"] for model in available] == ["configured"]
    assert [model["id"] for model in available] == ["test-model"]
    assert asyncio.run(models.get_all_available()) == available


def test_refresh_restores_store_then_fetches() -> None:
    store = InMemoryModelsStore()
    stored = _chat_model("stored-model", provider="dynamic")
    unknown_type = {"id": "hologram", "type": "hologram", "provider": "dynamic"}
    asyncio.run(store.write("dynamic", {"models": [stored, unknown_type]}))
    fetch_calls: list[dict[str, Any]] = []

    async def fetch_models(context: Any) -> Any:
        fetch_calls.append(context)
        return [_chat_model("fetched-model", provider="dynamic")]

    models = create_models(CreateModelsOptions(models_store=store))
    models.set_provider(
        create_provider(
            CreateProviderOptions(
                id="dynamic",
                auth=_auth(),
                models=[],
                api=FakeStreams(),
                fetch_models=fetch_models,
            )
        )
    )

    offline = asyncio.run(models.refresh({"allowNetwork": False}))
    assert offline == {"aborted": False, "errors": {}}
    # Stored models are restored; unknown model types are dropped.
    assert [model["id"] for model in models.get_models("dynamic")] == ["stored-model"]
    assert fetch_calls == []

    online = asyncio.run(models.refresh())
    assert online["errors"] == {}
    assert [model["id"] for model in models.get_models("dynamic")] == ["fetched-model"]
    entry = asyncio.run(store.read("dynamic"))
    assert [model["id"] for model in entry["models"]] == ["fetched-model"]
    assert entry["checkedAt"] > 0
    assert fetch_calls[0]["allowNetwork"] is True


def test_check_auth_reports_source_and_type() -> None:
    models = create_models()
    models.set_provider(
        create_provider(
            CreateProviderOptions(
                id="configured",
                auth=_auth(),
                models=[_chat_model()],
                api=FakeStreams(),
            )
        )
    )

    assert asyncio.run(models.check_auth("configured")) == {
        "source": "TEST_KEY",
        "type": "api_key",
    }
    assert asyncio.run(models.check_auth("missing")) is None


def test_generate_images_and_classify_report_missing_implementations() -> None:
    models = create_models()
    models.set_provider(
        create_provider(
            CreateProviderOptions(
                id="test-provider",
                auth=_auth(),
                models=[_chat_model()],
                api=FakeStreams(),
                images={"image-api": FakeImages()},
                classifiers={"classifier-api": FakeClassifiers()},
            )
        )
    )

    image: Any = {
        "id": "img",
        "name": "img",
        "api": "other-image-api",
        "provider": "test-provider",
        "baseUrl": "https://api.example.com",
        "input": ["text"],
        "output": ["image"],
        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
        "type": "image",
    }
    result = asyncio.run(models.generate_images(image, {"prompt": "x"}))
    assert result["stopReason"] == "error"
    assert "no image generation implementation" in result["errorMessage"]

    classifier: Any = {
        "id": "cls",
        "name": "cls",
        "api": "other-classifier-api",
        "provider": "test-provider",
        "baseUrl": "https://api.example.com",
        "input": ["text"],
        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
        "contextWindow": 1000,
        "type": "classifier",
    }
    classification = asyncio.run(models.classify(classifier, {"messages": []}))
    assert classification["stopReason"] == "error"
    assert "no classifier implementation" in classification["errorMessage"]


@dataclass
class FakeImages:
    def generate_images(self, model: Any, context: Any, options: Any = None) -> Any:
        return {
            "api": model["api"],
            "provider": model["provider"],
            "model": model["id"],
        }


@dataclass
class FakeClassifiers:
    def classify(self, model: Any, context: Any, options: Any = None) -> Any:
        return {
            "api": model["api"],
            "provider": model["provider"],
            "model": model["id"],
        }


def test_helpers() -> None:
    model = _chat_model()
    assert has_api(model, "test-api")
    assert not has_api({**model, "type": "image"}, "test-api")
    assert models_are_equal(model, _chat_model())
    assert not models_are_equal(model, _chat_model("other"))
    assert not models_are_equal(None, model)
    assert merge_headers({"X": "1", "y": "2"}, {"x": None, "z": "3"}) == {
        "y": "2",
        "x": None,
        "z": "3",
    }
    assert merge_headers(None, None) is None


def test_models_instance_is_mutable() -> None:
    models = Models()
    provider = create_provider(
        CreateProviderOptions(
            id="p",
            auth=_auth(),
            models=[_chat_model(provider="p")],
            api=FakeStreams(),
        )
    )
    models.set_provider(provider)
    assert [entry.id for entry in models.get_providers()] == ["p"]
    models.delete_provider("p")
    assert models.get_providers() == []
