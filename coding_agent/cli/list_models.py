"""列出可用模型，并支持模糊搜索。"""

import sys

from coding_agent.utils.ansi import chalk
from ui.tui import fuzzy_filter

from ..core.auth_guidance import format_no_models_available_message
from ..core.model_registry import ModelRegistry

_COLUMNS = ("provider", "model", "context", "maxOut", "thinking", "images")


def format_token_count(count: int) -> str:
    """把 token 数格式化为易读文本（如 ``200000`` → ``200K``）。"""
    if count >= 1_000_000:
        millions = count / 1_000_000
        return f"{int(millions)}M" if millions % 1 == 0 else f"{millions:.1f}M"
    if count >= 1_000:
        thousands = count / 1_000
        return f"{int(thousands)}K" if thousands % 1 == 0 else f"{thousands:.1f}K"
    return str(count)


async def list_models(
    model_registry: ModelRegistry, search_pattern: str | None = None
) -> None:
    """列出模型，可选地按 ``search_pattern`` 模糊过滤。"""
    load_error = model_registry.get_error()
    if load_error:
        print(
            chalk.yellow(f"Warning: errors loading models.json:\n{load_error}"),
            file=sys.stderr,
        )

    models = await model_registry.get_available()

    if not models:
        print(format_no_models_available_message())
        return

    filtered_models = models
    if search_pattern is not None:
        filtered_models = fuzzy_filter(
            models, search_pattern, lambda m: f"{m['provider']} {m['id']}"
        )

    if not filtered_models:
        print(f'No models matching "{search_pattern}"')
        return

    # 先按 provider 排序，再按模型 ID 排序。
    filtered_models = sorted(filtered_models, key=lambda m: (m["provider"], m["id"]))

    rows = [
        {
            "provider": model["provider"],
            "model": model["id"],
            "context": format_token_count(model["contextWindow"]),
            "maxOut": format_token_count(model["maxTokens"]),
            "thinking": "yes" if model["reasoning"] else "no",
            "images": "yes" if "image" in model["input"] else "no",
        }
        for model in filtered_models
    ]

    headers = {
        "provider": "provider",
        "model": "model",
        "context": "context",
        "maxOut": "max-out",
        "thinking": "thinking",
        "images": "images",
    }

    widths = {
        column: max(len(headers[column]), *(len(row[column]) for row in rows))
        for column in _COLUMNS
    }

    print("  ".join(headers[column].ljust(widths[column]) for column in _COLUMNS))

    for row in rows:
        print("  ".join(row[column].ljust(widths[column]) for column in _COLUMNS))
