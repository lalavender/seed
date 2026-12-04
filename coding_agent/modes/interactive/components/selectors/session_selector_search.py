"""会话搜索文本与查询解析。"""

import re
from typing import Literal, TypedDict

from agent.harness.session import SessionInfo
from ui.tui import fuzzy_match

SortMode = Literal["threaded", "recent", "relevance"]

NameFilter = Literal["all", "named"]


class SearchToken(TypedDict):
    """一个模糊或短语搜索 token。"""

    kind: Literal["fuzzy", "phrase"]
    value: str


class ParsedSearchQuery(TypedDict, total=False):
    """解析后的搜索查询；``error`` 非空表示查询无效。"""

    mode: Literal["tokens", "regex"]
    tokens: list[SearchToken]
    regex: re.Pattern[str] | None
    # If set, parsing failed and we should treat query as non-matching.
    error: str


class MatchResult(TypedDict):
    """匹配结果与分数。"""

    matches: bool
    # Lower is better; only meaningful when matches is True.
    score: float


_WHITESPACE = re.compile(r"\s+")


def normalize_whitespace_lower(text: str) -> str:
    """折叠空白并转小写。"""
    return _WHITESPACE.sub(" ", text.lower()).strip()


def get_session_search_text(session: SessionInfo) -> str:
    """拼接会话的搜索文本。"""
    return f"{session['id']} {session.get('name') or ''} {session['allMessagesText']} {session['cwd']}"


def has_session_name(session: SessionInfo) -> bool:
    """判断会话是否设置了名称。"""
    return bool((session.get("name") or "").strip())


def matches_name_filter(session: SessionInfo, filter: NameFilter) -> bool:
    """按 ``all``/``named`` 过滤会话。"""
    if filter == "all":
        return True
    return has_session_name(session)


def parse_search_query(query: str) -> ParsedSearchQuery:
    """解析 ``re:`` 正则或带引号的 token 查询。"""
    trimmed = query.strip()
    if not trimmed:
        return {"mode": "tokens", "tokens": [], "regex": None}

    # Regex mode: re:<pattern>
    if trimmed.startswith("re:"):
        pattern = trimmed[3:].strip()
        if not pattern:
            return {
                "mode": "regex",
                "tokens": [],
                "regex": None,
                "error": "Empty regex",
            }
        try:
            return {
                "mode": "regex",
                "tokens": [],
                "regex": re.compile(pattern, re.IGNORECASE),
            }
        except re.error as err:
            return {"mode": "regex", "tokens": [], "regex": None, "error": str(err)}

    # Token mode with quote support.
    # Example: foo "node cve" bar
    tokens: list[SearchToken] = []
    buf = ""
    in_quote = False
    had_unclosed_quote = False

    def flush(kind: Literal["fuzzy", "phrase"]) -> None:
        nonlocal buf
        v = buf.strip()
        buf = ""
        if not v:
            return
        tokens.append({"kind": kind, "value": v})

    i = 0
    while i < len(trimmed):
        ch = trimmed[i]
        if ch == '"':
            if in_quote:
                flush("phrase")
                in_quote = False
            else:
                flush("fuzzy")
                in_quote = True
            i += 1
            continue

        if not in_quote and ch.isspace():
            flush("fuzzy")
            i += 1
            continue

        buf += ch
        i += 1

    if in_quote:
        had_unclosed_quote = True

    # If quotes were unbalanced, fall back to plain whitespace tokenization.
    if had_unclosed_quote:
        return {
            "mode": "tokens",
            "tokens": [
                {"kind": "fuzzy", "value": t.strip()}
                for t in _WHITESPACE.split(trimmed)
                if len(t.strip()) > 0
            ],
            "regex": None,
        }

    flush("phrase" if in_quote else "fuzzy")

    return {"mode": "tokens", "tokens": tokens, "regex": None}


def match_session(session: SessionInfo, parsed: ParsedSearchQuery) -> MatchResult:
    """判断会话是否匹配解析后的查询并计算分数。"""
    text = get_session_search_text(session)

    if parsed.get("mode") == "regex":
        regex = parsed.get("regex")
        if regex is None:
            return {"matches": False, "score": 0}
        match = regex.search(text)
        if match is None:
            return {"matches": False, "score": 0}
        return {"matches": True, "score": match.start() * 0.1}

    tokens = parsed.get("tokens") or []
    if len(tokens) == 0:
        return {"matches": True, "score": 0}

    total_score = 0.0
    normalized_text: str | None = None

    for token in tokens:
        if token["kind"] == "phrase":
            if normalized_text is None:
                normalized_text = normalize_whitespace_lower(text)
            phrase = normalize_whitespace_lower(token["value"])
            if not phrase:
                continue
            idx = normalized_text.find(phrase)
            if idx < 0:
                return {"matches": False, "score": 0}
            total_score += idx * 0.1
            continue

        m = fuzzy_match(token["value"], text)
        if not m.matches:
            return {"matches": False, "score": 0}
        total_score += m.score

    return {"matches": True, "score": total_score}


def filter_and_sort_sessions(
    sessions: list[SessionInfo],
    query: str,
    sort_mode: SortMode,
    name_filter: NameFilter = "all",
) -> list[SessionInfo]:
    """按名称、查询与排序模式过滤会话。"""
    name_filtered = (
        sessions
        if name_filter == "all"
        else [
            session for session in sessions if matches_name_filter(session, name_filter)
        ]
    )
    trimmed = query.strip()
    if not trimmed:
        return name_filtered

    parsed = parse_search_query(query)
    if parsed.get("error"):
        return []

    # Recent mode: filter only, keep incoming order.
    if sort_mode == "recent":
        filtered: list[SessionInfo] = []
        for s in name_filtered:
            res = match_session(s, parsed)
            if res["matches"]:
                filtered.append(s)
        return filtered

    # Relevance mode: sort by score, tie-break by modified desc.
    scored: list[tuple[SessionInfo, float]] = []
    for s in name_filtered:
        res = match_session(s, parsed)
        if not res["matches"]:
            continue
        scored.append((s, res["score"]))

    scored.sort(key=lambda pair: (pair[1], -pair[0]["modified"].timestamp()))

    return [pair[0] for pair in scored]
