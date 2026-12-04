"""Git 与 ignore 匹配辅助。"""

import re
from typing import Literal, NotRequired, Required, TypedDict
from urllib.parse import unquote, urlparse

_HOSTS: dict[str, str] = {
    "github.com": "github.com",
    "gitlab.com": "gitlab.com",
    "bitbucket.org": "bitbucket.org",
    "codeberg.org": "codeberg.org",
}


class GitSource(TypedDict):
    """解析后的 git URL 信息。"""

    type: Required[Literal["git"]]
    repo: str
    host: str
    path: str
    pinned: bool
    ref: NotRequired[str]


def _split_ref(url: str) -> tuple[str, str | None]:
    scp_like_match = re.match(r"^git@([^:]+):(.+)$", url)
    if scp_like_match:
        path_with_maybe_ref = scp_like_match.group(2)
        ref_separator = path_with_maybe_ref.find("@")
        if ref_separator < 0:
            return url, None
        repo_path = path_with_maybe_ref[:ref_separator]
        ref = path_with_maybe_ref[ref_separator + 1 :]
        if not repo_path or not ref:
            return url, None
        return f"git@{scp_like_match.group(1)}:{repo_path}", ref

    if "://" in url:
        try:
            parsed = urlparse(url)
        except ValueError:
            return url, None
        path_with_maybe_ref = parsed.path.lstrip("/")
        ref_separator = path_with_maybe_ref.find("@")
        if ref_separator < 0:
            return url, None
        repo_path = path_with_maybe_ref[:ref_separator]
        ref = path_with_maybe_ref[ref_separator + 1 :]
        if not repo_path or not ref:
            return url, None
        return parsed._replace(path=f"/{repo_path}").geturl().rstrip("/"), ref

    slash_index = url.find("/")
    if slash_index < 0:
        return url, None
    host = url[:slash_index]
    path_with_maybe_ref = url[slash_index + 1 :]
    ref_separator = path_with_maybe_ref.find("@")
    if ref_separator < 0:
        return url, None
    repo_path = path_with_maybe_ref[:ref_separator]
    ref = path_with_maybe_ref[ref_separator + 1 :]
    if not repo_path or not ref:
        return url, None
    return f"{host}/{repo_path}", ref


def _has_unsafe_git_install_part(value: str, allow_slash: bool) -> bool:
    decoded = _decode_for_validation(value)
    if decoded is None:
        return True
    for candidate in (value, decoded):
        if "\0" in candidate or "\\" in candidate or candidate.startswith("/"):
            return True
        if not allow_slash and "/" in candidate:
            return True
        if ".." in candidate.split("/"):
            return True
    return False


def _decode_for_validation(value: str) -> str | None:
    try:
        return unquote(value)
    except ValueError:
        return None


def _hosted_git_info(candidate: str) -> dict[str, str | None] | None:
    scp_like_match = re.match(r"^git@([^:]+):(.+)$", candidate)
    if scp_like_match:
        host = scp_like_match.group(1)
        path = scp_like_match.group(2)
        ref = None
    elif "://" in candidate:
        try:
            parsed = urlparse(candidate)
        except ValueError:
            return None
        host = parsed.hostname or ""
        path = parsed.path.lstrip("/")
        ref = parsed.fragment or None
    else:
        return None

    path = path.rstrip("/")
    path = path.removesuffix(".git")
    parts = path.split("/")
    if len(parts) < 2:
        return None
    user, project = parts[0], parts[1]
    return {"domain": host, "user": user, "project": project, "committish": ref}


def _build_git_source(
    repo: str, host: str, path: str, ref: str | None = None
) -> GitSource | None:
    if path.startswith("/"):
        return None
    normalized_path = re.sub(r"^/+", "", re.sub(r"\.git$", "", path))
    if not host or not normalized_path or len(normalized_path.split("/")) < 2:
        return None
    if _has_unsafe_git_install_part(host, False) or _has_unsafe_git_install_part(
        normalized_path, True
    ):
        return None
    source: GitSource = {
        "type": "git",
        "repo": repo,
        "host": host,
        "path": normalized_path,
        "pinned": bool(ref),
    }
    if ref:
        source["ref"] = ref
    return source


def _parse_generic_git_url(url: str) -> GitSource | None:
    repo_without_ref, ref = _split_ref(url)
    repo = repo_without_ref
    host = ""
    path = ""

    scp_like_match = re.match(r"^git@([^:]+):(.+)$", repo_without_ref)
    if scp_like_match:
        host = scp_like_match.group(1)
        path = scp_like_match.group(2)
    elif re.match(r"^(https?|ssh|git)://", repo_without_ref):
        try:
            parsed = urlparse(repo_without_ref)
        except ValueError:
            return None
        host = parsed.hostname or ""
        path = parsed.path.lstrip("/")
    else:
        slash_index = repo_without_ref.find("/")
        if slash_index < 0:
            return None
        host = repo_without_ref[:slash_index]
        path = repo_without_ref[slash_index + 1 :]
        if "." not in host and host != "localhost":
            return None
        repo = f"https://{repo_without_ref}"

    return _build_git_source(repo, host, path, ref)


def parse_git_url(source: str) -> GitSource | None:
    """把 git URL 或 ``git:`` 简写解析为 :class:`GitSource`。"""
    trimmed = source.strip()
    has_git_prefix = trimmed.startswith("git:")
    url = trimmed[4:].strip() if has_git_prefix else trimmed

    if not has_git_prefix and not re.match(r"^(https?|ssh|git)://", url, re.IGNORECASE):
        return None

    split_repo, split_ref = _split_ref(url)

    hosted_candidates = ([f"{split_repo}#{split_ref}"] if split_ref else []) + [url]
    for candidate in hosted_candidates:
        info = _hosted_git_info(candidate)
        if info:
            if split_ref and "@" in (info.get("project") or ""):
                continue
            use_https_prefix = not re.match(
                r"^(http://|https://|ssh://|git://|git@)", split_repo
            )
            return _build_git_source(
                f"https://{split_repo}" if use_https_prefix else split_repo,
                info.get("domain") or "",
                f"{info.get('user')}/{info.get('project')}",
                info.get("committish") or split_ref,
            )

    https_candidates = ([f"https://{split_repo}#{split_ref}"] if split_ref else []) + [
        f"https://{url}"
    ]
    for candidate in https_candidates:
        info = _hosted_git_info(candidate.replace("https://https://", "https://"))
        if info:
            if split_ref and "@" in (info.get("project") or ""):
                continue
            return _build_git_source(
                f"https://{split_repo}",
                info.get("domain") or "",
                f"{info.get('user')}/{info.get('project')}",
                info.get("committish") or split_ref,
            )

    return _parse_generic_git_url(url)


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
