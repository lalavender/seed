"""npm/git/local 包的解析、安装与更新。"""

import asyncio
import glob as glob_module
import hashlib
import json
import os
import re
import shutil
from collections.abc import Awaitable, Callable
from contextlib import suppress
from functools import cmp_to_key
from typing import TYPE_CHECKING, Any, cast

from coding_agent.app_config import CONFIG_DIR_NAME
from coding_agent.core.runtime import is_stdout_taken_over
from coding_agent.env import offline_mode_enabled
from coding_agent.utils.git import GitSource, parse_git_url
from coding_agent.utils.paths import (
    canonicalize_path,
    is_local_path,
    mark_path_ignored_by_cloud_sync,
    resolve_path,
)
from coding_agent.utils.shell import spawn_process_sync

from .package_sources import (
    GIT_UPDATE_CONCURRENCY,
    NETWORK_TIMEOUT_MS,
    RESOURCE_TYPES,
    UPDATE_CHECK_CONCURRENCY,
    ConfiguredPackage,
    ConfiguredUpdateSource,
    GitUpdateTarget,
    InstalledSourceScope,
    LocalSource,
    MissingSourceAction,
    NpmSource,
    NpmUpdateTarget,
    PackageFilter,
    PackageManager,
    PackageManagerOptions,
    PackageUpdate,
    ParsedSource,
    PathMetadata,
    ProgressCallback,
    ProgressEvent,
    ResolvedPaths,
    ResolvedResource,
    ResourceAccumulator,
    ResourceType,
    SeedManifest,
    SourceScope,
    _get_npm_version_range,
    _has_glob_pattern,
    _is_exact_npm_version,
    _is_override_pattern,
    _max_satisfying,
    _rcompare,
    _satisfies,
    _split_patterns,
    apply_patterns,
    collect_ancestor_agents_skill_dirs,
    collect_auto_extension_entries,
    collect_auto_prompt_entries,
    collect_auto_skill_entries,
    collect_auto_theme_entries,
    collect_resource_files,
    get_env,
    get_extension_temp_folder,
    get_home_dir,
    get_package_manager_name,
    is_enabled_by_overrides,
    resource_precedence_rank,
)

if TYPE_CHECKING:
    from coding_agent.core.settings import Settings


