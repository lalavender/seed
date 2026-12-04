"""Checks for the ``llama-cpp-classify`` adapter."""

import asyncio
import math
from typing import Any

import httpx
import pytest

from ai.api.classifier import llama_cpp as llama

MODEL: Any = {
    "id": "local-model",
    "name": "Local",
    "api": "llama-cpp-classify",
    "provider": "llama-cpp",
    "baseUrl": "http://127.0.0.1:8080/v1",
    "input": ["text"],
    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
    "contextWindow": 32768,
    "type": "classifier",
}

CONTEXT: Any = {
    "state": {"mood": "content"},
    "questions": {
        "mood": {
            "type": "choice",
            "instructions": "Pick the mood.",
            "criteria": {"happy": "Happy", "sad": "Sad"},
        }
    },
}

TOKENS = {"\n": [10], "\nA": [10, 11], "\nB": [10, 12]}

LOGPROBS = [{"id": 11, "logprob": -0.1}, {"id": 12, "logprob": -2.0}]


def _handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    body = __import__("json").loads(request.content)
    if path.endswith("/tokenize"):
        content = body["content"]
        return httpx.Response(200, json={"tokens": TOKENS.get(content, [99])})
    if path.endswith("/apply-template"):
        return httpx.Response(200, json={"prompt": "rendered prompt"})
    if path.endswith("/completion"):
        return httpx.Response(
            200, json={"completion_probabilities": [{"top_logprobs": LOGPROBS}]}
        )
    return httpx.Response(404)


def _install_transport(monkeypatch: Any) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _handler(request)

    transport = httpx.MockTransport(recording)
    originalClient = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return originalClient(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    return requests


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def test_server_root_and_labels() -> None:
    assert llama.llama_server_root("http://x:8080/v1/") == "http://x:8080"
    assert llama.llama_server_root("http://x:8080") == "http://x:8080"

    assert llama.question_labels(
        {"type": "choice", "instructions": "q", "criteria": {"a": "A", "b": "B"}}
    ) == {"labels": ["A", "B"], "keys": ["a", "b"]}
    assert llama.question_labels(
        {"type": "score", "instructions": "q", "criteria": ["bad", "ok", "good"]}
    ) == {"labels": ["0", "1", "2"], "keys": ["0", "1", "2"]}
    assert llama.question_labels(
        {
            "type": "bool",
            "instructions": "q",
            "criteria": {"true": "yes", "false": "no"},
        }
    ) == {"labels": ["Yes", "No"], "keys": ["true", "false"]}
    with pytest.raises(RuntimeError, match="needs 2 to"):
        llama.question_labels(
            {"type": "choice", "instructions": "q", "criteria": {"a": "A"}}
        )


def test_softmax_and_answers() -> None:
    probabilities = llama.label_probabilities([math.log(0.75), math.log(0.25)], 1.0)
    assert probabilities == pytest.approx([0.75, 0.25])

    assert llama.peak_confidence([0.75, 0.25]) == pytest.approx(0.5)
    assert llama.peak_confidence([0.5, 0.5]) == pytest.approx(0.0)

    choice = llama.answer_from_probabilities(
        {"type": "choice", "instructions": "q", "criteria": {"a": "A", "b": "B"}},
        ["a", "b"],
        [0.9, 0.1],
    )
    assert choice == {
        "type": "choice",
        "choice": "a",
        "probabilities": {"a": 0.9, "b": 0.1},
        "confidence": pytest.approx(0.8),
    }

    score = llama.answer_from_probabilities(
        {"type": "score", "instructions": "q", "criteria": ["a", "b"]},
        ["0", "1"],
        [0.25, 0.75],
    )
    assert score["type"] == "score"
    assert score["score"] == pytest.approx(0.75)

    boolean = llama.answer_from_probabilities(
        {"type": "bool", "instructions": "q", "criteria": {"true": "y", "false": "n"}},
        ["true", "false"],
        [0.3, 0.7],
    )
    assert boolean == {"type": "bool", "probability": 0.3}


def test_render_question_repeats_state_and_labels() -> None:
    rendered = llama.render_question(CONTEXT, "mood")
    content = rendered["content"]
    # state, overview, state again, then this question with answer labels.
    assert content.startswith("State:\n")
    assert content.count("State:\n") == 2
    assert "Task: answer the following question" in content
    assert "- happy: Happy" in content
    assert "A. happy: Happy" in content
    assert content.rstrip().endswith("Answer with one letter.")
    assert rendered["labels"] == ["A", "B"]
    assert rendered["keys"] == ["happy", "sad"]

    with pytest.raises(RuntimeError, match="Unknown question"):
        llama.render_question(CONTEXT, "missing")


def test_classify_end_to_end(monkeypatch: Any) -> None:
    monkeypatch.setattr(llama, "_label_token_cache", {})
    requests = _install_transport(monkeypatch)
    result = _run(llama.classify(MODEL, CONTEXT, {"temperature": 1.0}))

    assert result["stopReason"] == "stop"
    answer = result["answers"]["mood"]
    assert answer["type"] == "choice"
    assert answer["choice"] == "happy"
    expected = llama.label_probabilities([-0.1, -2.0], 1.0)
    assert answer["probabilities"]["happy"] == pytest.approx(expected[0])
    assert answer["probabilities"]["sad"] == pytest.approx(expected[1])

    completion = next(
        request for request in requests if request.url.path.endswith("/completion")
    )
    body = __import__("json").loads(completion.content)
    assert body["model"] == "local-model"
    assert body["cache_prompt"] is True
    assert body["temperature"] == 0
    assert body["n_predict"] == 1

    template = next(
        request for request in requests if request.url.path.endswith("/apply-template")
    )
    templateBody = __import__("json").loads(template.content)
    assert templateBody["chat_template_kwargs"] == {"enable_thinking": False}
    assert templateBody["messages"][0]["role"] == "system"


def test_missing_label_reports_an_error(monkeypatch: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = __import__("json").loads(request.content)
        if request.url.path.endswith("/tokenize"):
            return httpx.Response(
                200, json={"tokens": TOKENS.get(body["content"], [99])}
            )
        if request.url.path.endswith("/apply-template"):
            return httpx.Response(200, json={"prompt": "p"})
        # Only one label ever appears in the ranked list.
        return httpx.Response(
            200,
            json={
                "completion_probabilities": [
                    {"top_logprobs": [{"id": 11, "logprob": -0.1}]}
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    originalClient = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return originalClient(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    monkeypatch.setattr(llama, "_label_token_cache", {})
    result = _run(llama.classify(MODEL, CONTEXT, {"maxRetries": 0}))

    assert result["stopReason"] == "error"
    assert result["errorMessage"].startswith("llama.cpp did not rank labels B")
    assert "within the top 32768 tokens" in result["errorMessage"]


def test_invalid_temperature_and_api(monkeypatch: Any) -> None:
    result = _run(llama.classify(MODEL, CONTEXT, {"temperature": 0}))
    assert result["stopReason"] == "error"
    assert "Temperature must be a positive number" in result["errorMessage"]

    other = _run(llama.classify({**MODEL, "api": "other"}, CONTEXT, {}))
    assert "Unsupported classifier API: other" in other["errorMessage"]
