"""模型解析：pattern、别名、scoped 列表与初始模型选择。

从 ``workspace.py`` 拆出。这里只做模型名字与目录的匹配，不碰 cwd、会话目录或
快捷键；那些仍在 ``workspace.py``。
"""

import fnmatch
import re
import sys
from collections.abc import Mapping
from typing import Any, Required, TypedDict, TypeGuard

from agent.types import ThinkingLevel
from ai.model.thinking import models_are_equal
from ai.providers.schema.model import MODEL_THINKING_LEVELS
from ai.types import ModelThinkingLevel

from ..app_config import DEFAULT_THINKING_LEVEL
from ..utils.text import chalk


def is_valid_thinking_level(level: str) -> TypeGuard[ModelThinkingLevel]:
    """判断 ``level`` 是否为受支持的 thinking level。"""
    return level in MODEL_THINKING_LEVELS


default_model_per_provider: dict[str, str] = {
    "amazon-bedrock": "us.anthropic.claude-opus-5-5",
    "ant-ling": "Ling-3.1-flash",
    "anthropic": "claude-opus-5-5",
    "openai": "gpt-6.2-sol",
    "azure": "gpt-6.2-sol",
    "openai-codex": "gpt-6.2-sol",
    "nvidia": "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "deepseek": "deepseek-v4-pro",
    "google": "gemini-4-argon",
    "google-vertex": "gemini-4-argon",
    "github-copilot": "gpt-6.1-sol",
    "openrouter": "moonshotai/kimi-k2.7-code",
    "radius": "balanced",
    "baseten": "zai-org/GLM-5.3",
    "meta": "muse-spark-1.3",
    "vercel-ai-gateway": "zai/glm-5.3",
    "xai": "grok-4.7",
    "groq": "openai/gpt-oss-120b",
    "cerebras": "gpt-oss-120b",
    "zai": "glm-5.3",
    "zai-coding-cn": "glm-5.3",
    "mistral": "mistral-medium-latest",
    "minimax": "MiniMax-M3",
    "minimax-cn": "MiniMax-M3",
    "moonshotai": "kimi-k2.7-code",
    "moonshotai-cn": "kimi-k2.7-code",
    "huggingface": "moonshotai/Kimi-K2.7-Code",
    "fireworks": "accounts/fireworks/models/kimi-k3",
    "together": "moonshotai/Kimi-K3",
    "opencode": "kimi-k3.1-pro",
    "opencode-go": "kimi-k3.1-pro",
    "kimi-coding": "kimi-for-coding",
    "cloudflare-workers-ai": "@cf/zai-org/glm-5.3",
    "cloudflare-ai-gateway": "workers-ai/@cf/zai-org/glm-5.3",
    "xiaomi": "mimo-v2.5-pro",
    "xiaomi-token-plan-cn": "mimo-v2.5-pro",
    "xiaomi-token-plan-ams": "mimo-v2.5-pro",
    "xiaomi-token-plan-sgp": "mimo-v2.5-pro",
}

Model = dict[str, Any]


class ScopedModel(TypedDict, total=False):
    model: Required[Model]
    thinkingLevel: ThinkingLevel | None


class ParsedModelResult(TypedDict, total=False):
    model: Model | None
    thinkingLevel: ThinkingLevel | None
    warning: str | None


class ResolveCliModelResult(TypedDict, total=False):
    model: Model | None
    thinkingLevel: ThinkingLevel | None
    warning: str | None
    error: str | None


class InitialModelResult(TypedDict, total=False):
    model: Model | None
    thinkingLevel: ThinkingLevel
    fallbackMessage: str | None


def _matches_ignore_case(text: str, pattern: str) -> bool:
    """忽略大小写的 glob 匹配，用于模型 pattern。

    与 ``core/package_sources._minimatch`` 无关，后者是完整的 npm glob 引擎。
    """
    return fnmatch.fnmatchcase(text.lower(), pattern.lower())


def is_alias(id: str) -> bool:
    """Whether a model id looks like an alias (no ``-YYYYMMDD`` date suffix)."""
    if id.endswith("-latest"):
        return True
    return re.search(r"-\d{8}$", id) is None


def find_exact_model_reference_match(
    model_reference: str, available_models: list[Model]
) -> Model | None:
    """Exact reference match: bare id or canonical ``provider/modelId``."""
    trimmed_reference = model_reference.strip()
    if not trimmed_reference:
        return None

    normalized_reference = trimmed_reference.lower()

    canonical_matches = [
        model
        for model in available_models
        if f"{model['provider']}/{model['id']}".lower() == normalized_reference
    ]
    if len(canonical_matches) == 1:
        return canonical_matches[0]
    if len(canonical_matches) > 1:
        return None

    slash_index = trimmed_reference.find("/")
    if slash_index != -1:
        provider = trimmed_reference[:slash_index].strip()
        model_id = trimmed_reference[slash_index + 1 :].strip()
        if provider and model_id:
            provider_matches = [
                model
                for model in available_models
                if model["provider"].lower() == provider.lower()
                and model["id"].lower() == model_id.lower()
            ]
            if len(provider_matches) == 1:
                return provider_matches[0]
            if len(provider_matches) > 1:
                return None

    id_matches = [
        model
        for model in available_models
        if model["id"].lower() == normalized_reference
    ]
    return id_matches[0] if len(id_matches) == 1 else None