class DefaultPackageManager(PackageManager):
    def __init__(self, options: PackageManagerOptions) -> None:
        self.cwd = resolve_path(options.get("cwd", ""))
        self.agent_dir = resolve_path(options.get("agentDir", ""))
        self.settingsManager = options["settingsManager"]
        self.globalNpmRoot: str | None = None
        self.globalNpmRootCommandKey: str | None = None
        self._state: dict[str, ProgressCallback | None] = {"progress_callback": None}

    def set_progress_callback(self, callback: ProgressCallback | None) -> None:
        self._state["progress_callback"] = callback

    def add_source_to_settings(
        self, source: str, options: dict[str, Any] | None = None
    ) -> bool:
        scope: SourceScope = "project" if (options or {}).get("local") else "user"
        current_settings = (
            self.settingsManager.get_project_settings()
            if scope == "project"
            else self.settingsManager.get_global_settings()
        )
        current_packages: list[Any] = current_settings.get("packages") or []
        normalized_source = self._normalize_package_source_for_settings(source, scope)
        match_index = next(
            (
                index
                for index, existing in enumerate(current_packages)
                if self._package_sources_match(existing, source, scope)
            ),
            -1,
        )
        if match_index != -1:
            existing = current_packages[match_index]
            if self._get_package_source_string(existing) == normalized_source:
                return False
            next_packages = list(current_packages)
            next_packages[match_index] = (
                normalized_source
                if isinstance(existing, str)
                else {**existing, "source": normalized_source}
            )
            if scope == "project":
                self.settingsManager.set_project_packages(next_packages)
            else:
                self.settingsManager.set_packages(next_packages)
            return True
        next_packages = [*current_packages, normalized_source]
        if scope == "project":
            self.settingsManager.set_project_packages(next_packages)
        else:
            self.settingsManager.set_packages(next_packages)
        return True

    def remove_source_from_settings(
        self, source: str, options: dict[str, Any] | None = None
    ) -> bool:
        scope: SourceScope = "project" if (options or {}).get("local") else "user"
        current_settings = (
            self.settingsManager.get_project_settings()
            if scope == "project"
            else self.settingsManager.get_global_settings()
        )
        current_packages: list[Any] = current_settings.get("packages") or []
        next_packages = [
            existing
            for existing in current_packages
            if not self._package_sources_match(existing, source, scope)
        ]
        changed = len(next_packages) != len(current_packages)
        if not changed:
            return False
        if scope == "project":
            self.settingsManager.set_project_packages(next_packages)
        else:
            self.settingsManager.set_packages(next_packages)
        return True

    def get_installed_path(self, source: str, scope: SourceScope) -> str | None:
        parsed = self._parse_source(source)
        if parsed["type"] == "npm":
            path = self._get_npm_install_path(parsed, scope)
            return path if os.path.exists(path) else None
        if parsed["type"] == "git":
            path = self._get_git_install_path(parsed, scope)
            return path if os.path.exists(path) else None
        if parsed["type"] == "local":
            base_dir = self._get_base_dir_for_scope(scope)
            path = self._resolve_path_from_base(parsed["path"], base_dir)
            return path if os.path.exists(path) else None
        return None

    def _emit_progress(self, event: ProgressEvent) -> None:
        callback = self._state["progress_callback"]
        if callback is not None:
            callback(event)

    async def _with_progress(
        self,
        action: str,
        source: str,
        message: str,
        operation: Callable[[], Awaitable[None]],
    ) -> None:
        self._emit_progress(
            {"type": "start", "action": action, "source": source, "message": message}
        )
        try:
            await operation()
            self._emit_progress(
                {"type": "complete", "action": action, "source": source}
            )
        except Exception as error:
            error_message = str(error)
            self._emit_progress(
                {
                    "type": "error",
                    "action": action,
                    "source": source,
                    "message": error_message,
                }
            )
            raise

    async def resolve(
        self, on_missing: Callable[[str], Awaitable[MissingSourceAction]] | None = None
    ) -> ResolvedPaths:
        accumulator = self._create_accumulator()
        global_settings = self.settingsManager.get_global_settings()
        project_settings = self.settingsManager.get_project_settings()

        # Collect all packages with scope (project first so cwd resources win collisions)
        all_packages: list[dict[str, Any]] = []
        for pkg in project_settings.get("packages") or []:
            all_packages.append({"pkg": pkg, "scope": "project"})
        for pkg in global_settings.get("packages") or []:
            all_packages.append({"pkg": pkg, "scope": "user"})

        # Dedupe: project scope wins over global for same package identity
        package_sources = self._dedupe_packages(all_packages)
        await self._resolve_package_sources(package_sources, accumulator, on_missing)

        global_base_dir = self.agent_dir
        project_base_dir = os.path.join(self.cwd, CONFIG_DIR_NAME)

        for resource_type in RESOURCE_TYPES:
            target = self._get_target_map(accumulator, resource_type)
            global_entries: list[str] = global_settings.get(resource_type) or []
            project_entries: list[str] = project_settings.get(resource_type) or []
            self._resolve_local_entries(
                project_entries,
                resource_type,
                target,
                {
                    "source": "local",
                    "scope": "project",
                    "origin": "top-level",
                },
                project_base_dir,
            )
            self._resolve_local_entries(
                global_entries,
                resource_type,
                target,
                {
                    "source": "local",
                    "scope": "user",
                    "origin": "top-level",
                },
                global_base_dir,
            )

        self._add_auto_discovered_resources(
            accumulator,
            global_settings,
            project_settings,
            global_base_dir,
            project_base_dir,
        )

        return self._to_resolved_paths(accumulator)

    async def resolve_extension_sources(
        self, sources: list[str], options: dict[str, Any] | None = None
    ) -> ResolvedPaths:
        accumulator = self._create_accumulator()
        options = options or {}
        scope: SourceScope = (
            "temporary"
            if options.get("temporary")
            else "project"
            if options.get("local")
            else "user"
        )
        package_sources = [{"pkg": source, "scope": scope} for source in sources]
        await self._resolve_package_sources(package_sources, accumulator)
        return self._to_resolved_paths(accumulator)

    def list_configured_packages(self) -> list[ConfiguredPackage]:
        global_settings = self.settingsManager.get_global_settings()
        project_settings = self.settingsManager.get_project_settings()
        configured_packages: list[ConfiguredPackage] = []

        for pkg in global_settings.get("packages") or []:
            source = pkg if isinstance(pkg, str) else pkg["source"]
            configured_packages.append(
                {
                    "source": source,
                    "scope": "user",
                    "filtered": not isinstance(pkg, str),
                    "installedPath": self.get_installed_path(source, "user"),
                }
            )

        for pkg in project_settings.get("packages") or []:
            source = pkg if isinstance(pkg, str) else pkg["source"]
            configured_packages.append(
                {
                    "source": source,
                    "scope": "project",
                    "filtered": not isinstance(pkg, str),
                    "installedPath": self.get_installed_path(source, "project"),
                }
            )

        return configured_packages

    async def install(self, source: str, options: dict[str, Any] | None = None) -> None:
        parsed = self._parse_source(source)
        scope: SourceScope = "project" if (options or {}).get("local") else "user"
        self._assert_project_trusted_for_scope(scope)

        async def operation() -> None:
            if parsed["type"] == "npm":
                await self._install_npm(parsed, scope, False)
                return
            if parsed["type"] == "git":
                await self._install_git(parsed, scope)
                return
            if parsed["type"] == "local":
                resolved = self._resolve_path(parsed["path"])
                if not os.path.exists(resolved):
                    raise RuntimeError(f"Path does not exist: {resolved}")
                return
            raise RuntimeError(f"Unsupported install source: {source}")

        await self._with_progress(
            "install", source, f"Installing {source}...", operation
        )

    async def install_and_persist(
        self, source: str, options: dict[str, Any] | None = None
    ) -> None:
        await self.install(source, options)
        self.add_source_to_settings(source, options)

    async def remove(self, source: str, options: dict[str, Any] | None = None) -> None:
        parsed = self._parse_source(source)
        scope: SourceScope = "project" if (options or {}).get("local") else "user"
        self._assert_project_trusted_for_scope(scope)

        async def operation() -> None:
            if parsed["type"] == "npm":
                await self._uninstall_npm(parsed, scope)
                return
            if parsed["type"] == "git":
                await self._remove_git(parsed, scope)
                return
            if parsed["type"] == "local":
                return
            raise RuntimeError(f"Unsupported remove source: {source}")

        await self._with_progress("remove", source, f"Removing {source}...", operation)

    async def remove_and_persist(
        self, source: str, options: dict[str, Any] | None = None
    ) -> bool:
        await self.remove(source, options)
        return self.remove_source_from_settings(source, options)

    async def update(self, source: str | None = None) -> None:
        global_settings = self.settingsManager.get_global_settings()
        project_settings = self.settingsManager.get_project_settings()
        identity = self._get_package_identity(source) if source else None
        matched = False
        update_sources: list[ConfiguredUpdateSource] = []

        for pkg in global_settings.get("packages") or []:
            source_str = pkg if isinstance(pkg, str) else pkg["source"]
            if identity and self._get_package_identity(source_str, "user") != identity:
                continue
            matched = True
            update_sources.append({"source": source_str, "scope": "user"})
        for pkg in project_settings.get("packages") or []:
            source_str = pkg if isinstance(pkg, str) else pkg["source"]
            if (
                identity
                and self._get_package_identity(source_str, "project") != identity
            ):
                continue
            matched = True
            update_sources.append({"source": source_str, "scope": "project"})

        if source and not matched:
            configured: list[Any] = [
                *(global_settings.get("packages") or []),
                *(project_settings.get("packages") or []),
            ]
            raise RuntimeError(
                self._build_no_matching_package_message(source, configured)
            )

        await self._update_configured_sources(update_sources)

    async def _update_configured_sources(
        self, sources: list[ConfiguredUpdateSource]
    ) -> None:
        if offline_mode_enabled() or not sources:
            return

        npm_candidates: list[NpmUpdateTarget] = []
        git_candidates: list[GitUpdateTarget] = []

        for entry in sources:
            parsed = self._parse_source(entry["source"])
            # Pinned npm versions are fixed. Pinned git refs are configured checkout targets,
            # so include them to reconcile an existing clone when the configured ref changes.
            if parsed["type"] == "npm":
                if not parsed.get("pinned"):
                    npm_candidates.append({**entry, "parsed": parsed})
            elif parsed["type"] == "git":
                git_candidates.append({**entry, "parsed": parsed})

        npm_check_tasks: list[Callable[[], Awaitable[dict[str, Any]]]] = []

        def make_npm_check(
            entry: NpmUpdateTarget,
        ) -> Callable[[], Awaitable[dict[str, Any]]]:
            async def check() -> dict[str, Any]:
                return {
                    "entry": entry,
                    "shouldUpdate": await self._should_update_npm_source(
                        entry["parsed"], entry["scope"]
                    ),
                }

            return check

        for entry in npm_candidates:
            npm_check_tasks.append(make_npm_check(entry))
        npm_check_results = await self._run_with_concurrency(
            npm_check_tasks, UPDATE_CHECK_CONCURRENCY
        )
        user_npm_updates: list[NpmUpdateTarget] = []
        project_npm_updates: list[NpmUpdateTarget] = []
        for result in npm_check_results:
            if not result["shouldUpdate"]:
                continue
            if result["entry"]["scope"] == "user":
                user_npm_updates.append(result["entry"])
            else:
                project_npm_updates.append(result["entry"])

        tasks: list[Awaitable[Any]] = []
        if user_npm_updates:
            tasks.append(self._update_npm_batch(user_npm_updates, "user"))
        if project_npm_updates:
            tasks.append(self._update_npm_batch(project_npm_updates, "project"))

        if git_candidates:
            git_tasks: list[Callable[[], Awaitable[None]]] = []

            def make_git_update(
                entry: GitUpdateTarget,
            ) -> Callable[[], Awaitable[None]]:
                async def update_one() -> None:
                    async def operation() -> None:
                        await self._update_git(entry["parsed"], entry["scope"])

                    await self._with_progress(
                        "update",
                        entry["source"],
                        f"Updating {entry['source']}...",
                        operation,
                    )

                return update_one

            for entry in git_candidates:
                git_tasks.append(make_git_update(entry))
            tasks.append(self._run_with_concurrency(git_tasks, GIT_UPDATE_CONCURRENCY))

        await asyncio.gather(*tasks)

    async def _should_update_npm_source(
        self, source: NpmSource, scope: InstalledSourceScope
    ) -> bool:
        installed_path = self._get_managed_npm_install_path(source, scope)
        installed_version = (
            self._get_installed_npm_version(installed_path)
            if os.path.exists(installed_path)
            else None
        )
        if not installed_version:
            return True

        try:
            target_version = await self._get_latest_npm_version(
                source["spec"] if source.get("version") else source["name"],
                source.get("range"),
            )
            return target_version != installed_version
        except Exception:  # noqa: BLE001 - preserve update behavior when lookup fails
            # Preserve existing update behavior when version lookup fails.
            return True

    async def _update_npm_batch(
        self, sources: list[NpmUpdateTarget], scope: InstalledSourceScope
    ) -> None:
        if not sources:
            return

        source_label = (
            sources[0]["source"] if len(sources) == 1 else f"{scope} npm packages"
        )
        message = (
            f"Updating {sources[0]['source']}..."
            if len(sources) == 1
            else f"Updating {scope} npm packages..."
        )
        specs = [
            entry["parsed"]["spec"]
            if entry["parsed"].get("version")
            else f"{entry['parsed']['name']}@latest"
            for entry in sources
        ]

        async def operation() -> None:
            await self._install_npm_batch(specs, scope)

        await self._with_progress("update", source_label, message, operation)

    async def _install_npm_batch(
        self, specs: list[str], scope: InstalledSourceScope
    ) -> None:
        install_root = self._get_npm_install_root(scope, False)
        self._ensure_npm_project(install_root)
        await self._run_npm_command(self._get_npm_install_args(specs, install_root))

    async def check_for_available_updates(self) -> list[PackageUpdate]:
        if offline_mode_enabled():
            return []

        global_settings = self.settingsManager.get_global_settings()
        project_settings = self.settingsManager.get_project_settings()
        all_packages: list[dict[str, Any]] = []
        for pkg in project_settings.get("packages") or []:
            all_packages.append({"pkg": pkg, "scope": "project"})
        for pkg in global_settings.get("packages") or []:
            all_packages.append({"pkg": pkg, "scope": "user"})

        package_sources = self._dedupe_packages(all_packages)
        checks: list[Callable[[], Awaitable[PackageUpdate | None]]] = []

        for entry in package_sources:
            if entry["scope"] == "temporary":
                continue

            async def check(entry: dict[str, Any] = entry) -> PackageUpdate | None:
                source = (
                    entry["pkg"]
                    if isinstance(entry["pkg"], str)
                    else entry["pkg"]["source"]
                )
                parsed = self._parse_source(source)
                if parsed["type"] == "local" or parsed.get("pinned"):
                    return None

                if parsed["type"] == "npm":
                    installed_path = self._get_npm_install_path(parsed, entry["scope"])
                    if not os.path.exists(installed_path):
                        return None
                    has_update = await self._npm_has_available_update(
                        parsed, installed_path
                    )
                    if not has_update:
                        return None
                    return {
                        "source": source,
                        "displayName": parsed["name"],
                        "type": "npm",
                        "scope": entry["scope"],
                    }

                installed_path = self._get_git_install_path(parsed, entry["scope"])
                if not os.path.exists(installed_path):
                    return None
                has_update = await self._git_has_available_update(installed_path)
                if not has_update:
                    return None
                return {
                    "source": source,
                    "displayName": f"{parsed['host']}/{parsed['path']}",
                    "type": "git",
                    "scope": entry["scope"],
                }

            checks.append(check)

        results = await self._run_with_concurrency(checks, UPDATE_CHECK_CONCURRENCY)
        return [result for result in results if result is not None]

    async def _resolve_package_sources(
        self,
        sources: list[dict[str, Any]],
        accumulator: ResourceAccumulator,
        on_missing: Callable[[str], Awaitable[MissingSourceAction]] | None = None,
    ) -> None:
        for item in sources:
            pkg = item["pkg"]
            scope = item["scope"]
            source_str = pkg if isinstance(pkg, str) else pkg["source"]
            filter = pkg if isinstance(pkg, dict) else None
            parsed = self._parse_source(source_str)
            metadata: PathMetadata = {
                "source": source_str,
                "scope": scope,
                "origin": "package",
            }

            if parsed["type"] == "local":
                base_dir = self._get_base_dir_for_scope(scope)
                self._resolve_local_extension_source(
                    parsed, accumulator, filter, metadata, base_dir
                )
                continue

            async def install_missing(
                parsed: ParsedSource = parsed,
                scope: Any = scope,
                source_str: str = source_str,
            ) -> bool:
                if offline_mode_enabled():
                    return False
                if on_missing is None:
                    await self._install_parsed_source(parsed, scope)
                    return True
                action = await on_missing(source_str)
                if action == "skip":
                    return False
                if action == "error":
                    raise RuntimeError(f"Missing source: {source_str}")
                await self._install_parsed_source(parsed, scope)
                return True

            if parsed["type"] == "npm":
                installed_path = self._get_npm_install_path(parsed, scope)
                needs_install = not os.path.exists(installed_path) or not (
                    await self._installed_npm_matches_configured_version(
                        parsed, installed_path
                    )
                )
                if needs_install:
                    installed = await install_missing()
                    if not installed:
                        continue
                    installed_path = self._get_npm_install_path(parsed, scope)
                metadata["baseDir"] = installed_path
                self._collect_package_resources(
                    installed_path,
                    accumulator,
                    cast("PackageFilter | None", filter),
                    metadata,
                )
                continue

            if parsed["type"] == "git":
                installed_path = self._get_git_install_path(parsed, scope)
                if not os.path.exists(installed_path):
                    installed = await install_missing()
                    if not installed:
                        continue
                elif (
                    scope == "temporary"
                    and not parsed.get("pinned")
                    and not offline_mode_enabled()
                ):
                    await self._refresh_temporary_git_source(parsed, source_str)
                metadata["baseDir"] = installed_path
                self._collect_package_resources(
                    installed_path,
                    accumulator,
                    cast("PackageFilter | None", filter),
                    metadata,
                )

    def _resolve_local_extension_source(
        self,
        source: LocalSource,
        accumulator: ResourceAccumulator,
        filter: PackageFilter | None,
        metadata: PathMetadata,
        base_dir: str,
    ) -> None:
        source_path = source.get("path")
        if source_path is None:
            return
        resolved = self._resolve_path_from_base(source_path, base_dir)
        if not os.path.exists(resolved):
            return

        try:
            if os.path.isfile(resolved):
                metadata["baseDir"] = os.path.dirname(resolved)
                self._add_resource(accumulator["extensions"], resolved, metadata, True)
                return
            if os.path.isdir(resolved):
                metadata["baseDir"] = resolved
                resources = self._collect_package_resources(
                    resolved, accumulator, filter, metadata
                )
                if not resources:
                    self._add_resource(
                        accumulator["extensions"], resolved, metadata, True
                    )
        except OSError:
            return

    async def _install_parsed_source(
        self, parsed: ParsedSource, scope: SourceScope
    ) -> None:
        if parsed["type"] == "npm":
            await self._install_npm(parsed, scope, scope == "temporary")
            return
        if parsed["type"] == "git":
            await self._install_git(parsed, scope)
            return

    def _get_package_source_string(self, pkg: Any) -> str:
        return pkg if isinstance(pkg, str) else pkg["source"]

    def _get_source_match_key_for_input(self, source: str) -> str:
        parsed = self._parse_source(source)
        if parsed["type"] == "npm":
            return f"npm:{parsed['name']}"
        if parsed["type"] == "git":
            return f"git:{parsed['host']}/{parsed['path']}"
        return f"local:{self._resolve_path(parsed['path'])}"

    def _get_source_match_key_for_settings(
        self, source: str, scope: SourceScope
    ) -> str:
        parsed = self._parse_source(source)
        if parsed["type"] == "npm":
            return f"npm:{parsed['name']}"
        if parsed["type"] == "git":
            return f"git:{parsed['host']}/{parsed['path']}"
        base_dir = self._get_base_dir_for_scope(scope)
        return f"local:{self._resolve_path_from_base(parsed['path'], base_dir)}"

    def _build_no_matching_package_message(
        self, source: str, configured_packages: list[Any]
    ) -> str:
        suggestion = self._find_suggested_configured_source(source, configured_packages)
        if not suggestion:
            return f"No matching package found for {source}"
        return f"No matching package found for {source}. Did you mean {suggestion}?"

    def _find_suggested_configured_source(
        self, source: str, configured_packages: list[Any]
    ) -> str | None:
        trimmed_source = source.strip()
        suggestions: set[str] = set()

        for pkg in configured_packages:
            source_str = self._get_package_source_string(pkg)
            parsed = self._parse_source(source_str)
            if parsed["type"] == "npm":
                if trimmed_source == parsed["name"] or trimmed_source == parsed["spec"]:
                    suggestions.add(source_str)
                continue
            if parsed["type"] == "git":
                shorthand = f"{parsed['host']}/{parsed['path']}"
                parsed_ref = parsed.get("ref")
                shorthand_with_ref = f"{shorthand}@{parsed_ref}" if parsed_ref else None
                if trimmed_source == shorthand or (
                    shorthand_with_ref and trimmed_source == shorthand_with_ref
                ):
                    suggestions.add(source_str)

        return next(iter(suggestions), None)

    def _package_sources_match(
        self, existing: Any, input_source: str, scope: SourceScope
    ) -> bool:
        left = self._get_source_match_key_for_settings(
            self._get_package_source_string(existing), scope
        )
        right = self._get_source_match_key_for_input(input_source)
        return left == right

    def _normalize_package_source_for_settings(
        self, source: str, scope: SourceScope
    ) -> str:
        parsed = self._parse_source(source)
        if parsed["type"] != "local":
            return source
        base_dir = self._get_base_dir_for_scope(scope)
        resolved = self._resolve_path(parsed["path"])
        rel = os.path.relpath(resolved, base_dir)
        return rel if rel and rel != os.curdir else "."

    def _parse_source(self, source: str) -> ParsedSource:
        if source.startswith("npm:"):
            spec = source[len("npm:") :].strip()
            parsed_spec = self._parse_npm_spec(spec)
            name = parsed_spec["name"]
            version = parsed_spec.get("version")
            npm_source: NpmSource = {
                "type": "npm",
                "spec": spec,
                "name": name,
                "version": version,
                "range": _get_npm_version_range(version),
                "pinned": _is_exact_npm_version(version),
            }
            return npm_source

        if is_local_path(source):
            return {"type": "local", "path": source}

        # Try parsing as git URL
        git_parsed = parse_git_url(source)
        if git_parsed:
            return git_parsed

        return {"type": "local", "path": source}

    async def _installed_npm_matches_configured_version(
        self, source: NpmSource, installed_path: str
    ) -> bool:
        installed_version = self._get_installed_npm_version(installed_path)
        if not installed_version:
            return False
        source_range = source.get("range")
        return _satisfies(installed_version, source_range) if source_range else True

    async def _npm_has_available_update(
        self, source: NpmSource, installed_path: str
    ) -> bool:
        if offline_mode_enabled():
            return False

        installed_version = self._get_installed_npm_version(installed_path)
        if not installed_version:
            return False

        try:
            target_version = await self._get_latest_npm_version(
                source["spec"] if source.get("version") else source["name"],
                source.get("range"),
            )
            return target_version != installed_version
        except Exception:  # noqa: BLE001 - mirrors the source's catch
            return False

    def _get_installed_npm_version(self, installed_path: str) -> str | None:
        package_json_path = os.path.join(installed_path, "package.json")
        if not os.path.exists(package_json_path):
            return None
        try:
            with open(package_json_path, encoding="utf-8") as handle:
                pkg = json.load(handle)
            version = pkg.get("version") if isinstance(pkg, dict) else None
            return version if isinstance(version, str) else None
        except OSError, ValueError:
            return None

    async def _get_latest_npm_version(
        self, package_spec: str, package_range: str | None = None
    ) -> str:
        npm_command = self._get_npm_command()
        stdout = await self._run_command_capture(
            npm_command["command"],
            [*npm_command["args"], "view", package_spec, "version", "--json"],
            {"cwd": self.cwd, "timeoutMs": NETWORK_TIMEOUT_MS},
        )
        raw = stdout.strip()
        if not raw:
            raise RuntimeError("Empty response from npm view")
        parsed = json.loads(raw)
        if isinstance(parsed, str):
            return parsed
        if isinstance(parsed, list):
            versions = [value for value in parsed if isinstance(value, str) and value]
            latest = (
                _max_satisfying(versions, package_range)
                if package_range
                else (min(versions, key=cmp_to_key(_rcompare)) if versions else None)
            )
            if latest:
                return latest
        raise RuntimeError("Unexpected response from npm view")

    async def _git_has_available_update(self, installed_path: str) -> bool:
        if offline_mode_enabled():
            return False

        try:
            local_head = await self._run_command_capture(
                "git",
                ["rev-parse", "HEAD"],
                {"cwd": installed_path, "timeoutMs": NETWORK_TIMEOUT_MS},
            )
            remote_head = await self._get_remote_git_head(installed_path)
            return local_head.strip() != remote_head.strip()
        except Exception:  # noqa: BLE001 - mirrors the source's catch
            return False

    async def _get_remote_git_head(self, installed_path: str) -> str:
        upstream_ref = await self._get_git_upstream_ref(installed_path)
        if upstream_ref:
            remote_head = await self._run_git_remote_command(
                installed_path, ["ls-remote", "origin", upstream_ref]
            )
            match = re.search(r"^([0-9a-f]{40})\s+", remote_head, re.MULTILINE)
            if match:
                return match.group(1)

        remote_head = await self._run_git_remote_command(
            installed_path, ["ls-remote", "origin", "HEAD"]
        )
        match = re.search(r"^([0-9a-f]{40})\s+HEAD$", remote_head, re.MULTILINE)
        if not match:
            raise RuntimeError("Failed to determine remote HEAD")
        return match.group(1)

    async def _get_local_git_update_target(self, installed_path: str) -> dict[str, Any]:
        try:
            upstream = await self._run_command_capture(
                "git",
                ["rev-parse", "--abbrev-ref", "@{upstream}"],
                {"cwd": installed_path, "timeoutMs": NETWORK_TIMEOUT_MS},
            )
            trimmed_upstream = upstream.strip()
            if not trimmed_upstream.startswith("origin/"):
                raise RuntimeError(f"Unsupported upstream remote: {trimmed_upstream}")
            branch = trimmed_upstream[len("origin/") :]
            if not branch:
                raise RuntimeError("Missing upstream branch name")
            head = await self._run_command_capture(
                "git",
                ["rev-parse", "@{upstream}"],
                {"cwd": installed_path, "timeoutMs": NETWORK_TIMEOUT_MS},
            )
            return {
                "ref": "@{upstream}",
                "head": head,
                "fetchArgs": [
                    "fetch",
                    "--prune",
                    "--no-tags",
                    "origin",
                    f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
                ],
            }
        except Exception:  # noqa: BLE001 - mirrors the source's catch
            with suppress(Exception):  # git 仓库没有远端 HEAD 时可忽略
                await self._run_command(
                    "git",
                    ["remote", "set-head", "origin", "-a"],
                    {"cwd": installed_path},
                )
            head = await self._run_command_capture(
                "git",
                ["rev-parse", "origin/HEAD"],
                {"cwd": installed_path, "timeoutMs": NETWORK_TIMEOUT_MS},
            )
            try:
                origin_head_ref = await self._run_command_capture(
                    "git",
                    ["symbolic-ref", "refs/remotes/origin/HEAD"],
                    {"cwd": installed_path, "timeoutMs": NETWORK_TIMEOUT_MS},
                )
            except Exception:  # noqa: BLE001 - `.catch(() => "")`
                origin_head_ref = ""
            branch = re.sub(r"^refs/remotes/origin/", "", origin_head_ref.strip())
            if branch:
                return {
                    "ref": "origin/HEAD",
                    "head": head,
                    "fetchArgs": [
                        "fetch",
                        "--prune",
                        "--no-tags",
                        "origin",
                        f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
                    ],
                }
            return {
                "ref": "origin/HEAD",
                "head": head,
                "fetchArgs": [
                    "fetch",
                    "--prune",
                    "--no-tags",
                    "origin",
                    "+HEAD:refs/remotes/origin/HEAD",
                ],
            }

    async def _get_git_upstream_ref(self, installed_path: str) -> str | None:
        try:
            upstream = await self._run_command_capture(
                "git",
                ["rev-parse", "--abbrev-ref", "@{upstream}"],
                {"cwd": installed_path, "timeoutMs": NETWORK_TIMEOUT_MS},
            )
            trimmed = upstream.strip()
            if not trimmed.startswith("origin/"):
                return None
            branch = trimmed[len("origin/") :]
            return f"refs/heads/{branch}" if branch else None
        except Exception:  # noqa: BLE001 - mirrors the source's catch
            return None

    async def _run_git_remote_command(
        self, installed_path: str, args: list[str]
    ) -> str:
        return await self._run_command_capture(
            "git",
            args,
            {
                "cwd": installed_path,
                "timeoutMs": NETWORK_TIMEOUT_MS,
                "env": {
                    "GIT_TERMINAL_PROMPT": "0",
                },
            },
        )

    async def _run_with_concurrency(
        self, tasks: list[Callable[[], Awaitable[Any]]], limit: int
    ) -> list[Any]:
        if not tasks:
            return []

        results: list[Any] = [None] * len(tasks)
        next_index = 0
        worker_count = max(1, min(limit, len(tasks)))

        async def worker() -> None:
            nonlocal next_index
            while True:
                index = next_index
                next_index += 1
                if index >= len(tasks):
                    return
                results[index] = await tasks[index]()

        await asyncio.gather(*[worker() for _ in range(worker_count)])
        return results

    def _get_package_identity(
        self, source: str, scope: SourceScope | None = None
    ) -> str:
        """Get a unique identity for a package, ignoring version/ref.

        Used to detect when the same package is in both global and project settings.
        For git packages, uses normalized host/path to ensure SSH and HTTPS URLs
        for the same repository are treated as identical.
        """
        parsed = self._parse_source(source)
        if parsed["type"] == "npm":
            return f"npm:{parsed['name']}"
        if parsed["type"] == "git":
            # Use host/path for identity to normalize SSH and HTTPS
            return f"git:{parsed['host']}/{parsed['path']}"
        if scope:
            base_dir = self._get_base_dir_for_scope(scope)
            return f"local:{self._resolve_path_from_base(parsed['path'], base_dir)}"
        return f"local:{self._resolve_path(parsed['path'])}"

    def _dedupe_packages(self, packages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Dedupe packages: if same identity appears in both global and project, project wins."""
        seen: dict[str, dict[str, Any]] = {}

        for entry in packages:
            source_str = (
                entry["pkg"]
                if isinstance(entry["pkg"], str)
                else entry["pkg"]["source"]
            )
            identity = self._get_package_identity(source_str, entry["scope"])

            existing = seen.get(identity)
            if existing is None:
                seen[identity] = entry
            elif existing["scope"] == "project" and entry["scope"] == "user":
                project_pkg = existing["pkg"]
                user_pkg = entry["pkg"]
                if (
                    isinstance(project_pkg, dict)
                    and project_pkg.get("autoload") is False
                ):
                    merged = (
                        dict(user_pkg)
                        if isinstance(user_pkg, dict)
                        else {"source": user_pkg}
                    )
                    for key in ("extensions", "skills", "prompts", "themes"):
                        if key in project_pkg:
                            merged[key] = project_pkg[key]
                    seen[identity] = {"pkg": merged, "scope": "user"}
                # Otherwise project wins and stays in place.
            elif entry["scope"] == "project" and existing["scope"] == "user":
                project_pkg = entry["pkg"]
                if (
                    isinstance(project_pkg, dict)
                    and project_pkg.get("autoload") is False
                ):
                    user_pkg = existing["pkg"]
                    merged = (
                        dict(user_pkg)
                        if isinstance(user_pkg, dict)
                        else {"source": user_pkg}
                    )
                    for key in ("extensions", "skills", "prompts", "themes"):
                        if key in project_pkg:
                            merged[key] = project_pkg[key]
                    seen[identity] = {"pkg": merged, "scope": "user"}
                else:
                    # Project wins over user
                    seen[identity] = entry
            # If existing is project and new is global, keep existing (project)
            # If both are same scope, keep first one

        return list(seen.values())

    def _parse_npm_spec(self, spec: str) -> dict[str, str]:
        match = re.match(r"^(@?[^@]+(?:\/[^@]+)?)(?:@(.+))?$", spec)
        if match is None:
            return {"name": spec}
        name = match.group(1) or spec
        version = match.group(2)
        result = {"name": name}
        if version:
            result["version"] = version
        return result

    def _assert_project_trusted_for_scope(self, scope: SourceScope) -> None:
        if scope == "project" and not self.settingsManager.is_project_trusted():
            raise RuntimeError(
                "Project is not trusted; refusing to access project package storage"
            )

    def _get_npm_command(self) -> dict[str, Any]:
        configured_command = self.settingsManager.get_npm_command()
        if not configured_command:
            return {"command": "npm", "args": []}
        command = configured_command[0]
        args = list(configured_command[1:])
        if not command:
            raise RuntimeError(
                "Invalid npmCommand: first array entry must be a non-empty command"
            )
        return {"command": command, "args": args}

    async def _run_npm_command(
        self, args: list[str], options: dict[str, Any] | None = None
    ) -> None:
        npm_command = self._get_npm_command()
        await self._run_command(
            npm_command["command"], [*npm_command["args"], *args], options
        )

    def _get_git_dependency_install_args(self) -> list[str]:
        configured_command = self.settingsManager.get_npm_command()
        if configured_command:
            return ["install"]
        return ["install", "--omit=dev"]

    def _run_npm_command_sync(self, args: list[str]) -> str:
        npm_command = self._get_npm_command()
        return self._run_command_sync(
            npm_command["command"], [*npm_command["args"], *args]
        )

    def _get_npm_install_args(self, specs: list[str], install_root: str) -> list[str]:
        package_manager_name = get_package_manager_name(self._get_npm_command())
        # Extension packages run inside seed and resolve seed APIs through loader aliases/virtual modules.
        # Disable peer dependency resolution for managed installs (npm's --legacy-peer-deps, and
        # equivalent bun/pnpm settings) so package managers do not install or solve host-provided
        # seed peers. Stale auto-installed seed peers can otherwise block updates.
        if package_manager_name == "bun":
            return ["install", *specs, "--cwd", install_root, "--omit=peer"]
        if package_manager_name == "pnpm":
            return [
                "install",
                *specs,
                "--prefix",
                install_root,
                "--config.auto-install-peers=false",
                "--config.strict-peer-dependencies=false",
                "--config.strict-dep-builds=false",
            ]
        return ["install", *specs, "--prefix", install_root, "--legacy-peer-deps"]

    async def _install_npm(
        self, source: NpmSource, scope: SourceScope, temporary: bool
    ) -> None:
        install_root = self._get_npm_install_root(scope, temporary)
        self._ensure_npm_project(install_root)
        await self._run_npm_command(
            self._get_npm_install_args([source["spec"]], install_root)
        )

    async def _uninstall_npm(self, source: NpmSource, scope: SourceScope) -> None:
        install_root = self._get_npm_install_root(scope, False)
        if not os.path.exists(install_root):
            return
        if get_package_manager_name(self._get_npm_command()) == "bun":
            await self._run_npm_command(
                ["uninstall", source["name"], "--cwd", install_root]
            )
            return
        await self._run_npm_command(
            ["uninstall", source["name"], "--prefix", install_root]
        )

    async def _install_git(self, source: GitSource, scope: SourceScope) -> None:
        target_dir = self._get_git_install_path(source, scope)
        if os.path.exists(target_dir):
            source_ref = source.get("ref")
            if source_ref:
                await self._ensure_git_ref(
                    target_dir, ["fetch", "origin", source_ref], "FETCH_HEAD"
                )
                return
            target = await self._get_local_git_update_target(target_dir)
            await self._ensure_git_ref(target_dir, target["fetchArgs"], target["ref"])
            return
        git_root = self._get_git_install_root(scope)
        if git_root:
            self._ensure_git_ignore(git_root)
        os.makedirs(os.path.dirname(target_dir), exist_ok=True)

        await self._run_command("git", ["clone", source["repo"], target_dir])
        source_ref = source.get("ref")
        if source_ref:
            await self._run_command(
                "git", ["checkout", source_ref], {"cwd": target_dir}
            )
        package_json_path = os.path.join(target_dir, "package.json")
        if os.path.exists(package_json_path):
            await self._run_npm_command(
                self._get_git_dependency_install_args(), {"cwd": target_dir}
            )

    async def _update_git(self, source: GitSource, scope: SourceScope) -> None:
        target_dir = self._get_git_install_path(source, scope)
        if not os.path.exists(target_dir):
            await self._install_git(source, scope)
            return

        source_ref = source.get("ref")
        if source_ref:
            await self._ensure_git_ref(
                target_dir, ["fetch", "origin", source_ref], "FETCH_HEAD"
            )
            return

        target = await self._get_local_git_update_target(target_dir)
        await self._ensure_git_ref(target_dir, target["fetchArgs"], target["ref"])

    async def _ensure_git_ref(
        self, target_dir: str, fetch_args: list[str], ref: str
    ) -> None:
        # Fetch only the ref we will reset to, avoiding unrelated branch/tag noise.
        await self._run_command("git", fetch_args, {"cwd": target_dir})

        local_head = await self._run_command_capture(
            "git",
            ["rev-parse", "HEAD"],
            {"cwd": target_dir, "timeoutMs": NETWORK_TIMEOUT_MS},
        )
        commit_ref = f"{ref}^{{commit}}"
        target_head = await self._run_command_capture(
            "git",
            ["rev-parse", commit_ref],
            {"cwd": target_dir, "timeoutMs": NETWORK_TIMEOUT_MS},
        )
        if local_head.strip() == target_head.strip():
            return

        await self._run_command(
            "git", ["reset", "--hard", commit_ref], {"cwd": target_dir}
        )

        # Clean untracked files (extensions should be pristine)
        await self._run_command("git", ["clean", "-fdx"], {"cwd": target_dir})

        package_json_path = os.path.join(target_dir, "package.json")
        if os.path.exists(package_json_path):
            await self._run_npm_command(
                self._get_git_dependency_install_args(), {"cwd": target_dir}
            )

    async def _refresh_temporary_git_source(
        self, source: GitSource, source_str: str
    ) -> None:
        if offline_mode_enabled():
            return
        try:

            async def operation() -> None:
                await self._update_git(source, "temporary")

            await self._with_progress(
                "pull", source_str, f"Refreshing {source_str}...", operation
            )
        except Exception:  # noqa: BLE001, S110 - keep cached temporary checkout if refresh fails
            # Keep cached temporary checkout if refresh fails.
            pass

    async def _remove_git(self, source: GitSource, scope: SourceScope) -> None:
        target_dir = self._get_git_install_path(source, scope)
        if not os.path.exists(target_dir):
            return
        shutil.rmtree(target_dir, ignore_errors=True)
        self._prune_empty_git_parents(target_dir, self._get_git_install_root(scope))

    def _prune_empty_git_parents(
        self, target_dir: str, install_root: str | None
    ) -> None:
        if not install_root:
            return
        resolved_root = os.path.abspath(install_root)
        current = os.path.dirname(target_dir)
        while current.startswith(resolved_root) and current != resolved_root:
            if not os.path.exists(current):
                current = os.path.dirname(current)
                continue
            entries = os.listdir(current)
            if entries:
                break
            try:
                shutil.rmtree(current, ignore_errors=False)
            except OSError:
                break
            current = os.path.dirname(current)

    def _ensure_npm_project(self, install_root: str) -> None:
        if not os.path.exists(install_root):
            os.makedirs(install_root, exist_ok=True)
        mark_path_ignored_by_cloud_sync(install_root)
        self._ensure_git_ignore(install_root)
        package_json_path = os.path.join(install_root, "package.json")
        if not os.path.exists(package_json_path):
            pkg_json = {"name": "seed-extensions", "private": True}
            with open(package_json_path, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(pkg_json, indent=2, ensure_ascii=False))

    def _ensure_git_ignore(self, dir: str) -> None:
        if not os.path.exists(dir):
            os.makedirs(dir, exist_ok=True)
        ignore_path = os.path.join(dir, ".gitignore")
        if not os.path.exists(ignore_path):
            with open(ignore_path, "w", encoding="utf-8") as handle:
                handle.write("*\n!.gitignore\n")

    def _get_npm_install_root(self, scope: SourceScope, temporary: bool) -> str:
        if temporary:
            return self._get_temporary_dir("npm")
        if scope == "project":
            self._assert_project_trusted_for_scope(scope)
            return os.path.join(self.cwd, CONFIG_DIR_NAME, "npm")
        return os.path.join(self.agent_dir, "npm")

    def _get_global_npm_root(self) -> str:
        npm_command = self._get_npm_command()
        command_key = "\0".join([npm_command["command"], *npm_command["args"]])
        if self.globalNpmRoot and self.globalNpmRootCommandKey == command_key:
            return self.globalNpmRoot
        if get_package_manager_name(self._get_npm_command()) == "bun":
            bin_dir = self._run_npm_command_sync(["pm", "bin", "-g"]).strip()
            self.globalNpmRoot = os.path.join(
                os.path.dirname(bin_dir), "install", "global", "node_modules"
            )
        else:
            self.globalNpmRoot = self._run_npm_command_sync(["root", "-g"]).strip()
        self.globalNpmRootCommandKey = command_key
        return self.globalNpmRoot

    def _get_pnpm_global_package_path(self, package_name: str) -> str | None:
        if get_package_manager_name(self._get_npm_command()) != "pnpm":
            return None

        output = self._run_npm_command_sync(["list", "-g", "--depth", "0", "--json"])
        entries = json.loads(output)
        for entry in entries if isinstance(entries, list) else []:
            dependencies = (
                entry.get("dependencies") if isinstance(entry, dict) else None
            )
            path = (
                dependencies.get(package_name, {}).get("path")
                if isinstance(dependencies, dict)
                else None
            )
            if path:
                return path
        return None

    def _get_managed_npm_install_path(
        self, source: NpmSource, scope: SourceScope
    ) -> str:
        if scope == "temporary":
            return os.path.join(
                self._get_temporary_dir("npm"), "node_modules", source["name"]
            )
        if scope == "project":
            self._assert_project_trusted_for_scope(scope)
            return os.path.join(
                self.cwd, CONFIG_DIR_NAME, "npm", "node_modules", source["name"]
            )
        return os.path.join(self.agent_dir, "npm", "node_modules", source["name"])

    def _get_legacy_global_npm_install_path(self, source: NpmSource) -> str | None:
        try:
            return self._get_pnpm_global_package_path(source["name"]) or os.path.join(
                self._get_global_npm_root(), source["name"]
            )
        except Exception:  # noqa: BLE001 - mirrors the source's catch
            return None

    def _get_npm_install_path(self, source: NpmSource, scope: SourceScope) -> str:
        managed_path = self._get_managed_npm_install_path(source, scope)
        if scope != "user" or os.path.exists(managed_path):
            return managed_path
        legacy_path = self._get_legacy_global_npm_install_path(source)
        return (
            legacy_path if legacy_path and os.path.exists(legacy_path) else managed_path
        )

    def _get_git_install_path(self, source: GitSource, scope: SourceScope) -> str:
        if scope == "temporary":
            return self._get_temporary_dir(f"git-{source['host']}", source["path"])
        install_root = self._get_git_install_root(scope)
        if not install_root:
            raise RuntimeError("Missing git install root")
        return self._resolve_managed_path(install_root, source["host"], source["path"])

    def _get_git_install_root(self, scope: SourceScope) -> str | None:
        if scope == "temporary":
            return None
        if scope == "project":
            self._assert_project_trusted_for_scope(scope)
            return os.path.join(self.cwd, CONFIG_DIR_NAME, "git")
        return os.path.join(self.agent_dir, "git")

    def _get_temporary_dir(self, prefix: str, suffix: str | None = None) -> str:
        root = self._resolve_managed_path(
            get_extension_temp_folder(self.agent_dir), prefix
        )
        hash = hashlib.sha256(f"{prefix}-{suffix or ''}".encode()).hexdigest()[:8]
        return self._resolve_managed_path(root, hash, suffix or "")

    def _resolve_managed_path(self, root: str, *parts: str) -> str:
        resolved_root = os.path.abspath(root)
        resolved_path = os.path.abspath(os.path.join(resolved_root, *parts))
        if resolved_path != resolved_root and not resolved_path.startswith(
            f"{resolved_root}{os.sep}"
        ):
            raise RuntimeError(
                f"Refusing to use path outside package install root: {resolved_path}"
            )
        return resolved_path

    def _get_base_dir_for_scope(self, scope: SourceScope) -> str:
        if scope == "project":
            self._assert_project_trusted_for_scope(scope)
            return os.path.join(self.cwd, CONFIG_DIR_NAME)
        if scope == "user":
            return self.agent_dir
        return self.cwd

    def _resolve_path(self, input: str) -> str:
        return resolve_path(input, self.cwd, {"homeDir": get_home_dir(), "trim": True})

    def _resolve_path_from_base(self, input: str, base_dir: str) -> str:
        return resolve_path(input, base_dir, {"homeDir": get_home_dir(), "trim": True})

    def _collect_package_resources(
        self,
        package_root: str,
        accumulator: ResourceAccumulator,
        filter: PackageFilter | None,
        metadata: PathMetadata,
    ) -> bool:
        if filter is not None:
            for resource_type in RESOURCE_TYPES:
                patterns = filter.get(resource_type)
                target = self._get_target_map(accumulator, resource_type)
                if patterns is not None:
                    self._apply_package_filter(
                        package_root, patterns, resource_type, target, metadata
                    )
                else:
                    self._collect_default_resources(
                        package_root, resource_type, target, metadata
                    )
            return True

        manifest = self._read_seed_manifest(package_root)
        if manifest is not None:
            for resource_type in RESOURCE_TYPES:
                entries = manifest.get(resource_type)
                self._add_manifest_entries(
                    entries,
                    package_root,
                    resource_type,
                    self._get_target_map(accumulator, resource_type),
                    metadata,
                )
            return True

        has_any_dir = False
        for resource_type in RESOURCE_TYPES:
            dir = os.path.join(package_root, resource_type)
            if os.path.exists(dir):
                # Collect all files from the directory (all enabled by default)
                files = collect_resource_files(dir, resource_type)
                for file in files:
                    self._add_resource(
                        self._get_target_map(accumulator, resource_type),
                        file,
                        metadata,
                        True,
                    )
                has_any_dir = True
        return has_any_dir

    def _collect_default_resources(
        self,
        package_root: str,
        resource_type: ResourceType,
        target: dict[str, dict[str, Any]],
        metadata: PathMetadata,
    ) -> None:
        manifest = self._read_seed_manifest(package_root)
        entries = manifest.get(resource_type) if manifest is not None else None
        if entries:
            self._add_manifest_entries(
                entries, package_root, resource_type, target, metadata
            )
            return
        dir = os.path.join(package_root, resource_type)
        if os.path.exists(dir):
            # Collect all files from the directory (all enabled by default)
            files = collect_resource_files(dir, resource_type)
            for file in files:
                self._add_resource(target, file, metadata, True)

    def _apply_package_filter(
        self,
        package_root: str,
        user_patterns: list[str],
        resource_type: ResourceType,
        target: dict[str, dict[str, Any]],
        metadata: PathMetadata,
    ) -> None:
        collected = self._collect_manifest_files(package_root, resource_type)
        all_files = collected["allFiles"]

        if not user_patterns:
            # Empty array explicitly disables all resources of this type
            for file in all_files:
                self._add_resource(target, file, metadata, False)
            return

        # Apply user patterns
        enabled_by_user = apply_patterns(all_files, user_patterns, package_root)

        for file in all_files:
            enabled = file in enabled_by_user
            self._add_resource(target, file, metadata, enabled)

    def _collect_manifest_files(
        self, package_root: str, resource_type: ResourceType
    ) -> dict[str, Any]:
        """Collect all files from a package for a resource type, applying manifest patterns.

        Returns ``{"allFiles": [...], "enabledByManifest": set()}`` where
        ``enabledByManifest`` is the set of files that pass the manifest's own patterns.
        """
        manifest = self._read_seed_manifest(package_root)
        entries = manifest.get(resource_type) if manifest is not None else None
        if entries:
            all_files = self._collect_files_from_manifest_entries(
                entries, package_root, resource_type
            )
            manifest_patterns = [
                entry for entry in entries if _is_override_pattern(entry)
            ]
            enabled_by_manifest = (
                apply_patterns(all_files, manifest_patterns, package_root)
                if manifest_patterns
                else set(all_files)
            )
            return {
                "allFiles": list(enabled_by_manifest),
                "enabledByManifest": enabled_by_manifest,
            }

        convention_dir = os.path.join(package_root, resource_type)
        if not os.path.exists(convention_dir):
            return {"allFiles": [], "enabledByManifest": set()}
        all_files = collect_resource_files(convention_dir, resource_type)
        return {"allFiles": all_files, "enabledByManifest": set(all_files)}

    def _read_seed_manifest(self, package_root: str) -> SeedManifest | None:
        package_json_path = os.path.join(package_root, "package.json")
        if not os.path.exists(package_json_path):
            return None

        try:
            with open(package_json_path, encoding="utf-8") as handle:
                pkg = json.load(handle)
            manifest = pkg.get("seed") if isinstance(pkg, dict) else None
            return manifest if isinstance(manifest, dict) else None
        except OSError, ValueError:
            return None

    def _add_manifest_entries(
        self,
        entries: list[str] | None,
        root: str,
        resource_type: ResourceType,
        target: dict[str, dict[str, Any]],
        metadata: PathMetadata,
    ) -> None:
        if not entries:
            return

        all_files = self._collect_files_from_manifest_entries(
            entries, root, resource_type
        )
        patterns = [entry for entry in entries if _is_override_pattern(entry)]
        enabled_paths = apply_patterns(all_files, patterns, root)

        for file in all_files:
            if file in enabled_paths:
                self._add_resource(target, file, metadata, True)

    def _collect_files_from_manifest_entries(
        self, entries: list[str], root: str, resource_type: ResourceType
    ) -> list[str]:
        source_entries = [entry for entry in entries if not _is_override_pattern(entry)]
        resolved: list[str] = []
        for entry in source_entries:
            if not _has_glob_pattern(entry):
                resolved.append(os.path.abspath(os.path.join(root, entry)))
                continue
            matches = glob_module.glob(entry, root_dir=root, recursive=True)
            resolved.extend(
                os.path.abspath(os.path.join(root, match)) for match in matches
            )
        files = self._collect_files_from_paths(resolved, resource_type)
        if resource_type == "extensions":
            # Package manifests published for the TypeScript agent list .ts/.js entries; this port only runs .py.
            return [file for file in files if file.endswith(".py")]
        return files

    def _resolve_local_entries(
        self,
        entries: list[str],
        resource_type: ResourceType,
        target: dict[str, dict[str, Any]],
        metadata: PathMetadata,
        base_dir: str,
    ) -> None:
        if not entries:
            return

        # Collect all files from plain entries (non-pattern entries)
        split = _split_patterns(entries)
        plain = split["plain"]
        patterns = split["patterns"]
        resolved_plain = [
            self._resolve_path_from_base(entry, base_dir) for entry in plain
        ]
        all_files = self._collect_files_from_paths(resolved_plain, resource_type)

        # Determine which files are enabled based on patterns
        enabled_paths = apply_patterns(all_files, patterns, base_dir)

        # Add all files with their enabled state
        for file in all_files:
            self._add_resource(target, file, metadata, file in enabled_paths)

    def _add_auto_discovered_resources(
        self,
        accumulator: ResourceAccumulator,
        global_settings: Settings,
        project_settings: Settings,
        global_base_dir: str,
        project_base_dir: str,
    ) -> None:
        user_metadata: PathMetadata = {
            "source": "auto",
            "scope": "user",
            "origin": "top-level",
            "baseDir": global_base_dir,
        }
        project_metadata: PathMetadata = {
            "source": "auto",
            "scope": "project",
            "origin": "top-level",
            "baseDir": project_base_dir,
        }

        user_overrides = {
            "extensions": global_settings.get("extensions") or [],
            "skills": global_settings.get("skills") or [],
            "prompts": global_settings.get("prompts") or [],
            "themes": global_settings.get("themes") or [],
        }
        project_overrides = {
            "extensions": project_settings.get("extensions") or [],
            "skills": project_settings.get("skills") or [],
            "prompts": project_settings.get("prompts") or [],
            "themes": project_settings.get("themes") or [],
        }

        user_dirs = {
            "extensions": os.path.join(global_base_dir, "extensions"),
            "skills": os.path.join(global_base_dir, "skills"),
            "prompts": os.path.join(global_base_dir, "prompts"),
            "themes": os.path.join(global_base_dir, "themes"),
        }
        project_dirs = {
            "extensions": os.path.join(project_base_dir, "extensions"),
            "skills": os.path.join(project_base_dir, "skills"),
            "prompts": os.path.join(project_base_dir, "prompts"),
            "themes": os.path.join(project_base_dir, "themes"),
        }
        user_agents_skills_dir = os.path.join(get_home_dir(), ".agents", "skills")
        project_trusted = self.settingsManager.is_project_trusted()
        project_agents_skill_dirs = (
            [
                dir
                for dir in collect_ancestor_agents_skill_dirs(self.cwd)
                if os.path.abspath(dir) != os.path.abspath(user_agents_skills_dir)
            ]
            if project_trusted
            else []
        )

        def add_resources(
            resource_type: ResourceType,
            paths: list[str],
            metadata: PathMetadata,
            overrides: list[str],
            base_dir: str,
        ) -> None:
            target = self._get_target_map(accumulator, resource_type)
            for path in paths:
                enabled = is_enabled_by_overrides(path, overrides, base_dir)
                self._add_resource(target, path, metadata, enabled)

        if project_trusted:
            # Project extensions from .seed/
            add_resources(
                "extensions",
                collect_auto_extension_entries(project_dirs["extensions"]),
                project_metadata,
                project_overrides["extensions"],
                project_base_dir,
            )

            # Project skills from .seed/
            add_resources(
                "skills",
                collect_auto_skill_entries(project_dirs["skills"], "seed"),
                project_metadata,
                project_overrides["skills"],
                project_base_dir,
            )

        # Project skills from .agents/ (each with its own baseDir)
        for agents_skills_dir in project_agents_skill_dirs:
            agents_base_dir = os.path.dirname(
                agents_skills_dir
            )  # the .agents directory
            agents_metadata: PathMetadata = {
                **project_metadata,
                "baseDir": agents_base_dir,
            }
            add_resources(
                "skills",
                collect_auto_skill_entries(agents_skills_dir, "agents"),
                agents_metadata,
                project_overrides["skills"],
                agents_base_dir,
            )

        if project_trusted:
            add_resources(
                "prompts",
                collect_auto_prompt_entries(project_dirs["prompts"]),
                project_metadata,
                project_overrides["prompts"],
                project_base_dir,
            )
            add_resources(
                "themes",
                collect_auto_theme_entries(project_dirs["themes"]),
                project_metadata,
                project_overrides["themes"],
                project_base_dir,
            )

        # User extensions from ~/.seed/agent/
        add_resources(
            "extensions",
            collect_auto_extension_entries(user_dirs["extensions"]),
            user_metadata,
            user_overrides["extensions"],
            global_base_dir,
        )

        # User skills from ~/.seed/agent/
        add_resources(
            "skills",
            collect_auto_skill_entries(user_dirs["skills"], "seed"),
            user_metadata,
            user_overrides["skills"],
            global_base_dir,
        )

        # User skills from ~/.agents/ (with its own baseDir)
        user_agents_base_dir = os.path.dirname(user_agents_skills_dir)
        user_agents_metadata: PathMetadata = {
            **user_metadata,
            "baseDir": user_agents_base_dir,
        }
        add_resources(
            "skills",
            collect_auto_skill_entries(user_agents_skills_dir, "agents"),
            user_agents_metadata,
            user_overrides["skills"],
            user_agents_base_dir,
        )

        add_resources(
            "prompts",
            collect_auto_prompt_entries(user_dirs["prompts"]),
            user_metadata,
            user_overrides["prompts"],
            global_base_dir,
        )
        add_resources(
            "themes",
            collect_auto_theme_entries(user_dirs["themes"]),
            user_metadata,
            user_overrides["themes"],
            global_base_dir,
        )

    def _collect_files_from_paths(
        self, paths: list[str], resource_type: ResourceType
    ) -> list[str]:
        files: list[str] = []
        for path in paths:
            if not os.path.exists(path):
                continue

            try:
                if os.path.isfile(path):
                    files.append(path)
                elif os.path.isdir(path):
                    files.extend(collect_resource_files(path, resource_type))
            except OSError:
                # Ignore errors
                pass
        return files

    def _get_target_map(
        self, accumulator: ResourceAccumulator, resource_type: ResourceType
    ) -> dict[str, dict[str, Any]]:
        if resource_type == "extensions":
            return accumulator["extensions"]
        if resource_type == "skills":
            return accumulator["skills"]
        if resource_type == "prompts":
            return accumulator["prompts"]
        if resource_type == "themes":
            return accumulator["themes"]
        raise RuntimeError(f"Unknown resource type: {resource_type}")

    def _add_resource(
        self,
        map: dict[str, dict[str, Any]],
        path: str,
        metadata: PathMetadata,
        enabled: bool,
    ) -> None:
        if not path:
            return
        if path not in map:
            map[path] = {"metadata": metadata, "enabled": enabled}

    def _create_accumulator(self) -> ResourceAccumulator:
        return {
            "extensions": {},
            "skills": {},
            "prompts": {},
            "themes": {},
        }

    def _to_resolved_paths(self, accumulator: ResourceAccumulator) -> ResolvedPaths:
        def map_to_resolved(
            entries: dict[str, dict[str, Any]],
        ) -> list[ResolvedResource]:
            resolved: list[ResolvedResource] = [
                {
                    "path": path,
                    "enabled": value["enabled"],
                    "metadata": value["metadata"],
                }
                for path, value in entries.items()
            ]
            resolved.sort(key=lambda entry: resource_precedence_rank(entry["metadata"]))

            seen: set[str] = set()
            unique: list[ResolvedResource] = []
            for entry in resolved:
                canonical_path = canonicalize_path(entry["path"])
                if canonical_path in seen:
                    continue
                seen.add(canonical_path)
                unique.append(entry)
            return unique

        return {
            "extensions": map_to_resolved(accumulator["extensions"]),
            "skills": map_to_resolved(accumulator["skills"]),
            "prompts": map_to_resolved(accumulator["prompts"]),
            "themes": map_to_resolved(accumulator["themes"]),
        }

    # -- process helpers ------------------------------------------------------

    async def _run_command_capture(
        self,
        command: str,
        args: list[str],
        options: dict[str, Any] | None = None,
    ) -> str:
        options = options or {}
        env = get_env()
        if options.get("env"):
            env = {**env, **options["env"]}
        process = await asyncio.create_subprocess_exec(
            command,
            *args,
            cwd=options.get("cwd"),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        timeout_ms = options.get("timeoutMs")
        try:
            if isinstance(timeout_ms, (int, float)) and timeout_ms:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    process.communicate(), timeout_ms / 1000
                )
            else:
                stdout_bytes, stderr_bytes = await process.communicate()
        except TimeoutError:
            process.kill()
            await process.wait()
            raise RuntimeError(
                f"{command} {' '.join(args)} timed out after {timeout_ms}ms"
            ) from None

        stdout = (stdout_bytes or b"").decode("utf-8", "replace")
        stderr = (stderr_bytes or b"").decode("utf-8", "replace")
        if process.returncode == 0:
            return stdout.strip()
        exit_status = (
            f"code {process.returncode}"
            if process.returncode is not None
            else "signal unknown"
        )
        raise RuntimeError(
            f"{command} {' '.join(args)} failed with {exit_status}: {stderr or stdout}"
        )

    async def _run_command(
        self, command: str, args: list[str], options: dict[str, Any] | None = None
    ) -> None:
        options = options or {}
        env = get_env()
        # Like `stdio: is_stdout_taken_over() ? ["ignore", 2, 2] : "inherit"`.
        target = 2 if is_stdout_taken_over() else None
        process = await asyncio.create_subprocess_exec(
            command,
            *args,
            cwd=options.get("cwd"),
            env=env,
            stdin=asyncio.subprocess.DEVNULL if target else None,
            stdout=target,
            stderr=target,
        )
        code = await process.wait()
        if code == 0:
            return
        raise RuntimeError(f"{command} {' '.join(args)} failed with code {code}")

    def _run_command_sync(self, command: str, args: list[str]) -> str:
        result = spawn_process_sync(
            command,
            args,
            {
                "stdio": ["ignore", "pipe", "pipe"],
                "encoding": "utf-8",
                "env": get_env(),
            },
        )
        if result.get("error") or result.get("status") != 0:
            error_message = str(
                result.get("error")
                or result.get("stderr")
                or result.get("stdout")
                or ""
            )
            raise RuntimeError(
                f"Failed to run {command} {' '.join(args)}: {error_message}"
            )
        return str(result.get("stdout") or result.get("stderr") or "").strip()
