"""Checks for the package-level public API (``ai/__init__.py``)."""

import subprocess
import sys

import ai

# Internal helpers of their modules: they must not leak into the package surface.
INTERNAL_NAMES = {"merge_headers", "with_known_model_types", "has_known_model_type"}


def test_all_names_resolve_and_are_unique() -> None:
    assert ai.__all__
    assert len(ai.__all__) == len(set(ai.__all__))
    # ruff's RUF022 keeps __all__ in isort order (constants, classes, functions).
    missing = [name for name in ai.__all__ if not hasattr(ai, name)]
    assert missing == []


def test_exports_cover_the_index_surface() -> None:
    for name in (
        # models
        "create_models",
        "create_provider",
        "Models",
        "Provider",
        "ModelsError",
        "get_model_type",
        "is_model_type",
        # types + API options
        "AssistantMessage",
        "Model",
        "AnthropicOptions",
        "BedrockOptions",
        "GoogleOptions",
        "MistralOptions",
        "PiMessagesEvent",
        # auth + legacy oauth types
        "ProviderAuth",
        "env_api_key_auth",
        "OAuthPrompt",
        # utilities
        "lazy_stream",
        "create_assistant_message_event_stream",
        "faux_provider",
        "string_enum",
        "calculate_cost",
        "clamp_thinking_level",
    ):
        assert name in ai.__all__, name


def test_internal_helpers_are_not_exported() -> None:
    for name in INTERNAL_NAMES:
        assert name not in ai.__all__
        assert not hasattr(ai, name), name
    assert "stream" not in ai.__all__
    assert "complete" not in ai.__all__


def test_import_ai_has_no_side_effects() -> None:
    code = (
        "import ai, sys;"
        "assert 'ai.providers.all' not in sys.modules, 'providers loaded';"
        "assert 'ai.model.models_generated' not in sys.modules, 'catalog loaded';"
        "assert ai.__all__"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], check=False, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_star_import_matches_all() -> None:
    namespace: dict[str, object] = {}
    exec("from ai import *", namespace)  # noqa: S102 - verifying the star surface
    exported = {name for name in namespace if not name.startswith("__")}
    assert exported == set(ai.__all__)