def try_match_model(model_pattern: str, available_models: list[Model]) -> Model | None:
    """Try to match a pattern to a model from the available models list."""
    exact_match = find_exact_model_reference_match(model_pattern, available_models)
    if exact_match:
        return exact_match

    # No exact match - fall back to partial matching
    pattern = model_pattern.lower()
    matches = [
        model
        for model in available_models
        if pattern in model["id"].lower()
        or pattern in (model.get("name") or "").lower()
    ]

    if not matches:
        return None

    # Separate into aliases and dated versions
    aliases = [model for model in matches if is_alias(model["id"])]
    dated_versions = [model for model in matches if not is_alias(model["id"])]

    if aliases:
        # Prefer alias - if multiple aliases, pick the one that sorts highest
        aliases.sort(key=lambda model: model["id"].lower(), reverse=True)
        return aliases[0]

    # No alias found, pick latest dated version
    dated_versions.sort(key=lambda model: model["id"].lower(), reverse=True)
    return dated_versions[0]


def build_fallback_model(
    provider: str, model_id: str, available_models: list[Model]
) -> Model | None:
    provider_models = [
        model for model in available_models if model["provider"] == provider
    ]
    if not provider_models:
        return None

    default_id = default_model_per_provider.get(provider)
    if default_id:
        base_model = next(
            (model for model in provider_models if model["id"] == default_id),
            provider_models[0],
        )
    else:
        base_model = provider_models[0]

    return {**base_model, "id": model_id, "name": model_id}


def parse_model_pattern(
    pattern: str,
    available_models: list[Model],
    options: Mapping[str, Any] | None = None,
) -> ParsedModelResult:
    """Parse a pattern to extract model and thinking level.

    Handles models with colons in their IDs (e.g., OpenRouter's ``:exacto`` suffix).
    """
    # Try exact match first
    exact_match = try_match_model(pattern, available_models)
    if exact_match:
        return {"model": exact_match, "thinkingLevel": None, "warning": None}

    # No match - try splitting on last colon if present
    last_colon_index = pattern.rfind(":")
    if last_colon_index == -1:
        # No colons, pattern simply doesn't match any model
        return {"model": None, "thinkingLevel": None, "warning": None}

    prefix = pattern[:last_colon_index]
    suffix = pattern[last_colon_index + 1 :]

    if is_valid_thinking_level(suffix):
        # Valid thinking level - recurse on prefix and use this level
        result = parse_model_pattern(prefix, available_models, options)
        if result["model"]:
            # Only use this thinking level if no warning from inner recursion
            return {
                "model": result["model"],
                "thinkingLevel": None if result["warning"] else suffix,
                "warning": result["warning"],
            }
        return result

    # Invalid suffix
    allow_fallback = True
    if (
        options is not None
        and options.get("allowInvalidThinkingLevelFallback") is not None
    ):
        allow_fallback = bool(options["allowInvalidThinkingLevelFallback"])
    if not allow_fallback:
        # Strict mode (CLI --model parsing): treat it as part of the model id and fail.
        return {"model": None, "thinkingLevel": None, "warning": None}

    # Scope mode: recurse on prefix and warn
    result = parse_model_pattern(prefix, available_models, options)
    if result["model"]:
        return {
            "model": result["model"],
            "thinkingLevel": None,
            "warning": f'Invalid thinking level "{suffix}" in pattern "{pattern}". Using default instead.',
        }
    return result


