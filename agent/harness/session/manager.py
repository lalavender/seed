"""会话 JSONL 存储、分支、查找与上下文构建。"""

import asyncio
import contextlib
import json
import math
import os
import re
import uuid
from collections.abc import Callable, Container, Mapping
from datetime import UTC, datetime
from typing import (
    Any,
    Literal,
    Protocol,
    Required,
    TypedDict,
    TypeGuard,
    cast,
)

from ai.utils.async_utils import iso_now

from ..messages import (
    create_branch_summary_message,
    create_compaction_summary_message,
    create_custom_message,
)
from .uuid import uuidv7

CURRENT_SESSION_VERSION = 3


def _normalize_path(path: str) -> str:
    """展开 ``~``；会话路径只使用默认规范化行为。"""
    return os.path.expanduser(path)


def _resolve_path(path: str, base_dir: str | None = None) -> str:
    """把路径解析为相对于 ``base_dir``（默认 cwd）的绝对路径。"""
    return os.path.abspath(
        os.path.join(_normalize_path(base_dir or os.getcwd()), _normalize_path(path))
    )


def create_session_id() -> str:
    """生成新的会话 ID。"""
    return uuidv7()


class SessionHeader(TypedDict, total=False):
    type: Required[Literal["session"]]
    version: int
    id: Required[str]
    timestamp: str
    cwd: str
    parentSession: str
    # 父会话指针的语义：空或缺省表示用户可见分支（fork 等）；非空表示内部子会话。
    parentSessionKind: str


class NewSessionOptions(TypedDict, total=False):
    id: str
    parentSession: str
    parentSessionKind: str


class SessionEntryBase(TypedDict, total=False):
    type: Required[str]
    id: Required[str]
    parentId: str | None
    timestamp: Required[str]


class CompactionEntry(SessionEntryBase, total=False):
    summary: Required[str]
    firstKeptEntryId: Required[str]
    tokensBefore: Required[int]
    details: Any
    fromHook: bool


class BranchSummaryEntry(SessionEntryBase, total=False):
    fromId: str
    summary: str
    details: Any
    usage: Any
    fromHook: bool


class ToolsChangeEntry(SessionEntryBase, total=False):
    activeTools: Required[list[str]]


class UsageEntry(SessionEntryBase, total=False):
    """不进入模型上下文的用量记录（子代理、压缩、缓存保温等）。"""

    kind: Required[str]
    provider: Required[str]
    model: Required[str]
    usage: Required[Any]
    note: str


SessionEntry = dict[str, Any]
FileEntry = dict[str, Any]


class SessionTreeNode(TypedDict, total=False):
    entry: Required[SessionEntry]
    children: Required[list[SessionTreeNode]]
    label: str | None
    labelTimestamp: str | None


class SessionContext(TypedDict):
    messages: list[Any]
    thinkingLevel: str
    model: dict[str, str] | None


type SessionStatus = Literal["completed", "failed"]


class SessionModel(TypedDict):
    """会话最后一条 assistant 消息使用的模型标识。"""

    provider: str
    id: str


class SessionInfo(TypedDict, total=False):
    path: Required[str]
    id: Required[str]
    cwd: Required[str]
    name: str
    parentSessionPath: str
    parentSessionKind: str
    # 由最后一条 assistant 的 stopReason 推断；没有 assistant 时为 failed。
    status: SessionStatus
    model: SessionModel
    created: Required[datetime]
    modified: Required[datetime]
    messageCount: Required[int]
    firstMessage: str
    allMessagesText: str


SessionListProgress = Callable[[int, int], None]

# 区分 TS 的 ``undefined``（省略）与显式 ``null`` 叶子 ID。
UNDEFINED: Any = object()


def _parse_date(value: object) -> datetime:
    # 会话文件来自 JSON 线路数据，timestamp 可能是数字、null 或非法字符串。
    if not isinstance(value, str):
        return datetime.fromtimestamp(0, UTC)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError, OverflowError:
        return datetime.fromtimestamp(0, UTC)
    # 无时区的时间戳按 UTC 解释，避免与带时区的会话时间相互比较时崩溃。
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _json_entry(entry: Any) -> str:
    """等价于 ``JSON.stringify(entry)``：紧凑分隔符，不做 ASCII 转义。"""
    return json.dumps(entry, separators=(",", ":"), ensure_ascii=False)


def _is_session_header(entry: object) -> TypeGuard[SessionHeader]:
    """判断 JSON 解析结果是否为合法会话头；同时收窄类型。"""
    return (
        isinstance(entry, dict)
        and entry.get("type") == "session"
        and isinstance(entry.get("id"), str)
    )


def _is_session_entry(entry: object) -> TypeGuard[SessionEntry]:
    """判断 JSON 解析结果是否为可挂到树上的条目；同时收窄类型。"""
    return (
        isinstance(entry, dict)
        and isinstance(entry.get("id"), str)
        and bool(entry["id"])
        and isinstance(entry.get("type"), str)
    )


def _clean_session_name(name: object) -> str | None:
    """清洗会话名：换行替换为空格，去首尾空白；空值返回 ``None``。"""
    if not isinstance(name, str):
        return None
    cleaned = re.sub(r"[\r\n]+", " ", name).strip()
    return cleaned or None


def _is_assistant_message(entry: FileEntry) -> bool:
    message = entry.get("message")
    return (
        entry.get("type") == "message"
        and isinstance(message, dict)
        and message.get("role") == "assistant"
    )


def _new_session_id(options: NewSessionOptions | None) -> str:
    option_id = options.get("id") if options is not None else None
    if option_id is not None:
        assert_valid_session_id(option_id)
    return option_id or create_session_id()


def _new_session_header(
    session_id: str,
    timestamp: str,
    cwd: str,
    parent_session: str | None = None,
    parent_session_kind: str | None = None,
) -> FileEntry:
    header: FileEntry = {
        "type": "session",
        "version": CURRENT_SESSION_VERSION,
        "id": session_id,
        "timestamp": timestamp,
        "cwd": cwd,
    }
    if parent_session is not None:
        header["parentSession"] = parent_session
    if parent_session_kind is not None:
        header["parentSessionKind"] = parent_session_kind
    return header


