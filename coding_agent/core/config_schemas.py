"""配置文件的 JSON schema 骨架。

只覆盖高频字段；完整 schema 与发布路径还没接。
"""

from typing import Any

SCHEMA_BASE = "https://seed.dev/schemas"


def settings_schema() -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"{SCHEMA_BASE}/settings.schema.json",
        "type": "object",
        "properties": {
            "theme": {"type": "string"},
            "defaultProvider": {"type": "string"},
            "defaultModel": {"type": "string"},
            "quietStartup": {"oneOf": [{"type": "boolean"}, {"const": "header"}]},
            "defaultTools": {
                "type": "array",
                "items": {"type": "string"},
            },
            "notices": {
                "type": "object",
                "properties": {
                    key: {"type": "boolean"}
                    for key in (
                        "cacheMisses",
                        "cacheWarming",
                        "compactionCosts",
                        "reasoningDrops",
                    )
                },
            },
            "sessionShareDestination": {"enum": ["auto", "gist", "radius"]},
        },
        "additionalProperties": True,
    }


def keybindings_schema() -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"{SCHEMA_BASE}/keybindings.schema.json",
        "type": "object",
        "patternProperties": {
            r"^[a-z][a-z0-9.]*$": {
                "oneOf": [
                    {"type": "string"},
                    {"type": "array", "items": {"type": "string"}},
                ]
            }
        },
        "additionalProperties": False,
    }


def models_schema() -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"{SCHEMA_BASE}/models.schema.json",
        "type": "object",
        "properties": {
            "providers": {"type": "object"},
            "models": {"type": "object"},
        },
        "additionalProperties": True,
    }