async def resolve_model_scope(
    patterns: list[str], model_registry: Any
) -> list[ScopedModel]:
    """Resolve model patterns to actual Model objects with optional thinking levels."""
    available_models: list[Model] = await model_registry.get_available()
    scoped_models: list[ScopedModel] = []

    for pattern in patterns:
        # Check if pattern contains glob characters
        if "*" in pattern or "?" in pattern or "[" in pattern:
            # Extract optional thinking level suffix (e.g., "provider/*:high")
            colon_idx = pattern.rfind(":")
            glob_pattern = pattern
            thinking_level: ThinkingLevel | None = None

            if colon_idx != -1:
                suffix = pattern[colon_idx + 1 :]
                if is_valid_thinking_level(suffix):
                    thinking_level = suffix
                    glob_pattern = pattern[:colon_idx]

            # Match against "provider/modelId" format OR just model ID
            matching_models = [
                model
                for model in available_models
                if _matches_ignore_case(
                    f"{model['provider']}/{model['id']}", glob_pattern
                )
                or _matches_ignore_case(model["id"], glob_pattern)
            ]

            if not matching_models:
                print(
                    chalk.yellow(f'Warning: No models match pattern "{pattern}"'),
                    file=sys.stderr,
                )
                continue

            for model in matching_models:
                if not any(
                    models_are_equal(scoped["model"], model) for scoped in scoped_models
                ):
                    scoped_models.append(
                        {"model": model, "thinkingLevel": thinking_level}
                    )
            continue

        result = parse_model_pattern(pattern, available_models)

        if result["warning"]:
            print(chalk.yellow(f"Warning: {result['warning']}"), file=sys.stderr)

        if not result["model"]:
            print(
                chalk.yellow(f'Warning: No models match pattern "{pattern}"'),
                file=sys.stderr,
            )
            continue

        # Avoid duplicates
        if not any(
            models_are_equal(scoped["model"], result["model"])
            for scoped in scoped_models
        ):
            scoped_models.append(
                {"model": result["model"], "thinkingLevel": result["thinkingLevel"]}
            )

    return scoped_models


def resolve_cli_model(options: Mapping[str, Any]) -> ResolveCliModelResult:
    """Resolve a single model from CLI flags."""
    cli_provider = options.get("cliProvider")
    cli_model = options.get("cliModel")
    cli_thinking = options.get("cliThinking")
    model_registry = options["modelRegistry"]

    if not cli_model:
        return {"model": None, "warning": None, "error": None}

    # Important: use *all* models here, not just models with pre-configured auth.
    available_models: list[Model] = model_registry.get_all()
    if not available_models:
        return {
            "model": None,
            "warning": None,
            "error": "No models available. Check your installation or add models to models.json.",
        }

    # Build canonical provider lookup (case-insensitive)
    provider_map: dict[str, str] = {}
    for model in available_models:
        provider_map[model["provider"].lower()] = model["provider"]

    provider = provider_map.get(cli_provider.lower()) if cli_provider else None
    if cli_provider and not provider:
        return {
            "model": None,
            "warning": None,
            "error": f'Unknown provider "{cli_provider}". Use --list-models to see available providers/models.',
        }

    # If no explicit --provider, try "provider/model" format first.
    pattern = cli_model
    inferred_provider = False

    if not provider:
        slash_index = cli_model.find("/")
        if slash_index != -1:
            maybe_provider = cli_model[:slash_index]
            canonical = provider_map.get(maybe_provider.lower())
            if canonical:
                provider = canonical
                pattern = cli_model[slash_index + 1 :]
                inferred_provider = True

    # If no provider was inferred from the slash, try exact matches without inference.
    if not provider:
        lower = cli_model.lower()
        exact = next(
            (
                model
                for model in available_models
                if model["id"].lower() == lower
                or f"{model['provider']}/{model['id']}".lower() == lower
            ),
            None,
        )
        if exact:
            return {
                "model": exact,
                "warning": None,
                "thinkingLevel": None,
                "error": None,
            }

    if cli_provider and provider:
        # Tolerate --model <provider>/<pattern> by stripping the provider prefix
        prefix = f"{provider}/"
        if cli_model.lower().startswith(prefix.lower()):
            pattern = cli_model[len(prefix) :]

    candidates = (
        [model for model in available_models if model["provider"] == provider]
        if provider
        else available_models
    )
    result = parse_model_pattern(
        pattern, candidates, {"allowInvalidThinkingLevelFallback": False}
    )
    model = result["model"]
    warning = result["warning"]
    thinking_level = result["thinkingLevel"]

    if model:
        # Prefer an authenticated exact raw id match when the provider was inferred.
        if inferred_provider:
            raw_exact_matches = [
                candidate
                for candidate in available_models
                if candidate["id"].lower() == cli_model.lower()
                and not models_are_equal(candidate, model)
            ]
            if raw_exact_matches and not model_registry.has_configured_auth(model):
                authenticated_raw_matches = [
                    candidate
                    for candidate in raw_exact_matches
                    if model_registry.has_configured_auth(candidate)
                ]
                if len(authenticated_raw_matches) == 1:
                    return {
                        "model": authenticated_raw_matches[0],
                        "thinkingLevel": None,
                        "warning": None,
                        "error": None,
                    }
        return {
            "model": model,
            "thinkingLevel": thinking_level,
            "warning": warning,
            "error": None,
        }

    # Fallback: match the full input as a raw model id across all models.
    if inferred_provider:
        lower = cli_model.lower()
        exact = next(
            (
                candidate
                for candidate in available_models
                if candidate["id"].lower() == lower
                or f"{candidate['provider']}/{candidate['id']}".lower() == lower
            ),
            None,
        )
        if exact:
            return {
                "model": exact,
                "warning": None,
                "thinkingLevel": None,
                "error": None,
            }

        # Also try parseModelPattern on the full input against all models
        fallback = parse_model_pattern(
            cli_model, available_models, {"allowInvalidThinkingLevelFallback": False}
        )
        if fallback["model"]:
            return {
                "model": fallback["model"],
                "thinkingLevel": fallback["thinkingLevel"],
                "warning": fallback["warning"],
                "error": None,
            }

    if provider:
        # Parse thinking level suffix before building the fallback model, but only
        # when --thinking is not explicitly provided.
        fallback_pattern = pattern
        fallback_thinking: ThinkingLevel | None = None
        if not cli_thinking:
            last_colon = pattern.rfind(":")
            if last_colon != -1:
                suffix = pattern[last_colon + 1 :]
                if is_valid_thinking_level(suffix):
                    fallback_pattern = pattern[:last_colon]
                    fallback_thinking = suffix

        fallback_model = build_fallback_model(
            provider, fallback_pattern, available_models
        )
        if fallback_model:
            requested_thinking = cli_thinking or fallback_thinking
            final_model = (
                {**fallback_model, "reasoning": True}
                if requested_thinking and requested_thinking != "off"
                else fallback_model
            )
            if warning:
                fallback_warning = (
                    f'{warning} Model "{fallback_pattern}" not found for provider "{provider}". '
                    "Using custom model id."
                )
            else:
                fallback_warning = f'Model "{fallback_pattern}" not found for provider "{provider}". Using custom model id.'
            return {
                "model": final_model,
                "thinkingLevel": fallback_thinking,
                "warning": fallback_warning,
                "error": None,
            }

    display = f"{provider}/{pattern}" if provider else cli_model
    return {
        "model": None,
        "thinkingLevel": None,
        "warning": warning,
        "error": f'Model "{display}" not found. Use --list-models to see available models.',
    }


