"""资源加载、插件资源与 prompt 模板。"""

import os
import re
import shutil
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal, Protocol, Required, TypedDict, cast

from coding_agent.app_config import CONFIG_DIR_NAME, get_agent_dir
from coding_agent.core.extensions.loader import (
    clear_extension_cache,
    create_extension_runtime,
    load_extension_from_factory,
    load_extensions_cached,
)
from coding_agent.core.extensions.types import (
    Extension,
    ExtensionFactory,
    ExtensionRuntime,
    LoadExtensionsResult,
)
from coding_agent.core.package_manager import (
    DefaultPackageManager,
    MissingSourceAction,
    PathMetadata,
    ResolvedResource,
    collect_ancestor_agents_skill_dirs,
)
from coding_agent.theme import Theme, load_theme_from_path
from coding_agent.utils.paths import (
    canonicalize_path,
    is_local_path,
    resolve_path,
    to_posix_path,
)
from coding_agent.utils.serialization import parse_frontmatter
from coding_agent.utils.text import chalk

from .prompting import MAX_NAME_LENGTH, Skill, load_skills
from .runtime import EventBus, ResourceDiagnostic, create_event_bus
from .runtime import ResourceCollision as ResourceCollision
from .settings import SettingsManager
from .workspace import (
    SourceInfo,
    create_source_info,
    create_synthetic_source_info,
)


class ContextFileEntry(TypedDict):
    path: str
    content: str


class ResourceExtensionPaths(TypedDict, total=False):
    skillPaths: list[dict[str, Any]]  # {"path": str, "metadata": PathMetadata}
    promptPaths: list[dict[str, Any]]
    themePaths: list[dict[str, Any]]


class ResourceLoaderReloadOptions(TypedDict, total=False):
    resolveProjectTrust: Callable[[dict[str, Any]], Any]  # maybe async


class ResourceLoader(Protocol):
    def get_extensions(self) -> LoadExtensionsResult: ...

    def get_skills(self) -> dict[str, Any]: ...

    def get_prompts(self) -> dict[str, Any]: ...

    def get_themes(self) -> dict[str, Any]: ...

    def get_agents_files(self) -> dict[str, Any]: ...

    def get_system_prompt(self) -> str | None: ...

    def get_append_system_prompt(self) -> list[str]: ...

    def extend_resources(self, paths: ResourceExtensionPaths) -> None: ...

    async def reload(
        self, options: ResourceLoaderReloadOptions | None = None
    ) -> None: ...


class DefaultResourceLoaderOptions(TypedDict, total=False):
    cwd: str
    agentDir: str
    settingsManager: SettingsManager
    eventBus: EventBus
    additionalExtensionPaths: list[str] | None
    additionalSkillPaths: list[str] | None
    additionalPromptTemplatePaths: list[str] | None
    additionalThemePaths: list[str] | None
    extensionFactories: list[ExtensionFactory] | None
    noExtensions: bool | None
    noSkills: bool | None
    noPromptTemplates: bool | None
    noThemes: bool | None
    noContextFiles: bool | None
    systemPrompt: str | None
    appendSystemPrompt: list[str] | None
    extensionsOverride: Callable[[LoadExtensionsResult], LoadExtensionsResult]
    skillsOverride: Callable[[dict[str, Any]], dict[str, Any]]
    promptsOverride: Callable[[dict[str, Any]], dict[str, Any]]
    themesOverride: Callable[[dict[str, Any]], dict[str, Any]]
    agentsFilesOverride: Callable[[dict[str, Any]], dict[str, Any]]
    systemPromptOverride: Callable[[str | None], str | None]
    appendSystemPromptOverride: Callable[[list[str]], list[str]]


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def resolve_prompt_input(input: str | None, description: str) -> str | None:
    if not input:
        return None

    if os.path.exists(input):
        try:
            return _read_text(input)
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            print(
                chalk.yellow(
                    f"Warning: Could not read {description} file {input}: {error}"
                ),
                file=sys.stderr,
            )
            return input

    return input


def _load_context_file_from_dir(dir: str) -> ContextFileEntry | None:
    candidates = ["AGENTS.md", "AGENTS.MD", "CLAUDE.md", "CLAUDE.MD"]
    for filename in candidates:
        file_path = os.path.join(dir, filename)
        if os.path.exists(file_path):
            try:
                return {
                    "path": file_path,
                    "content": _read_text(file_path),
                }
            except Exception as error:  # noqa: BLE001 - mirrors the source's catch
                print(
                    chalk.yellow(f"Warning: Could not read {file_path}: {error}"),
                    file=sys.stderr,
                )
    return None


def _resolve(*parts: str) -> str:
    return os.path.abspath(os.path.join(*parts))


def load_project_context_files(options: dict[str, Any]) -> list[ContextFileEntry]:
    resolved_cwd = resolve_path(options["cwd"])
    resolved_agent_dir = resolve_path(options["agentDir"])

    context_files: list[ContextFileEntry] = []
    seen_paths: set[str] = set()

    global_context = _load_context_file_from_dir(resolved_agent_dir)
    if global_context:
        context_files.append(global_context)
        seen_paths.add(global_context["path"])

    ancestor_context_files: list[ContextFileEntry] = []

    current_dir = resolved_cwd
    root = _resolve("/")

    while True:
        context_file = _load_context_file_from_dir(current_dir)
        if context_file and context_file["path"] not in seen_paths:
            ancestor_context_files.insert(0, context_file)
            seen_paths.add(context_file["path"])

        if current_dir == root:
            break

        parent_dir = _resolve(current_dir, "..")
        if parent_dir == current_dir:
            break
        current_dir = parent_dir

    context_files.extend(ancestor_context_files)

    return context_files


# =============================================================================
# extension value access
# =============================================================================
#
# Extensions are plain objects upstream; the port may model them as classes or
# mappings. These two helpers keep both shapes working without touching the
# extension modules.


