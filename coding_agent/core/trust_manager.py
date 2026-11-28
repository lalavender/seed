"""项目信任状态存储与锁。"""

import json
import os
import time
from collections.abc import Callable
from contextlib import suppress
from typing import TypedDict

from ..config import CONFIG_DIR_NAME
from ..utils.paths import canonicalize_path, resolve_path

ProjectTrustDecision = bool | None


class ProjectTrustStoreEntry(TypedDict):
    path: str
    decision: bool


class ProjectTrustUpdate(TypedDict):
    path: str
    decision: ProjectTrustDecision


class ProjectTrustOption(TypedDict, total=False):
    label: str
    trusted: bool
    updates: list[ProjectTrustUpdate]
    savedPath: str  # optional like the TS property


TrustFile = dict[str, bool | None]

TRUST_REQUIRING_PROJECT_CONFIG_RESOURCES: tuple[str, ...] = (
    "settings.json",
    "extensions",
    "skills",
    "prompts",
    "themes",
    "SYSTEM.md",
    "APPEND_SYSTEM.md",
)


def normalize_cwd(cwd: str) -> str:
    return canonicalize_path(resolve_path(cwd))


def _exists(path: str) -> bool:
    return os.path.exists(path)


def find_nearest_trust_entry(
    data: TrustFile, cwd: str
) -> ProjectTrustStoreEntry | None:
    current_dir = normalize_cwd(cwd)
    while True:
        value = data.get(current_dir)
        if value is True or value is False:
            return {"path": current_dir, "decision": value}

        parent_dir = os.path.dirname(current_dir)
        if parent_dir == current_dir:
            return None
        current_dir = parent_dir


def get_project_trust_parent_path(cwd: str) -> str | None:
    trust_path = normalize_cwd(cwd)
    parent_dir = os.path.dirname(trust_path)
    return None if parent_dir == trust_path else parent_dir


def get_project_trust_options(
    cwd: str, options: dict[str, bool] | None = None
) -> list[ProjectTrustOption]:
    trust_path = normalize_cwd(cwd)
    include_session_only = bool(options and options.get("includeSessionOnly"))
    trust_options: list[ProjectTrustOption] = [
        {
            "label": "Trust",
            "trusted": True,
            "updates": [{"path": trust_path, "decision": True}],
            "savedPath": trust_path,
        }
    ]
    parent_path = get_project_trust_parent_path(cwd)
    if parent_path is not None:
        trust_options.append(
            {
                "label": f"Trust parent folder ({parent_path})",
                "trusted": True,
                "updates": [
                    {"path": parent_path, "decision": True},
                    {"path": trust_path, "decision": None},
                ],
                "savedPath": parent_path,
            }
        )
    if include_session_only:
        trust_options.append(
            {"label": "Trust (this session only)", "trusted": True, "updates": []}
        )
    trust_options.append(
        {
            "label": "Do not trust",
            "trusted": False,
            "updates": [{"path": trust_path, "decision": False}],
            "savedPath": trust_path,
        }
    )
    if include_session_only:
        trust_options.append(
            {
                "label": "Do not trust (this session only)",
                "trusted": False,
                "updates": [],
            }
        )
    return trust_options


def read_trust_file(path: str) -> TrustFile:
    if not _exists(path):
        return {}

    try:
        with open(path, encoding="utf-8") as file:
            parsed = json.load(file)
    except (OSError, ValueError) as error:
        raise RuntimeError(f"Failed to read trust store {path}: {error}") from error

    if not isinstance(parsed, dict):
        raise TypeError(f"Invalid trust store {path}: expected an object")

    data: TrustFile = {}
    for key, value in parsed.items():
        if value is not True and value is not False and value is not None:
            raise RuntimeError(
                f"Invalid trust store {path}: value for {json.dumps(key)} must be true, false, or null"
            )
        data[key] = value
    return data


def write_trust_file(path: str, data: TrustFile) -> None:
    sorted_data: TrustFile = {}
    for key in sorted(data.keys()):
        value = data[key]
        if value is True or value is False or value is None:
            sorted_data[key] = value
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        file.write(f"{json.dumps(sorted_data, indent=2, ensure_ascii=False)}\n")


def _acquire_lock_file(
    lock_path: str, max_attempts: int = 10, delay_ms: int = 20
) -> Callable[[], None]:
    last_error: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            return lambda: _release_lock_file(lock_path)
        except FileExistsError as error:
            last_error = error
            if attempt == max_attempts:
                raise
            time.sleep(delay_ms / 1000)
    raise RuntimeError("Failed to acquire trust store lock") from last_error


def _release_lock_file(lock_path: str) -> None:
    with suppress(OSError):
        os.remove(lock_path)


def acquire_trust_lock_sync(path: str) -> Callable[[], None]:
    trust_dir = os.path.dirname(path)
    os.makedirs(trust_dir, exist_ok=True)
    return _acquire_lock_file(f"{path}.lock")


def with_trust_file_lock(path: str, fn: Callable[[], object]) -> object:
    release = acquire_trust_lock_sync(path)
    try:
        return fn()
    finally:
        release()


def has_trust_requiring_project_resources(cwd: str) -> bool:
    """True when cwd has project-local resources gated by project trust."""
    home_dir = canonicalize_path(
        resolve_path(os.environ.get("HOME") or os.path.expanduser("~"))
    )
    user_agents_skills_dir = os.path.join(home_dir, ".agents", "skills")
    current_dir = canonicalize_path(resolve_path(cwd))

    config_dir = os.path.join(current_dir, CONFIG_DIR_NAME)
    if any(
        _exists(os.path.join(config_dir, entry))
        for entry in TRUST_REQUIRING_PROJECT_CONFIG_RESOURCES
    ):
        return True

    while True:
        agents_skills_dir = os.path.join(current_dir, ".agents", "skills")
        if agents_skills_dir != user_agents_skills_dir and _exists(agents_skills_dir):
            return True

        parent_dir = os.path.dirname(current_dir)
        if parent_dir == current_dir:
            return False
        current_dir = parent_dir


class ProjectTrustStore:
    def __init__(self, agent_dir: str) -> None:
        self.trust_path = os.path.join(resolve_path(agent_dir), "trust.json")

    def get(self, cwd: str) -> ProjectTrustDecision:
        entry = self.get_entry(cwd)
        return entry["decision"] if entry else None

    def get_entry(self, cwd: str) -> ProjectTrustStoreEntry | None:
        def read() -> ProjectTrustStoreEntry | None:
            return find_nearest_trust_entry(read_trust_file(self.trust_path), cwd)

        result: ProjectTrustStoreEntry | None = with_trust_file_lock(
            self.trust_path, read
        )  # type: ignore[assignment]
        return result

    def set(self, cwd: str, decision: ProjectTrustDecision) -> None:
        self.set_many([{"path": cwd, "decision": decision}])

    def set_many(self, decisions: list[ProjectTrustUpdate]) -> None:
        def update() -> None:
            data = read_trust_file(self.trust_path)
            for decision in decisions:
                key = normalize_cwd(decision["path"])
                if decision["decision"] is None:
                    data.pop(key, None)
                else:
                    data[key] = decision["decision"]
            write_trust_file(self.trust_path, data)

        with_trust_file_lock(self.trust_path, update)
