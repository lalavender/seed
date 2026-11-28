"""用于 skill 发现流程的 Gitignore 风格匹配器。

源模块依赖 ``ignore`` npm 包。本移植版本实现了 ``load_skills`` 所需的
gitignore 语义子集：注释、取反、锚定模式与 basename 模式、仅目录模式、
``*``、``**``、``?`` 以及字符类。
"""

import re


class IgnoreMatcher:
    """gitignore 风格的路径匹配器。"""

    def __init__(self) -> None:
        self._rules: list[tuple[re.Pattern[str], bool]] = []

    def add(self, patterns: list[str]) -> None:
        """加入一组 ignore 模式。"""
        for pattern in patterns:
            rule = _compile_pattern(pattern)
            if rule is not None:
                self._rules.append(rule)

    def ignores(self, path: str) -> bool:
        """判断路径是否被忽略。"""
        normalized = path.replace("\\", "/").lstrip("/")
        ignored = False
        for regex, negated in self._rules:
            if regex.match(normalized):
                ignored = not negated
        return ignored


def _compile_pattern(pattern: str) -> tuple[re.Pattern[str], bool] | None:
    trimmed = pattern.strip()
    if not trimmed:
        return None
    if trimmed.startswith("#") and not trimmed.startswith("\\#"):
        return None

    negated = False
    if trimmed.startswith("!"):
        negated = True
        trimmed = trimmed[1:]
    elif trimmed.startswith("\\!"):
        trimmed = trimmed[1:]

    dir_only = trimmed.endswith("/")
    if dir_only:
        trimmed = trimmed.rstrip("/")
    if not trimmed:
        return None

    anchored = trimmed.startswith("/") or "/" in trimmed
    trimmed = trimmed.lstrip("/")

    body = _glob_to_regex(trimmed)
    prefix = "^" if anchored else "^(?:.*/)?"
    # 匹配到目录的模式会忽略该目录下的全部内容。
    suffix = "(?:/.*)?$"
    return re.compile(prefix + body + suffix), negated


def _glob_to_regex(pattern: str) -> str:
    out: list[str] = []
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "*":
            if pattern[index : index + 2] == "**":
                if pattern[index : index + 3] == "**/":
                    out.append("(?:.*/)?")
                    index += 3
                    continue
                out.append(".*")
                index += 2
                continue
            out.append("[^/]*")
            index += 1
            continue
        if char == "?":
            out.append("[^/]")
            index += 1
            continue
        if char == "[":
            closing = pattern.find("]", index + 1)
            if closing != -1:
                out.append(pattern[index : closing + 1])
                index = closing + 1
                continue
            out.append(re.escape(char))
            index += 1
            continue
        out.append(re.escape(char))
        index += 1
    return "".join(out)