class DefaultResourceLoader(ResourceLoader):
    def __init__(self, options: DefaultResourceLoaderOptions) -> None:
        self.cwd = resolve_path(options.get("cwd") or os.getcwd())
        self.agentDir = resolve_path(options.get("agentDir") or get_agent_dir())
        self.settingsManager = options.get("settingsManager") or SettingsManager.create(
            self.cwd, self.agentDir
        )
        self.eventBus = options.get("eventBus") or create_event_bus()
        self._state: dict[str, Any] = {}
        self._state["package_manager"] = DefaultPackageManager(
            {
                "cwd": self.cwd,
                "agentDir": self.agentDir,
                "settingsManager": self.settingsManager,
            }
        )
        self.additionalExtensionPaths = options.get("additionalExtensionPaths") or []
        self.additionalSkillPaths = options.get("additionalSkillPaths") or []
        self.additionalPromptTemplatePaths = (
            options.get("additionalPromptTemplatePaths") or []
        )
        self.additionalThemePaths = options.get("additionalThemePaths") or []
        self.extensionFactories = options.get("extensionFactories") or []
        self.noExtensions = options.get("noExtensions", False)
        self.noSkills = options.get("noSkills", False)
        self.noPromptTemplates = options.get("noPromptTemplates", False)
        self.noThemes = options.get("noThemes", False)
        self.noContextFiles = options.get("noContextFiles", False)
        self.systemPromptSource = options.get("systemPrompt")
        self.appendSystemPromptSource = options.get("appendSystemPrompt")
        self.extensionsOverride = options.get("extensionsOverride")
        self.skillsOverride = options.get("skillsOverride")
        self.promptsOverride = options.get("promptsOverride")
        self.themesOverride = options.get("themesOverride")
        self.agentsFilesOverride = options.get("agentsFilesOverride")
        self.systemPromptOverride = options.get("systemPromptOverride")
        self.appendSystemPromptOverride = options.get("appendSystemPromptOverride")

        self._state["extensions_result"] = {
            "extensions": [],
            "errors": [],
            "runtime": create_extension_runtime(),
        }
        self.skills: list[Skill] = []
        self.skillDiagnostics: list[ResourceDiagnostic] = []
        self.prompts: list[PromptTemplate] = []
        self.promptDiagnostics: list[ResourceDiagnostic] = []
        self.themes: list[Theme] = []
        self.themeDiagnostics: list[ResourceDiagnostic] = []
        self.agents_files: list[ContextFileEntry] = []
        self.system_prompt: str | None = None
        self.appendSystemPrompt: list[str] = []
        self.lastSkillPaths: list[str] = []
        self.extensionSkillSourceInfos: dict[str, SourceInfo] = {}
        self.extensionPromptSourceInfos: dict[str, SourceInfo] = {}
        self.extensionThemeSourceInfos: dict[str, SourceInfo] = {}
        self.lastPromptPaths: list[str] = []
        self.lastThemePaths: list[str] = []
        self.loaded = False

    @property
    def package_manager(self) -> DefaultPackageManager:
        return cast("DefaultPackageManager", self._state["package_manager"])

    def get_extensions(self) -> LoadExtensionsResult:
        return self._state["extensions_result"]

    def get_skills(self) -> dict[str, Any]:
        return {"skills": self.skills, "diagnostics": self.skillDiagnostics}

    def get_prompts(self) -> dict[str, Any]:
        return {"prompts": self.prompts, "diagnostics": self.promptDiagnostics}

    def get_themes(self) -> dict[str, Any]:
        return {"themes": self.themes, "diagnostics": self.themeDiagnostics}

    def get_agents_files(self) -> dict[str, Any]:
        return {"agentsFiles": self.agents_files}

    def get_system_prompt(self) -> str | None:
        return self.system_prompt

    def get_append_system_prompt(self) -> list[str]:
        return self.appendSystemPrompt

    def extend_resources(self, paths: ResourceExtensionPaths) -> None:
        skill_paths = self._normalize_extension_paths(paths.get("skillPaths") or [])
        prompt_paths = self._normalize_extension_paths(paths.get("promptPaths") or [])
        theme_paths = self._normalize_extension_paths(paths.get("themePaths") or [])

        for entry in skill_paths:
            self.extensionSkillSourceInfos[entry["path"]] = create_source_info(
                entry["path"], entry["metadata"]
            )
        for entry in prompt_paths:
            self.extensionPromptSourceInfos[entry["path"]] = create_source_info(
                entry["path"], entry["metadata"]
            )
        for entry in theme_paths:
            self.extensionThemeSourceInfos[entry["path"]] = create_source_info(
                entry["path"], entry["metadata"]
            )

        if skill_paths:
            self.lastSkillPaths = self._merge_paths(
                self.lastSkillPaths,
                [entry["path"] for entry in skill_paths],
            )
            self._update_skills_from_paths(self.lastSkillPaths)

        if prompt_paths:
            self.lastPromptPaths = self._merge_paths(
                self.lastPromptPaths,
                [entry["path"] for entry in prompt_paths],
            )
            self._update_prompts_from_paths(self.lastPromptPaths)

        if theme_paths:
            self.lastThemePaths = self._merge_paths(
                self.lastThemePaths,
                [entry["path"] for entry in theme_paths],
            )
            self._update_themes_from_paths(self.lastThemePaths)

    async def load_project_trust_extensions(self) -> LoadExtensionsResult:
        # Force untrusted project settings for the bootstrap pass. This keeps project-local
        # extensions/packages out while still loading user/global and temporary CLI extensions.
        self.settingsManager.set_project_trusted(False)
        await self.settingsManager.reload()
        return await self._load_current_extension_set({"includeInlineFactories": True})

    async def reload(self, options: ResourceLoaderReloadOptions | None = None) -> None:
        if self.loaded:
            clear_extension_cache()

        pre_trust_extensions: LoadExtensionsResult | None = None
        resolve_project_trust = options.get("resolveProjectTrust") if options else None
        if resolve_project_trust:
            pre_trust_extensions = await self.load_project_trust_extensions()
            project_trusted = await resolve_project_trust(
                {"extensionsResult": pre_trust_extensions}
            )
            self.settingsManager.set_project_trusted(project_trusted)

        # reload() preserves SettingsManager.projectTrusted and reloads settings for that trust state.
        await self.settingsManager.reload()
        resolved_paths = await self._state["package_manager"].resolve()
        cli_extension_paths = await self._state[
            "package_manager"
        ].resolve_extension_sources(self.additionalExtensionPaths, {"temporary": True})
        metadata_by_path: dict[str, PathMetadata] = {}

        self.extensionSkillSourceInfos = {}
        self.extensionPromptSourceInfos = {}
        self.extensionThemeSourceInfos = {}

        # Helper to extract enabled paths and store metadata
        def get_enabled_resources(
            resources: list[ResolvedResource],
        ) -> list[ResolvedResource]:
            for resource in resources:
                if resource["path"] not in metadata_by_path:
                    metadata_by_path[resource["path"]] = resource["metadata"]
            return [resource for resource in resources if resource["enabled"]]

        def get_enabled_paths(resources: list[ResolvedResource]) -> list[str]:
            return [resource["path"] for resource in get_enabled_resources(resources)]

        enabled_extensions = get_enabled_paths(resolved_paths["extensions"])
        enabled_skill_resources = get_enabled_resources(resolved_paths["skills"])
        enabled_prompts = get_enabled_paths(resolved_paths["prompts"])
        enabled_themes = get_enabled_paths(resolved_paths["themes"])

        enabled_skills = [
            self._map_skill_path(resource, metadata_by_path)
            for resource in enabled_skill_resources
        ]

        # Add CLI paths metadata
        for resource in cli_extension_paths["extensions"]:
            if resource["path"] not in metadata_by_path:
                metadata_by_path[resource["path"]] = {
                    "source": "cli",
                    "scope": "temporary",
                    "origin": "top-level",
                }
        for resource in cli_extension_paths["skills"]:
            if resource["path"] not in metadata_by_path:
                metadata_by_path[resource["path"]] = {
                    "source": "cli",
                    "scope": "temporary",
                    "origin": "top-level",
                }

        cli_enabled_extensions = get_enabled_paths(cli_extension_paths["extensions"])
        cli_enabled_skills = get_enabled_paths(cli_extension_paths["skills"])
        cli_enabled_prompts = get_enabled_paths(cli_extension_paths["prompts"])
        cli_enabled_themes = get_enabled_paths(cli_extension_paths["themes"])

        extension_paths = (
            cli_enabled_extensions
            if self.noExtensions
            else self._merge_paths(cli_enabled_extensions, enabled_extensions)
        )

        extensions_result = await self._load_final_extension_set(
            extension_paths, pre_trust_extensions
        )
        for p in self.additionalExtensionPaths:
            if is_local_path(p):
                resolved = self._resolve_resource_path(p)
                if not os.path.exists(resolved):
                    extensions_result["errors"].append(
                        {
                            "path": resolved,
                            "error": f"Extension path does not exist: {resolved}",
                        }
                    )
        self._state["extensions_result"] = (
            self.extensionsOverride(extensions_result)
            if self.extensionsOverride
            else extensions_result
        )
        self._apply_extension_source_info(
            self._state["extensions_result"]["extensions"], metadata_by_path
        )

        skill_paths = (
            self._merge_paths(cli_enabled_skills, self.additionalSkillPaths)
            if self.noSkills
            else self._merge_paths(
                [*cli_enabled_skills, *enabled_skills], self.additionalSkillPaths
            )
        )

        self.lastSkillPaths = skill_paths
        self._update_skills_from_paths(skill_paths, metadata_by_path)
        for p in self.additionalSkillPaths:
            if is_local_path(p):
                resolved = self._resolve_resource_path(p)
                if not os.path.exists(resolved) and not any(
                    diagnostic.get("path") == resolved
                    for diagnostic in self.skillDiagnostics
                ):
                    self.skillDiagnostics.append(
                        {
                            "type": "error",
                            "message": "Skill path does not exist",
                            "path": resolved,
                        }
                    )

        prompt_paths = (
            self._merge_paths(cli_enabled_prompts, self.additionalPromptTemplatePaths)
            if self.noPromptTemplates
            else self._merge_paths(
                [*cli_enabled_prompts, *enabled_prompts],
                self.additionalPromptTemplatePaths,
            )
        )

        self.lastPromptPaths = prompt_paths
        self._update_prompts_from_paths(prompt_paths, metadata_by_path)
        for p in self.additionalPromptTemplatePaths:
            if is_local_path(p):
                resolved = self._resolve_resource_path(p)
                if not os.path.exists(resolved) and not any(
                    diagnostic.get("path") == resolved
                    for diagnostic in self.promptDiagnostics
                ):
                    self.promptDiagnostics.append(
                        {
                            "type": "error",
                            "message": "Prompt template path does not exist",
                            "path": resolved,
                        }
                    )

        theme_paths = (
            self._merge_paths(cli_enabled_themes, self.additionalThemePaths)
            if self.noThemes
            else self._merge_paths(
                [*cli_enabled_themes, *enabled_themes], self.additionalThemePaths
            )
        )

        self.lastThemePaths = theme_paths
        self._update_themes_from_paths(theme_paths, metadata_by_path)
        for p in self.additionalThemePaths:
            resolved = self._resolve_resource_path(p)
            if not os.path.exists(resolved) and not any(
                diagnostic.get("path") == resolved
                for diagnostic in self.themeDiagnostics
            ):
                self.themeDiagnostics.append(
                    {
                        "type": "error",
                        "message": "Theme path does not exist",
                        "path": resolved,
                    }
                )

        agents_files: dict[str, Any] = {
            "agentsFiles": []
            if self.noContextFiles
            else load_project_context_files(
                {
                    "cwd": self.cwd,
                    "agentDir": self.agentDir,
                }
            )
        }
        resolved_agents_files = (
            self.agentsFilesOverride(agents_files)
            if self.agentsFilesOverride
            else agents_files
        )
        self.agents_files = resolved_agents_files["agentsFiles"]

        base_system_prompt = resolve_prompt_input(
            self.systemPromptSource
            if self.systemPromptSource is not None
            else self._discover_system_prompt_file(),
            "system prompt",
        )
        self.system_prompt = (
            self.systemPromptOverride(base_system_prompt)
            if self.systemPromptOverride
            else base_system_prompt
        )

        discovered_append = self._discover_append_system_prompt_file()
        append_sources = (
            self.appendSystemPromptSource
            if self.appendSystemPromptSource is not None
            else ([discovered_append] if discovered_append else [])
        )
        base_append = [
            resolved
            for resolved in (
                resolve_prompt_input(source, "append system prompt")
                for source in append_sources
            )
            if resolved is not None
        ]
        self.appendSystemPrompt = (
            self.appendSystemPromptOverride(base_append)
            if self.appendSystemPromptOverride
            else base_append
        )
        self.loaded = True

    async def _load_current_extension_set(
        self, options: dict[str, Any]
    ) -> LoadExtensionsResult:
        resolved_paths = await self._state["package_manager"].resolve()
        cli_extension_paths = await self._state[
            "package_manager"
        ].resolve_extension_sources(self.additionalExtensionPaths, {"temporary": True})
        enabled_extensions = [
            resource["path"]
            for resource in resolved_paths["extensions"]
            if resource["enabled"]
        ]
        cli_enabled_extensions = [
            resource["path"]
            for resource in cli_extension_paths["extensions"]
            if resource["enabled"]
        ]
        extension_paths = (
            cli_enabled_extensions
            if self.noExtensions
            else self._merge_paths(cli_enabled_extensions, enabled_extensions)
        )
        extensions_result = await load_extensions_cached(
            extension_paths, self.cwd, self.eventBus
        )
        if not options.get("includeInlineFactories"):
            return extensions_result

        inline_extensions = await self._load_extension_factories(
            extensions_result["runtime"]
        )
        extensions_result["extensions"].extend(inline_extensions["extensions"])
        extensions_result["errors"].extend(inline_extensions["errors"])
        return extensions_result

    def _resolve_extension_load_path(self, path: str) -> str:
        return resolve_path(path, self.cwd, {"normalizeUnicodeSpaces": True})

    async def _load_final_extension_set(
        self,
        extension_paths: list[str],
        pre_trust_extensions: LoadExtensionsResult | None,
    ) -> LoadExtensionsResult:
        if not pre_trust_extensions:
            extensions_result = await load_extensions_cached(
                extension_paths, self.cwd, self.eventBus
            )
            inline_extensions = await self._load_extension_factories(
                extensions_result["runtime"]
            )
            extensions_result["extensions"].extend(inline_extensions["extensions"])
            extensions_result["errors"].extend(inline_extensions["errors"])
            self._add_extension_conflict_diagnostics(extensions_result)
            return extensions_result

        preloaded_by_path: dict[str, Extension] = {
            extension["resolvedPath"]: extension
            for extension in pre_trust_extensions["extensions"]
            if not extension["path"].startswith("<inline:")
        }
        failed_preload_paths = {
            self._resolve_extension_load_path(error["path"])
            for error in pre_trust_extensions["errors"]
        }
        remaining_paths = [
            path
            for path in extension_paths
            if self._resolve_extension_load_path(path) not in preloaded_by_path
            and self._resolve_extension_load_path(path) not in failed_preload_paths
        ]
        remaining_extensions = await load_extensions_cached(
            remaining_paths,
            self.cwd,
            self.eventBus,
            pre_trust_extensions["runtime"],
        )
        loaded_by_path = dict(preloaded_by_path)
        for extension in remaining_extensions["extensions"]:
            loaded_by_path[extension["resolvedPath"]] = extension

        inline_extensions = [
            extension
            for extension in pre_trust_extensions["extensions"]
            if extension["path"].startswith("<inline:")
        ]
        ordered_extensions = [
            loaded_by_path[self._resolve_extension_load_path(path)]
            for path in extension_paths
            if self._resolve_extension_load_path(path) in loaded_by_path
        ]
        ordered_extensions.extend(inline_extensions)

        extensions_result: LoadExtensionsResult = {
            "extensions": ordered_extensions,
            "errors": [
                *pre_trust_extensions["errors"],
                *remaining_extensions["errors"],
            ],
            "runtime": pre_trust_extensions["runtime"],
        }
        self._add_extension_conflict_diagnostics(extensions_result)
        return extensions_result

    def _add_extension_conflict_diagnostics(
        self, extensions_result: LoadExtensionsResult
    ) -> None:
        # 检测扩展冲突（不同扩展中同名的工具、命令、标志）
        # 保持所有扩展加载。冲突将以诊断信息的形式报告，优先级由加载顺序决定。
        conflicts = self._detect_extension_conflicts(extensions_result["extensions"])
        for conflict in conflicts:
            extensions_result["errors"].append(
                {"path": conflict["path"], "error": conflict["message"]}
            )

    def _map_skill_path(
        self, resource: ResolvedResource, metadata_by_path: dict[str, PathMetadata]
    ) -> str:
        metadata = resource["metadata"]
        if metadata.get("source") != "auto" and metadata.get("origin") != "package":
            return resource["path"]
        try:
            if not os.path.isdir(resource["path"]):
                return resource["path"]
        except OSError:
            return resource["path"]
        skill_file = os.path.join(resource["path"], "SKILL.md")
        if os.path.exists(skill_file):
            if skill_file not in metadata_by_path:
                metadata_by_path[skill_file] = metadata
            return skill_file
        return resource["path"]

    def _normalize_extension_paths(
        self, entries: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for entry in entries:
            metadata = entry["metadata"]
            if metadata.get("baseDir"):
                metadata = {
                    **metadata,
                    "baseDir": self._resolve_resource_path(metadata["baseDir"]),
                }
            normalized.append(
                {
                    "path": self._resolve_resource_path(entry["path"]),
                    "metadata": metadata,
                }
            )
        return normalized

    def _update_skills_from_paths(
        self,
        skill_paths: list[str],
        metadata_by_path: dict[str, PathMetadata] | None = None,
    ) -> None:
        if self.noSkills and not skill_paths:
            skills_result: dict[str, Any] = {"skills": [], "diagnostics": []}
        else:
            # load_skills 返回 TypedDict；override 回调按既有契约接收普通 dict。
            skills_result = cast(
                dict[str, Any],
                load_skills(
                    {
                        "cwd": self.cwd,
                        "agentDir": self.agentDir,
                        "skillPaths": skill_paths,
                        "includeDefaults": False,
                    }
                ),
            )
        resolved_skills = (
            self.skillsOverride(skills_result) if self.skillsOverride else skills_result
        )
        self.skills = [
            {
                **skill,
                "sourceInfo": self._find_source_info_for_path(
                    skill["filePath"], self.extensionSkillSourceInfos, metadata_by_path
                )
                or skill.get("sourceInfo")
                or self._get_default_source_info_for_path(skill["filePath"]),
            }
            for skill in resolved_skills["skills"]
        ]
        self.skillDiagnostics = resolved_skills["diagnostics"]

    def _update_prompts_from_paths(
        self,
        prompt_paths: list[str],
        metadata_by_path: dict[str, PathMetadata] | None = None,
    ) -> None:
        if self.noPromptTemplates and not prompt_paths:
            prompts_result: dict[str, Any] = {"prompts": [], "diagnostics": []}
        else:
            all_prompts = load_prompt_templates(
                {
                    "cwd": self.cwd,
                    "agentDir": self.agentDir,
                    "promptPaths": prompt_paths,
                    "includeDefaults": False,
                }
            )
            prompts_result = self._dedupe_prompts(all_prompts)
        resolved_prompts = (
            self.promptsOverride(prompts_result)
            if self.promptsOverride
            else prompts_result
        )
        self.prompts = [
            {
                **prompt,
                "sourceInfo": self._find_source_info_for_path(
                    prompt["filePath"],
                    self.extensionPromptSourceInfos,
                    metadata_by_path,
                )
                or prompt.get("sourceInfo")
                or self._get_default_source_info_for_path(prompt["filePath"]),
            }
            for prompt in resolved_prompts["prompts"]
        ]
        self.promptDiagnostics = resolved_prompts["diagnostics"]

    def _update_themes_from_paths(
        self,
        theme_paths: list[str],
        metadata_by_path: dict[str, PathMetadata] | None = None,
    ) -> None:
        if self.noThemes and not theme_paths:
            themes_result: dict[str, Any] = {"themes": [], "diagnostics": []}
        else:
            loaded = self._load_themes(theme_paths, False)
            deduped = self._dedupe_themes(loaded["themes"])
            themes_result = {
                "themes": deduped["themes"],
                "diagnostics": [*loaded["diagnostics"], *deduped["diagnostics"]],
            }
        resolved_themes = (
            self.themesOverride(themes_result) if self.themesOverride else themes_result
        )
        themes: list[Theme] = []
        for theme in resolved_themes["themes"]:
            source_path = getattr(theme, "sourcePath", None)
            if source_path:
                theme.source_info = (
                    self._find_source_info_for_path(
                        source_path, self.extensionThemeSourceInfos, metadata_by_path
                    )
                    or getattr(theme, "sourceInfo", None)
                    or self._get_default_source_info_for_path(source_path)
                )
            themes.append(theme)
        self.themes = themes
        self.themeDiagnostics = resolved_themes["diagnostics"]

    def _apply_extension_source_info(
        self, extensions: list[Extension], metadata_by_path: dict[str, PathMetadata]
    ) -> None:
        for extension in extensions:
            source_info = self._find_source_info_for_path(
                extension["path"], None, metadata_by_path
            ) or self._get_default_source_info_for_path(extension["path"])
            extension["sourceInfo"] = source_info
            for command in extension["commands"].values():
                command["sourceInfo"] = source_info
            for tool in extension["tools"].values():
                tool["sourceInfo"] = source_info

    def _find_source_info_for_path(
        self,
        resource_path: str,
        extra_source_infos: dict[str, SourceInfo] | None = None,
        metadata_by_path: dict[str, PathMetadata] | None = None,
    ) -> SourceInfo | None:
        if not resource_path:
            return None

        if resource_path.startswith("<"):
            return self._get_default_source_info_for_path(resource_path)

        normalized_resource_path = _resolve(resource_path)
        if extra_source_infos:
            for source_path, source_info in extra_source_infos.items():
                normalized_source_path = _resolve(source_path)
                if (
                    normalized_resource_path == normalized_source_path
                    or normalized_resource_path.startswith(
                        f"{normalized_source_path}{os.sep}"
                    )
                ):
                    return {**source_info, "path": resource_path}

        if metadata_by_path:
            exact = metadata_by_path.get(
                normalized_resource_path
            ) or metadata_by_path.get(resource_path)
            if exact:
                return create_source_info(resource_path, exact)

            for source_path, metadata in metadata_by_path.items():
                normalized_source_path = _resolve(source_path)
                if (
                    normalized_resource_path == normalized_source_path
                    or normalized_resource_path.startswith(
                        f"{normalized_source_path}{os.sep}"
                    )
                ):
                    return create_source_info(resource_path, metadata)

        return None

    def _get_default_source_info_for_path(self, file_path: str) -> SourceInfo:
        if file_path.startswith("<") and file_path.endswith(">"):
            return {
                "path": file_path,
                "source": file_path[1:-1].split(":")[0] or "temporary",
                "scope": "temporary",
                "origin": "top-level",
            }

        normalized_path = _resolve(file_path)
        agent_roots = [
            os.path.join(self.agentDir, "skills"),
            os.path.join(self.agentDir, "prompts"),
            os.path.join(self.agentDir, "themes"),
            os.path.join(self.agentDir, "extensions"),
        ]
        project_roots = [
            os.path.join(self.cwd, CONFIG_DIR_NAME, "skills"),
            os.path.join(self.cwd, CONFIG_DIR_NAME, "prompts"),
            os.path.join(self.cwd, CONFIG_DIR_NAME, "themes"),
            os.path.join(self.cwd, CONFIG_DIR_NAME, "extensions"),
        ]

        for root in agent_roots:
            if self._is_under_path(normalized_path, root):
                return {
                    "path": file_path,
                    "source": "local",
                    "scope": "user",
                    "origin": "top-level",
                    "baseDir": root,
                }

        for root in project_roots:
            if self._is_under_path(normalized_path, root):
                return {
                    "path": file_path,
                    "source": "local",
                    "scope": "project",
                    "origin": "top-level",
                    "baseDir": root,
                }

        return {
            "path": file_path,
            "source": "local",
            "scope": "temporary",
            "origin": "top-level",
            "baseDir": normalized_path
            if os.path.isdir(normalized_path)
            else _resolve(normalized_path, ".."),
        }

    def _merge_paths(self, primary: list[str], additional: list[str]) -> list[str]:
        merged: list[str] = []
        seen: set[str] = set()

        for p in [*primary, *additional]:
            resolved = self._resolve_resource_path(p)
            canonical_path = canonicalize_path(resolved)
            if canonical_path in seen:
                continue
            seen.add(canonical_path)
            merged.append(resolved)

        return merged

    def _resolve_resource_path(self, p: str) -> str:
        return resolve_path(p, self.cwd, {"trim": True})

    def _load_themes(
        self, paths: list[str], include_defaults: bool = True
    ) -> dict[str, Any]:
        themes: list[Theme] = []
        diagnostics: list[ResourceDiagnostic] = []
        if include_defaults:
            default_dirs = [
                os.path.join(self.agentDir, "themes"),
                os.path.join(self.cwd, CONFIG_DIR_NAME, "themes"),
            ]

            for dir in default_dirs:
                self._load_themes_from_dir(dir, themes, diagnostics)

        for p in paths:
            resolved = self._resolve_resource_path(p)
            if not os.path.exists(resolved):
                diagnostics.append(
                    {
                        "type": "warning",
                        "message": "theme path does not exist",
                        "path": resolved,
                    }
                )
                continue

            try:
                if os.path.isdir(resolved):
                    self._load_themes_from_dir(resolved, themes, diagnostics)
                elif os.path.isfile(resolved) and resolved.endswith(".json"):
                    self._load_theme_from_file(resolved, themes, diagnostics)
                else:
                    diagnostics.append(
                        {
                            "type": "warning",
                            "message": "theme path is not a json file",
                            "path": resolved,
                        }
                    )
            except Exception as error:  # noqa: BLE001 - mirrors the source's catch
                message = str(error) if str(error) else "failed to read theme path"
                diagnostics.append(
                    {"type": "warning", "message": message, "path": resolved}
                )

        return {"themes": themes, "diagnostics": diagnostics}

    def _load_themes_from_dir(
        self, dir: str, themes: list[Theme], diagnostics: list[ResourceDiagnostic]
    ) -> None:
        if not os.path.exists(dir):
            return

        try:
            entries = list(os.scandir(dir))
            for entry in entries:
                is_file = entry.is_file(follow_symlinks=False)
                if entry.is_symlink():
                    try:
                        is_file = os.path.isfile(os.path.join(dir, entry.name))
                    except OSError:
                        continue
                if not is_file:
                    continue
                if not entry.name.endswith(".json"):
                    continue
                self._load_theme_from_file(
                    os.path.join(dir, entry.name), themes, diagnostics
                )
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            message = str(error) if str(error) else "failed to read theme directory"
            diagnostics.append({"type": "warning", "message": message, "path": dir})

    def _load_theme_from_file(
        self, file_path: str, themes: list[Theme], diagnostics: list[ResourceDiagnostic]
    ) -> None:
        try:
            themes.append(load_theme_from_path(file_path))
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            message = str(error) if str(error) else "failed to load theme"
            diagnostics.append(
                {"type": "warning", "message": message, "path": file_path}
            )

    async def _load_extension_factories(
        self, runtime: ExtensionRuntime
    ) -> dict[str, Any]:
        extensions: list[Extension] = []
        errors: list[dict[str, str]] = []

        for index, factory in enumerate(self.extensionFactories):
            extension_path = f"<inline:{index + 1}>"
            try:
                extension = await load_extension_from_factory(
                    factory, self.cwd, self.eventBus, runtime, extension_path
                )
                extensions.append(extension)
            except Exception as error:  # noqa: BLE001 - mirrors the source's catch
                message = str(error) if str(error) else "failed to load extension"
                errors.append({"path": extension_path, "error": message})

        return {"extensions": extensions, "errors": errors}

    def _dedupe_prompts(self, prompts: list[PromptTemplate]) -> dict[str, Any]:
        seen: dict[str, PromptTemplate] = {}
        diagnostics: list[ResourceDiagnostic] = []

        for prompt in prompts:
            existing = seen.get(prompt["name"])
            if existing:
                diagnostics.append(
                    {
                        "type": "collision",
                        "message": f'name "/{prompt["name"]}" collision',
                        "path": prompt["filePath"],
                        "collision": {
                            "resourceType": "prompt",
                            "name": prompt["name"],
                            "winnerPath": existing["filePath"],
                            "loserPath": prompt["filePath"],
                        },
                    }
                )
            else:
                seen[prompt["name"]] = prompt

        return {"prompts": list(seen.values()), "diagnostics": diagnostics}

    def _dedupe_themes(self, themes: list[Theme]) -> dict[str, Any]:
        seen: dict[str, Theme] = {}
        diagnostics: list[ResourceDiagnostic] = []

        for theme in themes:
            name = getattr(theme, "name", None) or "unnamed"
            existing = seen.get(name)
            if existing:
                winner_path = getattr(existing, "sourcePath", None) or "<builtin>"
                loser_path = getattr(theme, "sourcePath", None) or "<builtin>"
                diagnostics.append(
                    {
                        "type": "collision",
                        "message": f'name "{name}" collision',
                        "path": getattr(theme, "sourcePath", None),
                        "collision": {
                            "resourceType": "theme",
                            "name": name,
                            "winnerPath": winner_path,
                            "loserPath": loser_path,
                        },
                    }
                )
            else:
                seen[name] = theme

        return {"themes": list(seen.values()), "diagnostics": diagnostics}

    def _discover_system_prompt_file(self) -> str | None:
        project_path = os.path.join(self.cwd, CONFIG_DIR_NAME, "SYSTEM.md")
        if self.settingsManager.is_project_trusted() and os.path.exists(project_path):
            return project_path

        global_path = os.path.join(self.agentDir, "SYSTEM.md")
        if os.path.exists(global_path):
            return global_path

        return None

    def _discover_append_system_prompt_file(self) -> str | None:
        project_path = os.path.join(self.cwd, CONFIG_DIR_NAME, "APPEND_SYSTEM.md")
        if self.settingsManager.is_project_trusted() and os.path.exists(project_path):
            return project_path

        global_path = os.path.join(self.agentDir, "APPEND_SYSTEM.md")
        if os.path.exists(global_path):
            return global_path

        return None

    def _is_under_path(self, target: str, root: str) -> bool:
        normalized_root = _resolve(root)
        if target == normalized_root:
            return True
        prefix = (
            normalized_root
            if normalized_root.endswith(os.sep)
            else f"{normalized_root}{os.sep}"
        )
        return target.startswith(prefix)

    def _detect_extension_conflicts(
        self, extensions: list[Extension]
    ) -> list[dict[str, str]]:
        conflicts: list[dict[str, str]] = []

        # Track which extension registered each tool and flag
        tool_owners: dict[str, str] = {}
        flag_owners: dict[str, str] = {}

        for extension in extensions:
            extension_path = extension["path"]

            # Check tools
            for tool_name in extension["tools"]:
                existing_owner = tool_owners.get(tool_name)
                if existing_owner and existing_owner != extension_path:
                    conflicts.append(
                        {
                            "path": extension_path,
                            "message": f'Tool "{tool_name}" conflicts with {existing_owner}',
                        }
                    )
                else:
                    tool_owners[tool_name] = extension_path

            # Check flags
            for flag_name in extension["flags"]:
                existing_owner = flag_owners.get(flag_name)
                if existing_owner and existing_owner != extension_path:
                    conflicts.append(
                        {
                            "path": extension_path,
                            "message": f'Flag "--{flag_name}" conflicts with {existing_owner}',
                        }
                    )
                else:
                    flag_owners[flag_name] = extension_path

        return conflicts


ResourceScope = Literal["global", "project"]
ResourceSource = Literal["auto", "custom", "package"]
ResourceKind = Literal["skill", "extension"]

_SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_OVERRIDE_PREFIXES = ("!", "+", "-")


class PluginSkill(TypedDict):
    """技能清单的一行。"""

    name: str
    description: str
    path: str
    scope: ResourceScope
    source: ResourceSource
    enabled: bool
    removable: bool


class PluginExtension(TypedDict):
    """扩展清单的一行。"""

    name: str
    path: str
    scope: ResourceScope
    source: ResourceSource
    enabled: bool
    removable: bool


class PluginList(TypedDict):
    """``list_plugins`` 的响应数据。"""

    skills: list[PluginSkill]
    extensions: list[PluginExtension]


async def _skip_missing(_source: str) -> MissingSourceAction:
    """列出资源时跳过缺失的包，不触发安装。"""
    return "skip"


def _scope(metadata: PathMetadata) -> ResourceScope:
    return "project" if metadata.get("scope") == "project" else "global"


def _source(metadata: PathMetadata) -> ResourceSource:
    if metadata.get("origin") == "package":
        return "package"
    if metadata.get("source") == "auto":
        return "auto"
    return "custom"


def _read_frontmatter(file_path: str) -> dict[str, Any]:
    try:
        with open(file_path, encoding="utf-8") as handle:
            return parse_frontmatter(handle.read()).frontmatter
    except OSError, UnicodeError:
        return {}


def _skill_display(file_path: str) -> tuple[str, str]:
    """返回技能名称与描述；缺少 frontmatter 时退回目录名和占位描述。"""
    frontmatter = _read_frontmatter(file_path)
    raw_name = frontmatter.get("name")
    raw_description = frontmatter.get("description")
    name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
    description = (
        raw_description.strip()
        if isinstance(raw_description, str) and raw_description.strip()
        else "（无描述）"
    )
    if name is None:
        base = os.path.basename(file_path)
        if base == "SKILL.md":
            name = os.path.basename(os.path.dirname(file_path))
        else:
            name = os.path.splitext(base)[0]
    return name, description


def _extension_display(file_path: str) -> str:
    base = os.path.basename(file_path)
    if base == "index.py":
        return os.path.basename(os.path.dirname(file_path))
    if base.endswith(".py"):
        return base[: -len(".py")]
    return base


def _sort_key(scope: ResourceScope, name: str, path: str) -> tuple[int, str, str]:
    return (0 if scope == "global" else 1, name.casefold(), path)


async def list_plugin_resources(loader: DefaultResourceLoader) -> PluginList:
    """列出全局与项目技能、扩展，包含当前被禁用的资源。"""
    resolved = await loader.package_manager.resolve(on_missing=_skip_missing)
    skills: list[PluginSkill] = []
    for resource in resolved["skills"]:
        metadata = resource["metadata"]
        name, description = _skill_display(resource["path"])
        source = _source(metadata)
        skills.append(
            {
                "name": name,
                "description": description,
                "path": resource["path"],
                "scope": _scope(metadata),
                "source": source,
                "enabled": resource["enabled"],
                "removable": source != "package",
            }
        )
    skills.sort(key=lambda item: _sort_key(item["scope"], item["name"], item["path"]))

    extensions: list[PluginExtension] = []
    for resource in resolved["extensions"]:
        metadata = resource["metadata"]
        source = _source(metadata)
        extensions.append(
            {
                "name": _extension_display(resource["path"]),
                "path": resource["path"],
                "scope": _scope(metadata),
                "source": source,
                "enabled": resource["enabled"],
                "removable": source != "package",
            }
        )
    extensions.sort(
        key=lambda item: _sort_key(item["scope"], item["name"], item["path"])
    )

    return {"skills": skills, "extensions": extensions}


def _find_resource(
    resources: list[ResolvedResource], path: str
) -> ResolvedResource | None:
    target = canonicalize_path(path)
    for resource in resources:
        if canonicalize_path(resource["path"]) == target:
            return resource
    return None


def _resource_key(kind: ResourceKind) -> Literal["skills", "extensions"]:
    return "skills" if kind == "skill" else "extensions"


def _settings_entries(
    settings_manager: SettingsManager, kind: ResourceKind, scope: ResourceScope
) -> list[str]:
    settings = (
        settings_manager.get_project_settings()
        if scope == "project"
        else settings_manager.get_global_settings()
    )
    value = settings.get(_resource_key(kind))
    if not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, str)]


