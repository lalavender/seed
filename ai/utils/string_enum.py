"""按字符串枚举创建 schema 的辅助函数。"""

from collections.abc import Sequence
from typing import Any


def string_enum(
    values: Sequence[str], options: dict[str, Any] | None = None
) -> dict[str, Any]:
    """创建兼容 Google API 等不支持 ``anyOf``/``const`` 的字符串枚举 schema。

    示例::

        OperationSchema = string_enum(
            ["add", "subtract", "multiply", "divide"],
            {"description": "The operation to perform"},
        )
    """
    schema: dict[str, Any] = {"type": "string", "enum": list(values)}
    if options and options.get("description"):
        schema["description"] = options["description"]
    if options and options.get("default"):
        schema["default"] = options["default"]
    return schema
