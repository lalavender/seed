"""Shared ignore-rule loading for package and skill discovery."""

import os
import re

from coding_agent.utils.ignore import IgnoreMatcher
from coding_agent.utils.paths import to_posix_path

IGNORE_FILE_NAMES = [".gitignore", ".ignore", ".fdignore"]


def prefix_ignore_pattern(line: str, prefix: str) -> str | None:
    trimmed = line.strip()
    if not trimmed:
        return None
    if trimmed.startswith("#") and not trimmed.startswith("\\#"):
        return None

    pattern = line
    negated = False

    if pattern.startswith("!"):
        negated = True
        pattern = pattern[1:]
    elif pattern.startswith("\\!"):
        pattern = pattern[1:]

    pattern = pattern.removeprefix("/")

    prefixed = f"{prefix}{pattern}" if prefix else pattern
    return f"!{prefixed}" if negated else prefixed


def add_ignore_rules(ig: IgnoreMatcher, dir: str, root_dir: str) -> None:
    relative_dir = os.path.relpath(dir, root_dir)
    prefix = (
        f"{to_posix_path(relative_dir)}/"
        if relative_dir and relative_dir != os.curdir
        else ""
    )

    for filename in IGNORE_FILE_NAMES:
        ignore_path = os.path.join(dir, filename)
        if not os.path.exists(ignore_path):
            continue
        try:
            with open(ignore_path, encoding="utf-8") as handle:
                content = handle.read()
            patterns = [
                pattern
                for pattern in (
                    prefix_ignore_pattern(line, prefix)
                    for line in re.split(r"\r?\n", content)
                )
                if pattern
            ]
            if patterns:
                ig.add(patterns)
        except OSError:
            pass