def _write_settings_entries(
    settings_manager: SettingsManager,
    kind: ResourceKind,
    scope: ResourceScope,
    entries: list[str],
) -> None:
    if kind == "skill":
        if scope == "project":
            settings_manager.set_project_skill_paths(entries)
        else:
            settings_manager.set_skill_paths(entries)
        return
    if scope == "project":
        settings_manager.set_project_extension_paths(entries)
    else:
        settings_manager.set_extension_paths(entries)


def _override_path(resource_path: str) -> str:
    return to_posix_path(os.path.abspath(resource_path))


def _override_variants(resource_path: str) -> set[str]:
    """返回精确匹配该资源所需的覆盖值（技能同时匹配文件与父目录）。"""
    absolute = _override_path(resource_path)
    variants = {absolute, to_posix_path(canonicalize_path(resource_path))}
    if os.path.basename(resource_path) == "SKILL.md":
        parent = os.path.dirname(resource_path)
        variants.add(to_posix_path(os.path.abspath(parent)))
        variants.add(to_posix_path(canonicalize_path(parent)))
    return variants


def _strip_override(entry: str) -> str:
    raw = entry[1:]
    if raw.startswith(("./", ".\\")):
        raw = raw[2:]
    return to_posix_path(raw)


def _matches_override(entry: str, resource_path: str) -> bool:
    return _strip_override(entry) in _override_variants(resource_path)