async def find_initial_model(options: Mapping[str, Any]) -> InitialModelResult:
    """Find the initial model: CLI args, scoped models, saved default, first available."""
    cli_provider = options.get("cliProvider")
    cli_model = options.get("cliModel")
    scoped_models: list[ScopedModel] = options.get("scopedModels") or []
    is_continuing = bool(options.get("isContinuing"))
    default_provider = options.get("defaultProvider")
    default_model_id = options.get("defaultModelId")
    default_thinking_level = options.get("defaultThinkingLevel")
    model_registry = options["modelRegistry"]

    thinking_level: ThinkingLevel = DEFAULT_THINKING_LEVEL

    # 1. CLI args take priority
    if cli_provider and cli_model:
        resolved = resolve_cli_model(
            {
                "cliProvider": cli_provider,
                "cliModel": cli_model,
                "modelRegistry": model_registry,
            }
        )
        if resolved.get("error"):
            print(chalk.red(resolved["error"]), file=sys.stderr)
            raise SystemExit(1)
        if resolved.get("model"):
            return {
                "model": resolved["model"],
                "thinkingLevel": DEFAULT_THINKING_LEVEL,
                "fallbackMessage": None,
            }

    # 2. Use first model from scoped models (skip if continuing/resuming)
    if scoped_models and not is_continuing:
        return {
            "model": scoped_models[0]["model"],
            "thinkingLevel": scoped_models[0].get("thinkingLevel")
            or default_thinking_level
            or DEFAULT_THINKING_LEVEL,
            "fallbackMessage": None,
        }

    # 3. Try saved default from settings
    if default_provider and default_model_id:
        found = model_registry.find(default_provider, default_model_id)
        if found:
            if default_thinking_level:
                thinking_level = default_thinking_level
            return {
                "model": found,
                "thinkingLevel": thinking_level,
                "fallbackMessage": None,
            }

    # 4. Try first available model with valid API key
    available_models: list[Model] = await model_registry.get_available()

    if available_models:
        # Try to find a default model from known providers
        for provider, default_id in default_model_per_provider.items():
            match = next(
                (
                    model
                    for model in available_models
                    if model["provider"] == provider and model["id"] == default_id
                ),
                None,
            )
            if match:
                return {
                    "model": match,
                    "thinkingLevel": DEFAULT_THINKING_LEVEL,
                    "fallbackMessage": None,
                }

        # If no default found, use first available
        return {
            "model": available_models[0],
            "thinkingLevel": DEFAULT_THINKING_LEVEL,
            "fallbackMessage": None,
        }

    # 5. No model found
    return {
        "model": None,
        "thinkingLevel": DEFAULT_THINKING_LEVEL,
        "fallbackMessage": None,
    }
