"""TypeBox schema 辅助函数。"""

from collections.abc import Sequence
from typing import Any


def string_enum(
    values: Sequence[str], options: dict[str, Any] | None = None
) -> dict[str, Any]:
    """A string enum schema compatible with APIs that reject ``anyOf``/``const``."""
    schema: dict[str, Any] = {"type": "string", "enum": list(values)}
    options = options or {}
    if description_value := options.get("description"):
        schema["description"] = description_value
    if default_value := options.get("default"):
        schema["default"] = default_value
    return schema