def _set_enabled_in_entries(
    entries: list[str], resource_path: str, enabled: bool
) -> list[str]:
    variants = _override_variants(resource_path)
    kept = [
        entry
        for entry in entries
        if not (entry.startswith(("+", "-")) and _strip_override(entry) in variants)
    ]
    absolute = _override_path(resource_path)
    if enabled:
        kept.append("+" + absolute)
    else:
        kept.append("-" + absolute)
    return kept


async def set_plugin_resource_enabled(
    loader: DefaultResourceLoader,
    settings_manager: SettingsManager,
    kind: ResourceKind,
    path: str,
    enabled: bool,
) -> None:
    """切换资源的启用状态；包提供的资源不支持单独切换。"""
    resolved = await loader.package_manager.resolve(on_missing=_skip_missing)
    key = _resource_key(kind)
    resource = _find_resource(resolved[key], path)
    if resource is None:
        raise RuntimeError("找不到要修改的资源")
    metadata = resource["metadata"]
    if metadata.get("origin") == "package":
        raise RuntimeError("包提供的资源不能单独启用或禁用")
    scope = _scope(metadata)
    entries = _settings_entries(settings_manager, kind, scope)
    next_entries = _set_enabled_in_entries(entries, resource["path"], enabled)
    if next_entries == entries:
        return
    _write_settings_entries(settings_manager, kind, scope, next_entries)


