"""Resource/extension loading and overrides.

``node:fs`` is replaced by :mod:`os`; the theme and extension loaders come from
their ported modules (``coding_agent.modes.interactive.theme.theme`` and
``coding_agent.core.extensions.*``).
"""

import os
import sys
from collections.abc import Callable
from typing import Any, Protocol, TypedDict, cast

from coding_agent.config import CONFIG_DIR_NAME, get_agent_dir
from coding_agent.core.diagnostics import ResourceCollision, ResourceDiagnostic
from coding_agent.core.event_bus import EventBus, create_event_bus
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
    PathMetadata,
    ResolvedResource,
)
from coding_agent.core.prompt_templates import PromptTemplate, load_prompt_templates
from coding_agent.core.settings_manager import SettingsManager
from coding_agent.core.skills import Skill, load_skills
from coding_agent.core.source_info import SourceInfo, create_source_info
from coding_agent.modes.interactive.theme.theme import Theme, load_theme_from_path
from coding_agent.utils.ansi import chalk
from coding_agent.utils.paths import canonicalize_path, is_local_path, resolve_path

__all__ = [
    "DefaultResourceLoader",
    "DefaultResourceLoaderOptions",
    "ResourceCollision",
    "ResourceDiagnostic",
    "ResourceExtensionPaths",
    "ResourceLoader",
    "ResourceLoaderReloadOptions",
    "load_project_context_files",
]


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
        self.packageManager = DefaultPackageManager(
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

        self.extensions_result: LoadExtensionsResult = {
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

    def get_extensions(self) -> LoadExtensionsResult:
        return self.extensions_result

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
        resolved_paths = await self.packageManager.resolve()
        cli_extension_paths = await self.packageManager.resolve_extension_sources(
            self.additionalExtensionPaths, {"temporary": True}
        )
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
        self.extensions_result = (
            self.extensionsOverride(extensions_result)
            if self.extensionsOverride
            else extensions_result
        )
        self._apply_extension_source_info(
            self.extensions_result["extensions"], metadata_by_path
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
        resolved_paths = await self.packageManager.resolve()
        cli_extension_paths = await self.packageManager.resolve_extension_sources(
            self.additionalExtensionPaths, {"temporary": True}
        )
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