def _session_file_path(session_dir: str, timestamp: str, session_id: str) -> str:
    return os.path.join(
        session_dir, f"{re.sub(r'[:.]', '-', timestamp)}_{session_id}.jsonl"
    )


def _assert_supported_version(header: SessionHeader, path: str) -> None:
    version = header.get("version")
    if version != CURRENT_SESSION_VERSION:
        raise RuntimeError(
            f"Unsupported session version {version!r} in {path}; "
            f"expected {CURRENT_SESSION_VERSION}"
        )


def assert_valid_session_id(id: str) -> None:
    if not re.match(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$", id):
        raise RuntimeError(
            "Session id must be non-empty, contain only alphanumeric characters, '-', '_', and '.', and start and end with an alphanumeric character"
        )


def generate_id(by_id: Container[str]) -> str:
    """生成唯一短 ID（8 位十六进制，冲突时重试）。"""
    for _ in range(100):
        candidate = uuid.uuid4().hex[:8]
        if candidate not in by_id:
            return candidate
    return str(uuid.uuid4())


def get_latest_compaction_entry(entries: list[SessionEntry]) -> CompactionEntry | None:
    for index in range(len(entries) - 1, -1, -1):
        if entries[index]["type"] == "compaction":
            return cast("CompactionEntry", entries[index])
    return None


# ── 上下文构建：leaf 路径 → 状态扫描 → 按压缩切割点拼消息 ──
def build_session_context(
    entries: list[SessionEntry],
    leaf_id: Any = UNDEFINED,
    by_id: Mapping[str, SessionEntry] | None = None,
    entries_are_path: bool = False,
) -> SessionContext:
    """从条目树构建会话上下文。

    ``leaf_id`` 默认使用 :data:`UNDEFINED`；显式传 ``None`` 表示 TS 语义的
    ``null`` 叶子（不返回任何消息）。调用方已知 ``entries`` 就是根→叶路径时
    传 ``entries_are_path=True``，可跳过建索引与父链回溯。
    """
    if entries_are_path:
        path = entries
    else:
        if by_id is None:
            by_id = {entry["id"]: entry for entry in entries}

        if leaf_id is None:
            # 显式为 null：不返回消息（已导航到首个条目前）。
            return {"messages": [], "thinkingLevel": "off", "model": None}

        leaf: SessionEntry | None = None
        if leaf_id is not UNDEFINED and leaf_id:
            leaf = by_id.get(leaf_id)
        if leaf is None:
            # 回退到最后一条（leaf_id 为 undefined 时）。
            leaf = entries[-1] if entries else None

        if leaf is None:
            return {"messages": [], "thinkingLevel": "off", "model": None}

        path = []
        current: SessionEntry | None = leaf
        visited: set[str] = set()
        while current is not None and current["id"] not in visited:
            visited.add(current["id"])
            path.append(current)
            parent_id = current.get("parentId")
            current = by_id.get(parent_id) if isinstance(parent_id, str) else None
        path.reverse()

    thinking_level = "off"
    model: dict[str, str] | None = None
    compaction: CompactionEntry | None = None
    compaction_index: int | None = None

    for index, entry in enumerate(path):
        entry_type = entry.get("type")
        if entry_type == "thinking_level_change":
            value = entry.get("thinkingLevel")
            if isinstance(value, str):
                thinking_level = value
        elif entry_type == "model_change":
            provider = entry.get("provider")
            model_id = entry.get("modelId")
            if isinstance(provider, str) and isinstance(model_id, str):
                model = {"provider": provider, "modelId": model_id}
        elif entry_type == "message":
            message = entry.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant":
                provider = message.get("provider")
                model_id = message.get("model")
                if isinstance(provider, str) and isinstance(model_id, str):
                    model = {"provider": provider, "modelId": model_id}
        elif entry_type == "compaction":
            summary = entry.get("summary")
            first_kept = entry.get("firstKeptEntryId")
            tokens_before = entry.get("tokensBefore")
            if (
                isinstance(summary, str)
                and isinstance(first_kept, str)
                and isinstance(tokens_before, int)
            ):
                compaction = cast("CompactionEntry", entry)
                compaction_index = index

    messages: list[Any] = []

    def append_message(entry: SessionEntry) -> None:
        entry_type = entry.get("type")
        if entry_type == "message":
            message = entry.get("message")
            if isinstance(message, dict):
                messages.append(message)
        elif entry_type == "custom_message":
            custom_type = entry.get("customType")
            content = entry.get("content")
            display = entry.get("display")
            if (
                isinstance(custom_type, str)
                and isinstance(content, (str, list))
                and isinstance(display, bool)
            ):
                messages.append(
                    create_custom_message(
                        custom_type,
                        content,
                        display,
                        entry.get("details"),
                        entry.get("timestamp") or "",
                    )
                )
        elif entry_type == "branch_summary":
            summary = entry.get("summary")
            from_id = entry.get("fromId")
            if isinstance(summary, str) and summary and isinstance(from_id, str):
                messages.append(
                    create_branch_summary_message(
                        summary, from_id, entry.get("timestamp") or ""
                    )
                )

    if compaction is not None:
        messages.append(
            create_compaction_summary_message(
                compaction["summary"],
                compaction["tokensBefore"],
                compaction["timestamp"],
            )
        )

        assert compaction_index is not None
        found_first_kept = False
        for index in range(compaction_index):
            entry = path[index]
            if entry["id"] == compaction["firstKeptEntryId"]:
                found_first_kept = True
            if found_first_kept:
                append_message(entry)

        for index in range(compaction_index + 1, len(path)):
            append_message(path[index])
    else:
        for entry in path:
            append_message(entry)

    return {"messages": messages, "thinkingLevel": thinking_level, "model": model}


def parse_session_entry_line(line: str) -> FileEntry | None:
    """解析一行 JSONL；空行、坏 JSON 和非对象值一律返回 ``None``。

    ``json.loads`` 接受 ``null``/``[1,2]``/``"x"``/``3`` 这类合法 JSON，但它们
    不是会话条目。不在这里挡掉，下游的 ``entry["type"]`` 会抛 ``TypeError``。
    """
    if not line.strip():
        return None
    try:
        entry = json.loads(line)
    except ValueError:
        # 跳过格式错误的行。
        return None
    return entry if isinstance(entry, dict) else None


def load_entries_from_file(file_path: str) -> list[FileEntry]:
    resolved_file_path = _normalize_path(file_path)
    if not os.path.exists(resolved_file_path):
        return []

    entries: list[FileEntry] = []
    # 源实现读取 1MB 缓冲并自行解码；``readline`` 提供同样的逐行语义，
    # 无需手动解码。
    with open(resolved_file_path, encoding="utf-8") as file:
        for line in file:
            entry = parse_session_entry_line(line)
            if entry is None:
                continue
            if not entries:
                # 首条必须是带 id 的会话头，否则这不是一个可打开的会话文件。
                if not _is_session_header(entry):
                    return []
                entries.append(cast("FileEntry", entry))
            elif _is_session_entry(entry):
                entries.append(entry)

    return entries


def read_session_header(file_path: str) -> SessionHeader | None:
    try:
        with open(file_path, encoding="utf-8") as file:
            first_line = file.readline().rstrip("\n")
        if not first_line:
            return None
        header = json.loads(first_line)
        if not _is_session_header(header):
            return None
        return header
    except OSError, ValueError:
        return None


def get_session_header_cwd(header: SessionHeader) -> str | None:
    cwd = header.get("cwd")
    return cwd if isinstance(cwd, str) else None


def session_cwd_matches(cwd: str | None, resolved_cwd: str) -> bool:
    return cwd is not None and cwd != "" and _resolve_path(cwd) == resolved_cwd


def find_most_recent_session(session_dir: str, cwd: str | None = None) -> str | None:
    resolved_session_dir = _normalize_path(session_dir)
    resolved_cwd = _resolve_path(cwd) if cwd else None
    try:
        names = os.listdir(resolved_session_dir)
    except OSError:
        return None

    files: list[tuple[str, float]] = []
    for name in names:
        if not name.endswith(".jsonl"):
            continue
        path = os.path.join(resolved_session_dir, name)
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            mtime = 0.0
        files.append((path, mtime))

    # 先按修改时间排序，再逐个校验 header；cwd 为空时遇到第一个合法文件即可返回。
    files.sort(key=lambda item: item[1], reverse=True)
    for path, _ in files:
        header = read_session_header(path)
        if header is None:
            continue
        if resolved_cwd and not session_cwd_matches(
            get_session_header_cwd(header), resolved_cwd
        ):
            continue
        return path
    return None


def is_message_with_content(message: Any) -> TypeGuard[dict[str, Any]]:
    """判断 ``message`` 是否为带 ``content`` 的消息对象；同时收窄类型。"""
    return (
        isinstance(message, dict)
        and isinstance(message.get("role"), str)
        and "content" in message
    )


def extract_text_content(message: dict[str, Any]) -> str:
    content = message["content"]
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return " ".join(
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    )


def get_message_activity_time(entry: FileEntry) -> float | None:
    """返回消息最后活动时间，单位 UTC 秒；无可用时间时返回 ``None``。

    ``message.timestamp`` 由 ``now_ms()`` 生成，是毫秒（对应 ``Date.now()``），
    而回退用的 entry 时间戳解析出来是秒，两者必须先统一单位再返回。
    """
    message = entry.get("message")
    if not is_message_with_content(message):
        return None
    if message["role"] != "user" and message["role"] != "assistant":
        return None

    msg_timestamp = message.get("timestamp")
    # JSON 允许 NaN/Infinity 字面量，但转 datetime 会抛错；视为无时间戳并回退。
    if isinstance(msg_timestamp, (int, float)) and math.isfinite(msg_timestamp):
        return msg_timestamp / 1000

    return _parse_date(entry.get("timestamp", "")).timestamp()


class SessionInfoFields(TypedDict):
    """会话文件单次扫描的原始结果，供 :func:`build_session_info` 组装元数据。"""

    header: SessionHeader
    message_count: int
    first_message: str
    all_messages: list[str]
    name: str | None
    last_activity_time: float | None
    status: SessionStatus
    model: SessionModel | None


def _read_session_info_fields(file_path: str) -> SessionInfoFields | None:
    """读取会话头、消息摘要、状态与模型。没有 assistant 的会话状态为 failed。"""
    header: SessionHeader | None = None
    message_count = 0
    first_message = ""
    all_messages: list[str] = []
    name: str | None = None
    last_activity_time: float | None = None
    status: SessionStatus = "failed"
    model: SessionModel | None = None

    with open(file_path, encoding="utf-8") as file:
        for line in file:
            entry = parse_session_entry_line(line)
            if entry is None:
                continue

            if header is None:
                # 首条必须是带 id 的 session 头，否则这不是一个可列出的会话文件。
                if not _is_session_header(entry):
                    return None
                header = entry
                continue

            if entry.get("type") == "session_info":
                name = _clean_session_name(entry.get("name"))

            if entry.get("type") != "message":
                continue
            message_count += 1

            activity_time = get_message_activity_time(entry)
            if activity_time is not None:
                last_activity_time = max(last_activity_time or 0, activity_time)

            message = entry.get("message")
            if not is_message_with_content(message):
                continue
            role = message["role"]
            if role == "assistant":
                stop_reason = message.get("stopReason")
                status = (
                    "failed" if stop_reason in ("error", "aborted") else "completed"
                )
                provider = message.get("provider")
                model_id = message.get("model")
                model = (
                    {"provider": provider, "id": model_id}
                    if isinstance(provider, str) and isinstance(model_id, str)
                    else None
                )
            elif role != "user":
                continue

            text_content = extract_text_content(message)
            if not text_content:
                continue

            all_messages.append(text_content)
            if not first_message and message["role"] == "user":
                first_message = text_content

    if header is None:
        return None
    return {
        "header": header,
        "message_count": message_count,
        "first_message": first_message,
        "all_messages": all_messages,
        "name": name,
        "last_activity_time": last_activity_time,
        "status": status,
        "model": model,
    }


def _stat_and_read_session_info_fields(
    file_path: str,
) -> tuple[os.stat_result, SessionInfoFields | None]:
    """一次线程调用完成 stat 与读取，避免两次调度和 stat 与读取之间的 TOCTOU。"""
    return os.stat(file_path), _read_session_info_fields(file_path)


def _session_info_from_fields(
    file_path: str, stats: os.stat_result, fields: SessionInfoFields
) -> SessionInfo:
    header = fields["header"]
    cwd_value = header.get("cwd")
    cwd = cwd_value if isinstance(cwd_value, str) else ""
    parent_session_path = header.get("parentSession")
    parent_session_kind = header.get("parentSessionKind")
    header_timestamp = header.get("timestamp")
    header_time = (
        _parse_date(header_timestamp) if isinstance(header_timestamp, str) else None
    )
    created = (
        header_time
        if header_time is not None
        else datetime.fromtimestamp(stats.st_mtime, UTC)
    )
    last_activity_time = fields["last_activity_time"]
    if last_activity_time is not None and last_activity_time > 0:
        modified = datetime.fromtimestamp(last_activity_time, UTC)
    elif header_time is not None:
        modified = header_time
    else:
        modified = datetime.fromtimestamp(stats.st_mtime, UTC)

    info: SessionInfo = {
        "path": file_path,
        "id": header["id"],
        "cwd": cwd,
        "created": created,
        "modified": modified,
        "messageCount": fields["message_count"],
        "firstMessage": fields["first_message"] or "(no messages)",
        "allMessagesText": " ".join(fields["all_messages"]),
        "status": fields["status"],
    }
    name = fields["name"]
    if name is not None:
        info["name"] = name
    if isinstance(parent_session_path, str):
        info["parentSessionPath"] = parent_session_path
    if isinstance(parent_session_kind, str):
        info["parentSessionKind"] = parent_session_kind
    model = fields["model"]
    if model is not None:
        info["model"] = model
    return info


async def build_session_info(file_path: str) -> SessionInfo | None:
    try:
        stats, fields = await asyncio.to_thread(
            _stat_and_read_session_info_fields, file_path
        )
    except OSError:
        return None
    return (
        None if fields is None else _session_info_from_fields(file_path, stats, fields)
    )


SESSION_INFO_CACHE_VERSION = 1
SESSION_INFO_CACHE_NAME = ".session-info-cache.json"


def _session_info_cache_path(directory: str) -> str:
    return os.path.join(directory, SESSION_INFO_CACHE_NAME)


def _load_session_info_cache(directory: str) -> dict[str, dict[str, Any]]:
    try:
        with open(_session_info_cache_path(directory), encoding="utf-8") as file:
            data = json.load(file)
    except OSError, ValueError:
        return {}
    if not isinstance(data, dict) or data.get("version") != SESSION_INFO_CACHE_VERSION:
        return {}
    files = data.get("files")
    if not isinstance(files, dict):
        return {}
    return {
        name: entry
        for name, entry in files.items()
        if isinstance(name, str) and isinstance(entry, dict)
    }


def _encode_cached_info(info: SessionInfo) -> dict[str, Any]:
    data = dict(info)
    data["created"] = info["created"].isoformat()
    data["modified"] = info["modified"].isoformat()
    return data


def _decode_cached_info(entry: dict[str, Any]) -> SessionInfo | None:
    raw = entry.get("info")
    if not isinstance(raw, dict):
        return None
    try:
        info = cast("SessionInfo", dict(raw))
        info["created"] = datetime.fromisoformat(raw["created"])
        info["modified"] = datetime.fromisoformat(raw["modified"])
    except KeyError, TypeError, ValueError:
        return None
    if not isinstance(info.get("messageCount"), int):
        return None
    return info


def _entry_matches(entry: dict[str, Any], stats: os.stat_result) -> bool:
    return (
        entry.get("size") == stats.st_size
        and entry.get("mtime_ns") == stats.st_mtime_ns
        and entry.get("inode", 0) == getattr(stats, "st_ino", 0)
    )


async def _build_session_info_cached(
    file_path: str, entry: dict[str, Any] | None
) -> SessionInfo | None:
    try:
        stats = await asyncio.to_thread(os.stat, file_path)
    except OSError:
        return None
    if entry is not None and _entry_matches(entry, stats):
        cached = _decode_cached_info(entry)
        if cached is not None:
            cached["path"] = file_path
            return cached
    fields = await asyncio.to_thread(_read_session_info_fields, file_path)
    return (
        None if fields is None else _session_info_from_fields(file_path, stats, fields)
    )


def _try_save_session_info_cache(
    directory: str, files: dict[str, dict[str, Any]]
) -> None:
    if not directory:
        return
    path = _session_info_cache_path(directory)
    temporary = f"{path}.{os.getpid()}.tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(
                {"version": SESSION_INFO_CACHE_VERSION, "files": files},
                file,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        os.replace(temporary, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(temporary)


def _cache_entries_for_results(
    files: list[str], results: list[SessionInfo | None]
) -> dict[str, dict[str, dict[str, Any]]]:
    by_directory: dict[str, dict[str, dict[str, Any]]] = {}
    for file_path, info in zip(files, results, strict=True):
        if info is None:
            continue
        directory = os.path.dirname(os.path.abspath(file_path))
        try:
            stats = os.stat(file_path)
        except OSError:
            continue
        name = os.path.basename(file_path)
        by_directory.setdefault(directory, {})[name] = {
            "size": stats.st_size,
            "mtime_ns": stats.st_mtime_ns,
            "inode": getattr(stats, "st_ino", 0),
            "info": _encode_cached_info(info),
        }
    return by_directory


MAX_CONCURRENT_SESSION_INFO_LOADS = 10


class SessionListError(RuntimeError):
    """会话目录里的文件全部读取失败。

    单个文件损坏只是跳过它；但如果**每个**文件都失败，说明是系统性问题
    （时间戳单位、schema 变更、权限等），此时返回空列表会让用户以为「没有
    会话」，必须报错。
    """


async def build_session_infos_with_concurrency(
    files: list[str],
    on_loaded: Callable[[], None],
    cache: Mapping[str, dict[str, Any] | None] | None = None,
) -> list[SessionInfo | None]:
    results: list[SessionInfo | None] = [None] * len(files)
    errors: list[tuple[str, BaseException]] = []
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_SESSION_INFO_LOADS)

    async def load(index: int, file: str) -> None:
        async with semaphore:
            try:
                entry = cache.get(os.path.abspath(file)) if cache is not None else None
                results[index] = await _build_session_info_cached(file, entry)
            except (OSError, ValueError, OverflowError) as error:
                errors.append((file, error))
                results[index] = None
            finally:
                on_loaded()

    await asyncio.gather(*(load(index, file) for index, file in enumerate(files)))

    if files and len(errors) == len(files):
        path, error = errors[0]
        raise SessionListError(
            f"failed to read {len(errors)} session file(s), first: {path}: "
            f"{type(error).__name__}: {error}"
        ) from errors[0][1]

    return results


async def _load_session_infos(
    files: list[str],
    on_progress: SessionListProgress | None = None,
    progress_offset: int = 0,
    progress_total: int | None = None,
) -> list[SessionInfo]:
    """并发读取文件并按进度回调产出成功的会话信息。"""
    total = progress_total if progress_total is not None else len(files)
    loaded = 0

    def on_loaded() -> None:
        nonlocal loaded
        loaded += 1
        if on_progress is not None:
            on_progress(progress_offset + loaded, total)

    directories = {os.path.dirname(os.path.abspath(file_path)) for file_path in files}
    cache_by_directory = {
        directory: _load_session_info_cache(directory) for directory in directories
    }
    cache = {
        os.path.abspath(file_path): cache_by_directory[
            os.path.dirname(os.path.abspath(file_path))
        ].get(os.path.basename(file_path))
        for file_path in files
    }
    results = await build_session_infos_with_concurrency(files, on_loaded, cache)
    updates = _cache_entries_for_results(files, results)
    for directory, entries in updates.items():
        if entries != cache_by_directory.get(directory, {}):
            _try_save_session_info_cache(directory, entries)
    return [info for info in results if info is not None]


def _jsonl_files(directory: str) -> list[str]:
    """列出目录中的 `.jsonl` 文件；不可读目录返回空列表。"""
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return [os.path.join(directory, name) for name in names if name.endswith(".jsonl")]


async def list_sessions_from_dir(
    dir: str,
    on_progress: SessionListProgress | None = None,
    progress_offset: int = 0,
    progress_total: int | None = None,
) -> list[SessionInfo]:
    if not os.path.exists(dir):
        return []

    files = await asyncio.to_thread(_jsonl_files, dir)
    return await _load_session_infos(
        files, on_progress, progress_offset, progress_total
    )


async def list_sessions_for_cwd(
    cwd: str,
    session_dir: str,
    on_progress: SessionListProgress | None = None,
) -> list[SessionInfo]:
    """列出 ``session_dir`` 中属于 ``cwd`` 的会话，按修改时间倒序。"""
    resolved_cwd = _resolve_path(cwd)
    sessions = [
        session
        for session in await list_sessions_from_dir(
            _normalize_path(session_dir), on_progress
        )
        if session_cwd_matches(session.get("cwd"), resolved_cwd)
    ]
    sessions.sort(key=lambda session: session["modified"].timestamp(), reverse=True)
    return sessions


# ── 会话存储：追加式 JSONL 条目树 ──
# 一个会话 = 一个 JSONL 文件：首行 header，之后每行一个条目。
# 所有条目构成一棵树（id/parentId），只有 leaf_id 指向的路径会进上下文。
# 压缩不删数据、分支不改数据，只是移动 leaf 指针或复制路径。
class SessionManager:
    """以 JSONL 文件中的追加式条目树管理会话。"""

    def __init__(
        self,
        cwd: str,
        session_dir: str,
        session_file: str | None,
        persist: bool,
        new_session_options: NewSessionOptions | None = None,
    ) -> None:
        self.session_id: str = ""
        self.session_file: str | None = None
        self.session_dir: str = ""
        self.cwd: str = ""
        self.persist: bool = False
        self.flushed: bool = False
        self.has_assistant: bool = False
        self.session_name: str | None = None
        self.file_entries: list[FileEntry] = []
        self.by_id: dict[str, SessionEntry] = {}
        self.labels_by_id: dict[str, str] = {}
        self.label_timestamps_by_id: dict[str, str] = {}
        self.leaf_id: str | None = None

        self.cwd = _resolve_path(cwd)
        self.session_dir = _normalize_path(session_dir)
        self.persist = persist
        if persist and self.session_dir and not os.path.exists(self.session_dir):
            os.makedirs(self.session_dir, exist_ok=True)

        if session_file:
            self.set_session_file(session_file)
        else:
            self.new_session(new_session_options)

    # -- 会话文件选择 --------------------------------------------------------

    def set_session_file(self, session_file: str) -> None:
        """切换到另一个会话文件（恢复与分支时使用）。"""
        self.session_file = _resolve_path(session_file)
        if os.path.exists(self.session_file):
            self.file_entries = load_entries_from_file(self.session_file)

            # 空文件或损坏文件（无有效 header）：重新开始，避免在没有会话头时
            # 追加消息。非空但没有合法 header 的文件不能被静默覆盖，否则会
            # 直接丢失用户的会话记录。
            if not self.file_entries:
                try:
                    file_size = os.path.getsize(self.session_file)
                except OSError:
                    file_size = 0
                if file_size > 0:
                    raise RuntimeError(
                        f"Invalid session file {self.session_file}: "
                        "missing a valid session header"
                    )
                explicit_path = self.session_file
                self.new_session()
                self.session_file = explicit_path
                self._rewrite_file()
                self.flushed = True
                return

            header = cast("SessionHeader", self.file_entries[0])
            _assert_supported_version(header, self.session_file)
            self.session_id = header["id"]

            self._build_index()
            self.flushed = True
        else:
            explicit_path = self.session_file
            self.new_session()
            self.session_file = explicit_path  # 保留 --session 传入的显式路径

    def new_session(self, options: NewSessionOptions | None = None) -> str | None:
        self.session_id = _new_session_id(options)
        timestamp = iso_now()
        parent_session = (options or {}).get("parentSession")
        parent_session_kind = (options or {}).get("parentSessionKind")
        self.file_entries = [
            _new_session_header(
                self.session_id,
                timestamp,
                self.cwd,
                parent_session,
                parent_session_kind,
            )
        ]
        self.by_id.clear()
        self.labels_by_id.clear()
        self.label_timestamps_by_id.clear()
        self.leaf_id = None
        self.flushed = False
        self.has_assistant = False
        self.session_name = None

        if self.persist:
            self.session_file = _session_file_path(
                self.get_session_dir(), timestamp, self.session_id
            )
        return self.session_file

    def _build_index(self) -> None:
        self.by_id.clear()
        self.labels_by_id.clear()
        self.label_timestamps_by_id.clear()
        self.leaf_id = None
        self.has_assistant = False
        self.session_name = None
        # 加载路径已校验第一条是会话头，后续条目才是树节点。
        for entry in self.file_entries[1:]:
            self.by_id[entry["id"]] = entry
            self.leaf_id = entry["id"]
            if _is_assistant_message(entry):
                self.has_assistant = True
            if entry["type"] == "session_info":
                self.session_name = _clean_session_name(entry.get("name"))
            if entry["type"] == "label":
                target_id = entry.get("targetId")
                if isinstance(target_id, str):
                    if entry.get("label"):
                        self.labels_by_id[target_id] = entry["label"]
                        self.label_timestamps_by_id[target_id] = (
                            entry.get("timestamp") or ""
                        )
                    else:
                        self.labels_by_id.pop(target_id, None)
                        self.label_timestamps_by_id.pop(target_id, None)

    def _rewrite_file(self) -> None:
        if not self.persist or not self.session_file:
            return
        with open(self.session_file, "w", encoding="utf-8") as file:
            file.writelines(f"{_json_entry(entry)}\n" for entry in self.file_entries)

    def is_persisted(self) -> bool:
        return self.persist

    def get_cwd(self) -> str:
        return self.cwd

    def get_session_dir(self) -> str:
        return self.session_dir

    def get_session_id(self) -> str:
        return self.session_id

    def get_session_file(self) -> str | None:
        return self.session_file

    # ── 持久化契约：第一条 assistant 出现前只写 header ──
    # 避免留下"只有用户问题"的垃圾会话；崩溃会丢未发出的会话（有意的 tradeoff）
    def _persist(self, entry: SessionEntry) -> None:
        if not self.persist or not self.session_file:
            return

        if not self.has_assistant:
            # 还没有 assistant 时只追加到已落盘文件；否则保持未落盘，
            # 等第一条 assistant 到来再一次性写入全部条目。
            if self.flushed:
                with open(self.session_file, "a", encoding="utf-8") as file:
                    file.write(f"{_json_entry(entry)}\n")
            return

        if not self.flushed:
            with open(self.session_file, "x", encoding="utf-8") as file:
                file.writelines(f"{_json_entry(item)}\n" for item in self.file_entries)
            self.flushed = True
        else:
            with open(self.session_file, "a", encoding="utf-8") as file:
                file.write(f"{_json_entry(entry)}\n")

    def _append_entry(self, entry: SessionEntry) -> None:
        self.file_entries.append(entry)
        self.by_id[entry["id"]] = entry
        self.leaf_id = entry["id"]
        if _is_assistant_message(entry):
            self.has_assistant = True
        self._persist(entry)

    def _append_new_entry(self, entry_type: str, /, **fields: Any) -> SessionEntry:
        """构造并追加一个新条目，返回条目本身。"""
        entry: SessionEntry = {
            "type": entry_type,
            "id": generate_id(self.by_id),
            "parentId": self.leaf_id,
            "timestamp": iso_now(),
            **fields,
        }
        self._append_entry(entry)
        return entry

    def append_message(self, message: Any) -> str:
        """把消息追加为当前叶子的子节点，然后推进叶子。"""
        return self._append_new_entry("message", message=message)["id"]

    def append_thinking_level_change(self, thinking_level: str) -> str:
        return self._append_new_entry(
            "thinking_level_change", thinkingLevel=thinking_level
        )["id"]

    def append_model_change(self, provider: str, model_id: str) -> str:
        return self._append_new_entry(
            "model_change", provider=provider, modelId=model_id
        )["id"]

    def append_tools_change(self, active_tools: list[str]) -> str:
        """记录当前激活工具集合，供恢复会话时还原。"""
        return self._append_new_entry("tools_change", activeTools=list(active_tools))[
            "id"
        ]

    def get_active_tools_state(self) -> list[str] | None:
        """返回最后一次记录的工具集合。"""
        for entry in reversed(self.file_entries):
            if entry.get("type") == "tools_change":
                tools = entry.get("activeTools")
                if isinstance(tools, list):
                    return [item for item in tools if isinstance(item, str)]
        return None

    def append_usage(
        self,
        kind: str,
        provider: str,
        model: str,
        usage: Any,
        note: str | None = None,
    ) -> str:
        """记录不随消息进入上下文的模型用量。"""
        fields: dict[str, Any] = {
            "kind": kind,
            "provider": provider,
            "model": model,
            "usage": usage,
        }
        if note:
            fields["note"] = note
        return self._append_new_entry("usage", **fields)["id"]

    def append_compaction(
        self,
        summary: str,
        first_kept_entry_id: str,
        tokens_before: int,
        details: Any = None,
        from_hook: bool | None = None,
        usage: Any = None,
    ) -> str:
        fields: dict[str, Any] = {
            "summary": summary,
            "firstKeptEntryId": first_kept_entry_id,
            "tokensBefore": tokens_before,
        }
        if details is not None:
            fields["details"] = details
        if from_hook is not None:
            fields["fromHook"] = from_hook
        if usage is not None:
            fields["usage"] = usage
        return self._append_new_entry("compaction", **fields)["id"]

    def append_custom_entry(self, custom_type: str, data: Any = None) -> str:
        fields: dict[str, Any] = {"customType": custom_type}
        if data is not None:
            fields["data"] = data
        return self._append_new_entry("custom", **fields)["id"]

    def append_session_info(self, name: str) -> str:
        sanitized_name = _clean_session_name(name) or ""
        entry = self._append_new_entry("session_info", name=sanitized_name)
        self.session_name = sanitized_name or None
        return entry["id"]

    def get_session_name(self) -> str | None:
        """返回最新 session_info 条目中的会话名。"""
        return self.session_name

    def append_custom_message_entry(
        self,
        custom_type: str,
        content: str | list[Any],
        display: bool,
        details: Any = None,
    ) -> str:
        fields: dict[str, Any] = {
            "customType": custom_type,
            "content": content,
            "display": display,
        }
        if details is not None:
            fields["details"] = details
        return self._append_new_entry("custom_message", **fields)["id"]

    # -- 树遍历 --------------------------------------------------------------

    def get_leaf_id(self) -> str | None:
        return self.leaf_id

    def get_entry(self, id: str) -> SessionEntry | None:
        return self.by_id.get(id)

    def get_label(self, id: str) -> str | None:
        return self.labels_by_id.get(id)

    def append_label_change(self, target_id: str, label: str | None) -> str:
        """设置或清除条目的标签。"""
        if target_id not in self.by_id:
            raise RuntimeError(f"Entry {target_id} not found")
        entry = self._append_new_entry("label", targetId=target_id, label=label)
        if label:
            self.labels_by_id[target_id] = label
            self.label_timestamps_by_id[target_id] = entry["timestamp"]
        else:
            self.labels_by_id.pop(target_id, None)
            self.label_timestamps_by_id.pop(target_id, None)
        return entry["id"]

    def get_branch(self, from_id: str | None = None) -> list[SessionEntry]:
        """从某条目回溯到根，按路径顺序返回全部条目。"""
        path: list[SessionEntry] = []
        start_id = from_id if from_id is not None else self.leaf_id
        current = self.by_id.get(start_id) if start_id else None
        visited: set[str] = set()
        while current is not None and current["id"] not in visited:
            visited.add(current["id"])
            path.append(current)
            parent_id = current.get("parentId")
            current = self.by_id.get(parent_id) if isinstance(parent_id, str) else None
        path.reverse()
        return path

    def build_session_context(self) -> SessionContext:
        """构建发送给 LLM 的会话上下文。"""
        return build_session_context(self.get_entries(), self.leaf_id, self.by_id)

    def get_header(self) -> SessionHeader | None:
        # 加载路径已校验第一条是会话头。
        return (
            cast("SessionHeader", self.file_entries[0]) if self.file_entries else None
        )

    def get_entries(self) -> list[SessionEntry]:
        """获取全部会话条目（不含 header），返回浅拷贝。"""
        return self.file_entries[1:]

    def get_tree(self) -> list[SessionTreeNode]:
        """以树结构返回会话。"""
        entries = self.get_entries()
        node_map: dict[str, SessionTreeNode] = {}
        roots: list[SessionTreeNode] = []

        for entry in entries:
            label = self.labels_by_id.get(entry["id"])
            label_timestamp = self.label_timestamps_by_id.get(entry["id"])
            node: SessionTreeNode = {"entry": entry, "children": []}
            if label is not None:
                node["label"] = label
            if label_timestamp is not None:
                node["labelTimestamp"] = label_timestamp
            node_map[entry["id"]] = node

        for entry in entries:
            node = node_map[entry["id"]]
            parent_id = entry.get("parentId")
            if parent_id is None or parent_id == entry["id"]:
                roots.append(node)
            else:
                parent = node_map.get(parent_id)
                if parent is not None:
                    parent["children"].append(node)
                else:
                    # 孤儿条目，视为根节点
                    roots.append(node)

        # 按时间戳排序子节点（旧到新），使用显式栈以避免深递归。
        stack: list[SessionTreeNode] = list(roots)
        while stack:
            node = stack.pop()
            node["children"].sort(
                key=lambda child: _parse_date(child["entry"]["timestamp"]).timestamp()
            )
            stack.extend(node["children"])

        return roots

    # -- 分支 ----------------------------------------------------------------

    def branch(self, branch_from_id: str) -> None:
        """从较早的条目开始新分支。"""
        if branch_from_id not in self.by_id:
            raise RuntimeError(f"Entry {branch_from_id} not found")
        self.leaf_id = branch_from_id

    def reset_leaf(self) -> None:
        """把叶子指针重置为空（回到任何条目之前）。"""
        self.leaf_id = None

    def branch_with_summary(
        self,
        branch_from_id: str | None,
        summary: str,
        details: Any = None,
        from_hook: bool | None = None,
        usage: Any = None,
    ) -> str:
        """以被放弃路径的摘要开始新分支。"""
        if branch_from_id is not None and branch_from_id not in self.by_id:
            raise RuntimeError(f"Entry {branch_from_id} not found")
        self.leaf_id = branch_from_id
        entry: SessionEntry = {
            "type": "branch_summary",
            "id": generate_id(self.by_id),
            "parentId": branch_from_id,
            "timestamp": iso_now(),
            "fromId": branch_from_id or "root",
            "summary": summary,
        }
        if details is not None:
            entry["details"] = details
        if from_hook is not None:
            entry["fromHook"] = from_hook
        if usage is not None:
            entry["usage"] = usage
        self._append_entry(entry)
        return entry["id"]

    def create_branched_session(self, leaf_id: str) -> str | None:
        """创建只包含根→叶路径的新会话文件。"""
        previous_session_file = self.session_file
        path = self.get_branch(leaf_id)
        if not path:
            raise RuntimeError(f"Entry {leaf_id} not found")

        # 标签是真实树条目；重新链接保留路径，避免删除标签后让后续子树
        # 变成孤儿。
        path_without_labels: list[SessionEntry] = []
        path_parent_id: str | None = None
        for entry in path:
            if entry["type"] == "label":
                continue
            path_without_labels.append({**entry, "parentId": path_parent_id})
            path_parent_id = entry["id"]

        new_session_id = create_session_id()
        timestamp = iso_now()
        header = _new_session_header(
            new_session_id,
            timestamp,
            self.cwd,
            previous_session_file if self.persist else None,
        )

        path_entry_ids: set[str] = {entry["id"] for entry in path_without_labels}
        labels_to_write: list[tuple[str, str, str]] = []
        for target_id, label in self.labels_by_id.items():
            if target_id in path_entry_ids:
                labels_to_write.append(
                    (target_id, label, self.label_timestamps_by_id[target_id])
                )

        label_entries: list[SessionEntry] = []
        parent_id = path_without_labels[-1]["id"] if path_without_labels else None
        for target_id, label, label_timestamp in labels_to_write:
            label_entry: SessionEntry = {
                "type": "label",
                "id": generate_id(path_entry_ids),
                "parentId": parent_id,
                "timestamp": label_timestamp,
                "targetId": target_id,
                "label": label,
            }
            path_entry_ids.add(label_entry["id"])
            label_entries.append(label_entry)
            parent_id = label_entry["id"]

        self.file_entries = [header, *path_without_labels, *label_entries]
        self.session_id = new_session_id
        self._build_index()

        if not self.persist:
            return None

        self.session_file = _session_file_path(
            self.get_session_dir(), timestamp, new_session_id
        )
        # 只有包含 assistant 消息时才立即写文件；否则交给 _persist 的
        # 首条响应契约。
        if self.has_assistant:
            self._rewrite_file()
            self.flushed = True
        else:
            self.flushed = False
        return self.session_file

    # -- 工厂方法 ------------------------------------------------------------

    @staticmethod
    def create(
        cwd: str,
        session_dir: str,
        options: NewSessionOptions | None = None,
    ) -> SessionManager:
        """在调用方给定的目录中创建会话；默认目录策略由应用层决定。"""
        return SessionManager(cwd, _normalize_path(session_dir), None, True, options)

    @staticmethod
    def open(
        path: str,
        session_dir: str | None = None,
        cwd_override: str | None = None,
        default_session_dir: str | None = None,
    ) -> SessionManager:
        """打开指定会话文件。

        ``session_dir`` 与 ``default_session_dir`` 都未给出时，沿用文件所在目录，
        这是只读调用方（导出、改名）的兼容路径。写新会话的应用入口应传入
        ``default_session_dir``，让 ``/new`` 落在会话 cwd 的默认目录，而不是
        打开文件所在的目录。
        """
        resolved_path = _resolve_path(path)
        header = read_session_header(resolved_path)
        header_cwd = header.get("cwd") if header else None
        cwd = (
            cwd_override
            or (header_cwd if isinstance(header_cwd, str) else None)
            or os.getcwd()
        )
        explicit_dir = session_dir or default_session_dir
        directory = (
            _normalize_path(explicit_dir)
            if explicit_dir
            else os.path.dirname(resolved_path)
        )
        return SessionManager(cwd, directory, resolved_path, True)

    @staticmethod
    def continue_recent(cwd: str, session_dir: str) -> SessionManager:
        """继续最近一个属于 ``cwd`` 的会话；没有时新建。"""
        dir = _normalize_path(session_dir)
        most_recent = find_most_recent_session(dir, cwd)
        if most_recent:
            return SessionManager(cwd, dir, most_recent, True)
        return SessionManager(cwd, dir, None, True)

    @staticmethod
    def in_memory(cwd: str | None = None) -> SessionManager:
        """创建不落盘的会话。"""
        return SessionManager(cwd or os.getcwd(), "", None, False)

    @staticmethod
    def fork_from(
        source_path: str,
        target_cwd: str,
        session_dir: str,
        options: NewSessionOptions | None = None,
    ) -> SessionManager:
        """把会话从另一个项目目录复制到当前项目。"""
        resolved_source_path = _resolve_path(source_path)
        resolved_target_cwd = _resolve_path(target_cwd)
        source_entries = load_entries_from_file(resolved_source_path)
        if not source_entries:
            raise RuntimeError(
                f"Cannot fork: source session file is empty or invalid: {resolved_source_path}"
            )

        _assert_supported_version(
            cast("SessionHeader", source_entries[0]), resolved_source_path
        )

        dir = _normalize_path(session_dir)
        if not os.path.exists(dir):
            os.makedirs(dir, exist_ok=True)

        new_session_id = _new_session_id(options)
        timestamp = iso_now()
        new_session_file = _session_file_path(dir, timestamp, new_session_id)
        new_header = _new_session_header(
            new_session_id, timestamp, resolved_target_cwd, resolved_source_path
        )
        with open(new_session_file, "x", encoding="utf-8") as file:
            file.write(f"{_json_entry(new_header)}\n")
            for entry in source_entries[1:]:
                file.write(f"{_json_entry(entry)}\n")

        return SessionManager(resolved_target_cwd, dir, new_session_file, True)

    @staticmethod
    async def list_all(
        sessions_dir: str,
        on_progress: SessionListProgress | None = None,
    ) -> list[SessionInfo]:
        """列出 ``sessions_dir`` 下所有项目目录的会话。"""
        sessions_dir = _normalize_path(sessions_dir)
        if not os.path.exists(sessions_dir):
            return []

        try:
            entries = cast(
                "list[str]", await asyncio.to_thread(os.listdir, sessions_dir)
            )
        except OSError:
            return []
        dirs = [
            os.path.join(sessions_dir, name)
            for name in entries
            if os.path.isdir(os.path.join(sessions_dir, name))
        ]
        dir_files = await asyncio.gather(
            *(asyncio.to_thread(_jsonl_files, directory) for directory in dirs)
        )
        sessions = await _load_session_infos(
            [file for files in dir_files for file in files], on_progress
        )
        sessions.sort(key=lambda session: session["modified"].timestamp(), reverse=True)
        return sessions


class ReadonlySessionManager(Protocol):
    """面向扩展的 ``SessionManager`` 只读视图。"""

    def get_cwd(self) -> str: ...
    def get_session_dir(self) -> str: ...
    def get_session_id(self) -> str: ...
    def get_session_file(self) -> str | None: ...
    def get_leaf_id(self) -> str | None: ...
    def get_entry(self, id: str) -> SessionEntry | None: ...
    def get_label(self, id: str) -> str | None: ...
    def get_branch(self, from_id: str | None = None) -> list[SessionEntry]: ...
    def get_header(self) -> SessionHeader | None: ...
    def get_entries(self) -> list[SessionEntry]: ...
    def get_tree(self) -> list[SessionTreeNode]: ...
    def get_session_name(self) -> str | None: ...
