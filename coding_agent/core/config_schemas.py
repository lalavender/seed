"""配置文件的 JSON schema 骨架。

只覆盖高频字段；完整 schema 与发布路径还没接。
"""

from typing import Any

from jsonschema import Draft202012Validator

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


def validate_settings_schema(settings: dict[str, Any]) -> list[str]:
    """用内置 schema 校验设置对象，返回可读错误。"""
    validator = Draft202012Validator(settings_schema())
    errors: list[str] = []
    for error in validator.iter_errors(settings):
        path = "/".join(str(part) for part in error.path) or "<root>"
        errors.append(f"{path}: {error.message}")
    return errors