def _is_within(target: str, root: str) -> bool:
    return target == root or target.startswith(root + os.sep)


def _under_any(target: str, roots: list[str]) -> bool:
    return any(_is_within(target, root) for root in roots)


def _skill_roots(loader: DefaultResourceLoader) -> list[str]:
    roots = [
        os.path.join(loader.agentDir, "skills"),
        os.path.join(loader.cwd, CONFIG_DIR_NAME, "skills"),
        os.path.join(os.path.expanduser("~"), ".agents", "skills"),
        *collect_ancestor_agents_skill_dirs(loader.cwd),
    ]
    return _canonical_roots(roots)


def _extension_roots(loader: DefaultResourceLoader) -> list[str]:
    roots = [
        os.path.join(loader.agentDir, "extensions"),
        os.path.join(loader.cwd, CONFIG_DIR_NAME, "extensions"),
    ]
    return _canonical_roots(roots)


def _canonical_roots(roots: list[str]) -> list[str]:
    unique: list[str] = []
    for root in roots:
        resolved = canonicalize_path(os.path.abspath(root))
        if resolved not in unique:
            unique.append(resolved)
    return unique


def _base_dir(loader: DefaultResourceLoader, scope: ResourceScope) -> str:
    if scope == "project":
        return os.path.join(loader.cwd, CONFIG_DIR_NAME)
    return loader.agentDir


