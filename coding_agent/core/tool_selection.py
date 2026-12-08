"""工具选择的解析：默认工具、加号与减号。"""

import fnmatch

BUILTIN_DEFAULT_TOOLS = ["read", "bash", "edit", "write"]


def resolve_tool_selection(
    entries: list[str] | None, base: list[str] | None = None
) -> list[str]:
    """把 ``defaultTools`` 或 ``--tools`` 条目解析成工具名列表。

    纯名称替换选择；只有 ``+name`` 与 ``-name`` 时在基础选择上增减。同时出现
    纯名称与增减指令视为非法。名称可以含 ``*``，实际展开在会话注册工具后进行。
    """
    inherited = list(base if base is not None else BUILTIN_DEFAULT_TOOLS)
    if not entries:
        return inherited
    directives = [entry for entry in entries if entry.startswith(("+", "-"))]
    plain = [entry for entry in entries if not entry.startswith(("+", "-"))]
    if plain and directives:
        raise ValueError("Tool names cannot be mixed with +name or -name entries")
    if plain:
        return plain

    result = inherited
    for entry in directives:
        name = entry[1:]
        if not name:
            continue
        if entry[0] == "+":
            if name not in result:
                result.append(name)
        else:
            result = [item for item in result if item != name]
    return result


def tool_name_matches(name: str, patterns: list[str] | set[str] | None) -> bool:
    """工具名是否匹配任一精确名或 ``*`` 模式。"""
    if not patterns:
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)