def _remove_path(target: str) -> None:
    # 符号链接只删除链接本身，避免顺着链接删掉根目录之外的真实文件。
    if os.path.islink(target):
        os.remove(target)
        return
    if os.path.isdir(target):
        shutil.rmtree(target)
    elif os.path.exists(target):
        os.remove(target)


def _delete_auto_skill(file_path: str, roots: list[str]) -> None:
    absolute = os.path.abspath(file_path)
    if not _under_any(canonicalize_path(absolute), roots):
        raise RuntimeError("拒绝删除技能目录之外的路径")
    target = absolute
    if os.path.basename(absolute) == "SKILL.md":
        parent = os.path.dirname(absolute)
        # 根目录下的 SKILL.md 只删除文件，不能删除整个技能根目录。
        if canonicalize_path(parent) not in roots:
            target = parent
    _remove_path(target)


def _delete_auto_extension(file_path: str, roots: list[str]) -> None:
    absolute = os.path.abspath(file_path)
    if not _under_any(canonicalize_path(absolute), roots):
        raise RuntimeError("拒绝删除扩展目录之外的路径")
    target = absolute
    parent = os.path.dirname(absolute)
    if os.path.basename(absolute) == "index.py" and any(
        canonicalize_path(os.path.dirname(parent)) == root for root in roots
    ):
        target = parent
    _remove_path(target)


def _remove_entries_for_resource(
    entries: list[str],
    base_dir: str,
    resource_path: str,
) -> list[str]:
    target = canonicalize_path(resource_path)
    kept: list[str] = []
    for entry in entries:
        if entry.startswith(_OVERRIDE_PREFIXES):
            if _matches_override(entry, resource_path):
                continue
            kept.append(entry)
            continue
        resolved = canonicalize_path(resolve_path(entry, base_dir, {"trim": True}))
        if resolved == target or (
            os.path.isdir(resolved) and _is_within(target, resolved)
        ):
            continue
        kept.append(entry)
    return kept


def _detach_custom_resource(
    loader: DefaultResourceLoader,
    settings_manager: SettingsManager,
    kind: ResourceKind,
    resource: ResolvedResource,
) -> None:
    scope = _scope(resource["metadata"])
    entries = _settings_entries(settings_manager, kind, scope)
    next_entries = _remove_entries_for_resource(
        entries, _base_dir(loader, scope), resource["path"]
    )
    if next_entries != entries:
        _write_settings_entries(settings_manager, kind, scope, next_entries)


def _cleanup_overrides(
    settings_manager: SettingsManager,
    kind: ResourceKind,
    scope: ResourceScope,
    resource_path: str,
) -> None:
    entries = _settings_entries(settings_manager, kind, scope)
    next_entries = [
        entry
        for entry in entries
        if not (
            entry.startswith(_OVERRIDE_PREFIXES)
            and _matches_override(entry, resource_path)
        )
    ]
    if next_entries != entries:
        _write_settings_entries(settings_manager, kind, scope, next_entries)


async def delete_plugin_resource(
    loader: DefaultResourceLoader,
    settings_manager: SettingsManager,
    kind: ResourceKind,
    path: str,
) -> None:
    """删除自动发现目录中的资源，或从 settings 中移除显式添加的路径。"""
    resolved = await loader.package_manager.resolve(on_missing=_skip_missing)
    key = _resource_key(kind)
    resource = _find_resource(resolved[key], path)
    if resource is None:
        raise RuntimeError("找不到要删除的资源")
    metadata = resource["metadata"]
    if metadata.get("origin") == "package":
        raise RuntimeError("包提供的资源不能单独删除")
    scope = _scope(metadata)
    if metadata.get("source") == "auto":
        if kind == "skill":
            _delete_auto_skill(resource["path"], _skill_roots(loader))
        else:
            _delete_auto_extension(resource["path"], _extension_roots(loader))
        _cleanup_overrides(settings_manager, kind, scope, resource["path"])
        return
    _detach_custom_resource(loader, settings_manager, kind, resource)


def _skill_source_metadata(source_path: str) -> tuple[dict[str, Any], str, bool]:
    """返回 frontmatter、默认名称与来源是否为单文件。"""
    if os.path.isdir(source_path):
        skill_file = os.path.join(source_path, "SKILL.md")
        if not os.path.isfile(skill_file):
            raise RuntimeError("所选文件夹缺少 SKILL.md")
        return _read_frontmatter(skill_file), os.path.basename(source_path), False
    if os.path.isfile(source_path) and source_path.endswith(".md"):
        return (
            _read_frontmatter(source_path),
            os.path.splitext(os.path.basename(source_path))[0],
            True,
        )
    raise RuntimeError("请选择包含 SKILL.md 的文件夹或 Markdown 文件")


def _validate_skill_metadata(
    frontmatter: dict[str, Any], fallback_name: str
) -> tuple[str, str]:
    raw_name = frontmatter.get("name")
    name = (
        raw_name.strip()
        if isinstance(raw_name, str) and raw_name.strip()
        else fallback_name
    )
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        raise RuntimeError("SKILL.md 缺少 description")
    if len(name) > MAX_NAME_LENGTH:
        raise RuntimeError(f"技能名称超过 {MAX_NAME_LENGTH} 个字符")
    if not _SKILL_NAME_RE.match(name):
        raise RuntimeError("技能名称只能包含小写字母、数字和单个连字符")
    return name, description.strip()


async def add_skill_resource(
    loader: DefaultResourceLoader, scope: ResourceScope, source_path: str
) -> None:
    """把所选文件夹或 Markdown 文件复制到全局/项目的技能目录。"""
    source = os.path.abspath(source_path)
    if not os.path.exists(source):
        raise RuntimeError("所选路径不存在")
    frontmatter, fallback_name, single_file = _skill_source_metadata(source)
    name, _description = _validate_skill_metadata(frontmatter, fallback_name)
    root = (
        os.path.join(loader.agentDir, "skills")
        if scope == "global"
        else os.path.join(loader.cwd, CONFIG_DIR_NAME, "skills")
    )
    target = os.path.join(root, name)
    if os.path.exists(target):
        raise RuntimeError(f"技能「{name}」已经存在")
    os.makedirs(root, exist_ok=True)
    try:
        if single_file:
            os.makedirs(target)
            shutil.copy2(source, os.path.join(target, "SKILL.md"))
        else:
            shutil.copytree(
                source,
                target,
                ignore=shutil.ignore_patterns(
                    ".git", "__pycache__", "node_modules", ".DS_Store"
                ),
            )
    except OSError:
        if os.path.isdir(target):
            shutil.rmtree(target, ignore_errors=True)
        raise


if TYPE_CHECKING:
    from coding_agent.core.workspace import SourceInfo


class PromptTemplate(TypedDict, total=False):
    """Represents a prompt template loaded from a markdown file."""

    name: Required[str]
    description: str | None
    argumentHint: str
    content: Required[str]
    sourceInfo: SourceInfo
    filePath: str  # Absolute path to the template file


def _resolve(*parts: str) -> str:
    """``path.resolve(...parts)`` without following symlinks."""
    return os.path.abspath(os.path.join(*parts))


def parse_command_args(args_string: str) -> list[str]:
    """Parse command arguments with shell-like quoting.

    A quote only starts quoting at the beginning of an argument, so an apostrophe
    inside a word such as ``doesn't`` stays text. Empty quoted arguments are kept.
    An unmatched quote is kept as text. Inside a quoted argument, a backslash
    before the same quote character escapes it; other backslashes stay as typed.
    """
    args: list[str] = []
    current: list[str] = []
    quote: str | None = None
    started = False
    index = 0

    while index < len(args_string):
        char = args_string[index]
        if quote is not None:
            if (
                char == "\\"
                and index + 1 < len(args_string)
                and args_string[index + 1] == quote
            ):
                current.append(quote)
                index += 2
                continue
            if char == quote:
                quote = None
            else:
                current.append(char)
            index += 1
            continue

        if not started and char in ('"', "'"):
            quote = char
            started = True
            index += 1
            continue
        if char.isspace():
            if started:
                args.append("".join(current))
                current = []
                started = False
            index += 1
            continue
        current.append(char)
        started = True
        index += 1

    if quote is not None:
        args.append(quote + "".join(current))
    elif started:
        args.append("".join(current))
    return args


def substitute_args(content: str, args: list[str]) -> str:
    """Substitute argument placeholders in template content.

    Supports:

    - ``$1``, ``$2``, ... for positional args
    - ``$@`` and ``$ARGUMENTS`` for all args
    - ``${N:-default}`` for positional arg N with default when missing/empty
    - ``${@:N}`` for args from Nth onwards (bash-style slicing)
    - ``${@:N:L}`` for L args starting from Nth

    Note: Replacement happens on the template string only. Argument and default
    values containing patterns like ``$1``, ``$@``, or ``$ARGUMENTS`` are NOT
    recursively substituted.
    """
    all_args = " ".join(args)

    def _replace(match: re.Match[str]) -> str:
        default_num, default_value, slice_start, slice_length, simple = match.groups()

        if default_num:
            index = int(default_num, 10) - 1
            value = args[index] if index < len(args) else ""
            return value if value else default_value

        if slice_start:
            start = (
                int(slice_start, 10) - 1
            )  # Convert to 0-indexed (user provides 1-indexed)
            # Treat 0 as 1 (bash convention: args start at 1)
            start = max(start, 0)

            if slice_length:
                length = int(slice_length, 10)
                return " ".join(args[start : start + length])
            return " ".join(args[start:])

        if simple == "ARGUMENTS" or simple == "@":
            return all_args

        index = int(simple, 10) - 1
        return args[index] if index < len(args) else ""

    return re.sub(
        r"\$\{(\d+):-([^}]*)\}|\$\{@:(\d+)(?::(\d+))?\}|\$(ARGUMENTS|@|\d+)",
        _replace,
        content,
    )


def _load_template_from_file(
    file_path: str, source_info: SourceInfo
) -> PromptTemplate | None:
    try:
        with open(file_path, encoding="utf-8") as handle:
            raw_content = handle.read()
        parsed = parse_frontmatter(raw_content)
        frontmatter = parsed.frontmatter
        body = parsed.body

        name = re.sub(r"\.md$", "", os.path.basename(file_path))

        # Get description from frontmatter or first non-empty line
        description = (
            frontmatter.get("description")
            if isinstance(frontmatter.get("description"), str)
            else ""
        )
        if not description:
            first_line = next((line for line in body.split("\n") if line.strip()), None)
            if first_line:
                # Truncate if too long
                description = first_line[:60]
                if len(first_line) > 60:
                    description += "..."

        template: PromptTemplate = {
            "name": name,
            "description": description,
            "content": body,
            "sourceInfo": source_info,
            "filePath": file_path,
        }
        if frontmatter.get("argument-hint"):
            template["argumentHint"] = frontmatter["argument-hint"]
        return template
    except Exception:  # noqa: BLE001 - mirrors the source's broad catch
        return None


def _load_templates_from_dir(
    dir: str, get_source_info: Callable[[str], SourceInfo]
) -> list[PromptTemplate]:
    """Scan a directory for .md files (non-recursive) and load them as prompt templates."""
    templates: list[PromptTemplate] = []

    if not os.path.exists(dir):
        return templates

    try:
        entries = list(os.scandir(dir))

        for entry in entries:
            full_path = os.path.join(dir, entry.name)

            # For symlinks, check whether they point to a file
            is_file = entry.is_file(follow_symlinks=False)
            if entry.is_symlink():
                try:
                    os.stat(full_path)
                except OSError:
                    # Broken symlink, skip it
                    continue
                is_file = os.path.isfile(full_path)

            if is_file and entry.name.endswith(".md"):
                template = _load_template_from_file(
                    full_path, get_source_info(full_path)
                )
                if template:
                    templates.append(template)
    except OSError:
        return templates

    return templates


class LoadPromptTemplatesOptions(TypedDict, total=False):
    #: Working directory for project-local templates.
    cwd: str
    #: Agent config directory for global templates.
    agentDir: str
    #: Explicit prompt template paths (files or directories).
    promptPaths: list[str]
    #: Include default prompt directories.
    includeDefaults: bool


def load_prompt_templates(options: LoadPromptTemplatesOptions) -> list[PromptTemplate]:
    """Load all prompt templates from:

    1. Global: agentDir/prompts/
    2. Project: cwd/{CONFIG_DIR_NAME}/prompts/
    3. Explicit prompt paths
    """
    resolved_cwd = resolve_path(options.get("cwd", ""))
    resolved_agent_dir = resolve_path(options.get("agentDir", ""))
    prompt_paths = options.get("promptPaths") or []
    include_defaults = bool(options.get("includeDefaults"))

    templates: list[PromptTemplate] = []

    global_prompts_dir = os.path.join(resolved_agent_dir, "prompts")
    project_prompts_dir = _resolve(resolved_cwd, CONFIG_DIR_NAME, "prompts")

    def is_under_path(target: str, root: str) -> bool:
        normalized_root = _resolve(root)
        if target == normalized_root:
            return True
        prefix = (
            normalized_root
            if normalized_root.endswith(os.sep)
            else f"{normalized_root}{os.sep}"
        )
        return target.startswith(prefix)

    def get_source_info(resolved_path: str) -> SourceInfo:
        if is_under_path(resolved_path, global_prompts_dir):
            return create_synthetic_source_info(
                resolved_path,
                {
                    "source": "local",
                    "scope": "user",
                    "baseDir": global_prompts_dir,
                },
            )
        if is_under_path(resolved_path, project_prompts_dir):
            return create_synthetic_source_info(
                resolved_path,
                {
                    "source": "local",
                    "scope": "project",
                    "baseDir": project_prompts_dir,
                },
            )
        return create_synthetic_source_info(
            resolved_path,
            {
                "source": "local",
                "baseDir": resolved_path
                if os.path.isdir(resolved_path)
                else os.path.dirname(resolved_path),
            },
        )

    if include_defaults:
        templates.extend(_load_templates_from_dir(global_prompts_dir, get_source_info))
        templates.extend(_load_templates_from_dir(project_prompts_dir, get_source_info))

    # 3. Load explicit prompt paths
    for raw_path in prompt_paths:
        resolved_path = resolve_path(raw_path, resolved_cwd, {"trim": True})
        if not os.path.exists(resolved_path):
            continue

        try:
            is_directory = os.path.isdir(resolved_path)
            if is_directory:
                templates.extend(
                    _load_templates_from_dir(resolved_path, get_source_info)
                )
            elif os.path.isfile(resolved_path) and resolved_path.endswith(".md"):
                template = _load_template_from_file(
                    resolved_path, get_source_info(resolved_path)
                )
                if template:
                    templates.append(template)
        except OSError:
            # Ignore read failures
            pass

    return templates


def expand_prompt_template(text: str, templates: list[PromptTemplate]) -> str:
    """Expand a prompt template if it matches a template name.

    Returns the expanded content or the original text if not a template.
    """
    if not text.startswith("/"):
        return text

    match = re.match(r"^/([^\s]+)(?:\s+([\s\S]*))?$", text)
    if not match:
        return text

    template_name = match.group(1)
    args_string = match.group(2) or ""

    template = next((t for t in templates if t["name"] == template_name), None)
    if template:
        args = parse_command_args(args_string)
        return substitute_args(template["content"], args)

    return text
