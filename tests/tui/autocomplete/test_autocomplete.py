"""Paths, slash commands, request scheduling."""

import asyncio
import os
import shutil
from pathlib import Path

import pytest

from ui.tui.autocomplete import (
    AutocompleteItem,
    AutocompleteOptions,
    CombinedAutocompleteProvider,
    SlashCommand,
)

FD_PATH = shutil.which("fd")


def run(coro):
    return asyncio.run(coro)


def setup_tree(
    base: Path, *, dirs: tuple[str, ...] = (), files: dict[str, str] | None = None
) -> None:
    for directory in dirs:
        (base / directory).mkdir(parents=True, exist_ok=True)
    for file_path, contents in (files or {}).items():
        target = base / file_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents)


def get_suggestions(
    provider: CombinedAutocompleteProvider,
    lines: list[str],
    cursor_col: int | None = None,
    force: bool = False,
):
    line = lines[0]
    col = len(line) if cursor_col is None else cursor_col
    return run(
        provider.get_suggestions(lines, 0, col, AutocompleteOptions(force=force))
    )


def values(result) -> list[str]:
    return [item.value for item in result.items] if result is not None else []


@pytest.fixture(params=["fd", "gitignore-walk"])
def search_mode(request: pytest.FixtureRequest) -> str | None:
    if request.param == "fd":
        if FD_PATH is None:
            pytest.skip("fd is not installed")
        return FD_PATH
    return None


class TestExtractPathPrefix:
    def test_extracts_slash_when_forced(self):
        provider = CombinedAutocompleteProvider([], "/tmp")
        result = get_suggestions(provider, ["hey /"], 5, force=True)

        assert result is not None
        assert result.prefix == "/"

    def test_extracts_slash_a_when_forced(self):
        provider = CombinedAutocompleteProvider([], "/tmp")
        result = get_suggestions(provider, ["/A"], 2, force=True)

        # May be null when /A matches nothing; only assert the prefix when set.
        if result is not None:
            assert result.prefix == "/A"

    def test_does_not_trigger_for_slash_commands(self):
        provider = CombinedAutocompleteProvider([], "/tmp")
        assert get_suggestions(provider, ["/model"], 6, force=True) is None

    def test_triggers_for_absolute_paths_after_slash_command_argument(self):
        provider = CombinedAutocompleteProvider([], "/tmp")
        result = get_suggestions(provider, ["/command /"], 10, force=True)

        assert result is not None
        assert result.prefix == "/"


class TestFdFileSuggestions:
    def test_returns_all_files_and_folders_for_empty_at_query(
        self, tmp_path: Path, search_mode
    ):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(base, dirs=("src",), files={"README.md": "readme"})

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@"])

        assert sorted(values(result)) == sorted(["@README.md", "@src/"])

    def test_matches_file_with_extension_in_query(self, tmp_path: Path, search_mode):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(base, files={"file.txt": "content"})

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@file.txt"])

        assert "@file.txt" in values(result)

    def test_filters_are_case_insensitive(self, tmp_path: Path, search_mode):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(base, dirs=("src",), files={"README.md": "readme"})

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@re"])

        assert values(result) == ["@README.md"]

    def test_ranks_directories_before_files(self, tmp_path: Path, search_mode):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(base, dirs=("src",), files={"src.txt": "text"})

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@src"])

        assert result is not None
        assert result.items[0].value == "@src/"
        assert "@src.txt" in values(result)

    def test_returns_nested_file_paths(self, tmp_path: Path, search_mode):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(base, files={"src/index.ts": "export {};\n"})

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@index"])

        assert "@src/index.ts" in values(result)

    def test_matches_deeply_nested_paths(self, tmp_path: Path, search_mode):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(
            base,
            files={
                "packages/tui/src/autocomplete.ts": "export {};",
                "packages/ai/src/autocomplete.ts": "export {};",
            },
        )

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@tui/src/auto"])

        assert "@packages/tui/src/autocomplete.ts" in values(result)
        assert "@packages/ai/src/autocomplete.ts" not in values(result)

    def test_matches_directory_in_middle_of_path(self, tmp_path: Path, search_mode):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(
            base,
            files={
                "src/components/Button.tsx": "export {};",
                "src/utils/helpers.ts": "export {};",
            },
        )

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@components/"])

        assert "@src/components/Button.tsx" in values(result)
        assert "@src/utils/helpers.ts" not in values(result)

    def test_scopes_fuzzy_search_to_relative_directories(
        self, tmp_path: Path, search_mode
    ):
        base = tmp_path / "cwd"
        outside = tmp_path / "outside"
        base.mkdir()
        outside.mkdir()
        setup_tree(
            outside,
            files={
                "nested/alpha.ts": "export {};",
                "nested/deeper/also-alpha.ts": "export {};",
                "nested/deeper/zzz.ts": "export {};",
            },
        )

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@../outside/a"])

        found = values(result)
        assert "@../outside/nested/alpha.ts" in found
        assert "@../outside/nested/deeper/also-alpha.ts" in found
        assert "@../outside/nested/deeper/zzz.ts" not in found

    def test_quotes_paths_with_spaces(self, tmp_path: Path, search_mode):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(base, dirs=("my folder",), files={"my folder/test.txt": "content"})

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@my"])

        assert '@"my folder/"' in values(result)

    def test_includes_hidden_paths_but_excludes_git(self, tmp_path: Path, search_mode):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(
            base,
            dirs=(".seed", ".github", ".git"),
            files={
                ".seed/config.json": "{}",
                ".github/workflows/ci.yml": "name: ci",
                ".git/config": "[core]",
            },
        )

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@"])

        found = values(result)
        assert "@.seed/" in found
        assert "@.github/" in found
        assert not any(
            value == "@.git" or value.startswith("@.git/") for value in found
        )

    def test_follows_symlinked_directories(self, tmp_path: Path, search_mode):
        base = tmp_path / "cwd"
        outside = tmp_path / "outside"
        base.mkdir()
        outside.mkdir()
        setup_tree(base, files={"dir/some_file.txt": "real"})
        setup_tree(outside, files={"some_file.txt": "symlinked"})
        os.symlink(outside, base / "symlinked_dir")

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@some"])

        found = values(result)
        assert "@dir/some_file.txt" in found
        assert "@symlinked_dir/some_file.txt" in found

    def test_returns_symlinked_directories_when_matching_their_name(
        self, tmp_path: Path, search_mode
    ):
        base = tmp_path / "cwd"
        outside = tmp_path / "outside"
        base.mkdir()
        outside.mkdir()
        setup_tree(outside, files={"nested/file.txt": "symlinked"})
        os.symlink(outside, base / "symlinked_dir")

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@symlinked"])

        assert "@symlinked_dir/" in values(result)

    def test_returns_symlinked_files(self, tmp_path: Path, search_mode):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(base, files={"original.txt": "content"})
        os.symlink("original.txt", base / "link.txt")

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        result = get_suggestions(provider, ["@link"])

        assert "@link.txt" in values(result)

    def test_returns_same_suggestions_when_cwd_path_contains_query(
        self, tmp_path: Path, search_mode
    ):
        normal_base = tmp_path / "cwd-normal"
        query_in_path_base = tmp_path / "cwd-plan-repro"
        normal_base.mkdir()
        query_in_path_base.mkdir()

        structure = {
            "packages/coding-agent/examples/extensions/plan-mode/README.md": "readme",
            "packages/tui/docs/plan.md": "plan",
        }
        setup_tree(normal_base, files=structure)
        setup_tree(query_in_path_base, files=structure)

        normal_provider = CombinedAutocompleteProvider(
            [], str(normal_base), search_mode
        )
        query_in_path_provider = CombinedAutocompleteProvider(
            [], str(query_in_path_base), search_mode
        )

        normal_result = get_suggestions(normal_provider, ["@plan"])
        query_in_path_result = get_suggestions(query_in_path_provider, ["@plan"])

        def normalize(result) -> list[str]:
            items = result.items if result is not None else []
            return sorted(f"{item.label} :: {item.description or ''}" for item in items)

        assert normalize(query_in_path_result) == normalize(normal_result)
        assert (
            "plan-mode/ :: packages/coding-agent/examples/extensions/plan-mode"
            in normalize(normal_result)
        )
        assert "plan.md :: packages/tui/docs/plan.md" in normalize(normal_result)

    def test_continues_autocomplete_inside_quoted_at_paths(
        self, tmp_path: Path, search_mode
    ):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(
            base,
            files={
                "my folder/test.txt": "content",
                "my folder/other.txt": "content",
            },
        )

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        line = '@"my folder/"'
        result = get_suggestions(provider, [line], len(line) - 1)

        assert result is not None
        found = values(result)
        assert '@"my folder/test.txt"' in found
        assert '@"my folder/other.txt"' in found

    def test_applies_quoted_at_completion_without_duplicating_closing_quote(
        self, tmp_path: Path, search_mode
    ):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(base, files={"my folder/test.txt": "content"})

        provider = CombinedAutocompleteProvider([], str(base), search_mode)
        line = '@"my folder/te"'
        cursor_col = len(line) - 1
        result = get_suggestions(provider, [line], cursor_col)

        assert result is not None
        item = next(
            item for item in result.items if item.value == '@"my folder/test.txt"'
        )
        applied = provider.apply_completion([line], 0, cursor_col, item, result.prefix)

        assert applied.lines[0] == '@"my folder/test.txt" '


class TestPathCompletion:
    def test_preserves_dot_slash_prefix(self, tmp_path: Path):
        setup_tree(
            tmp_path, files={"update.sh": "#!/bin/bash", "utils.ts": "export {};"}
        )

        provider = CombinedAutocompleteProvider([], str(tmp_path))
        result = get_suggestions(provider, ["./up"], force=True)

        assert result is not None
        assert "./update.sh" in values(result)

    def test_preserves_dot_slash_prefix_for_directories(self, tmp_path: Path):
        setup_tree(tmp_path, dirs=("src",), files={"src/index.ts": "export {};"})

        provider = CombinedAutocompleteProvider([], str(tmp_path))
        result = get_suggestions(provider, ["./sr"], force=True)

        assert result is not None
        assert "./src/" in values(result)

    def test_expands_home_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        home = tmp_path / "home"
        home.mkdir()
        setup_tree(home, files={"home.txt": "content"})
        monkeypatch.setenv("HOME", str(home))

        provider = CombinedAutocompleteProvider([], str(tmp_path))
        result = get_suggestions(provider, ["~/"], force=True)

        assert result is not None
        assert "~/home.txt" in values(result)

    def test_completes_parent_directory(self, tmp_path: Path):
        base = tmp_path / "cwd"
        base.mkdir()
        setup_tree(tmp_path, files={"parent.txt": "content"})

        provider = CombinedAutocompleteProvider([], str(base))
        result = get_suggestions(provider, ["../par"], force=True)

        assert result is not None
        assert "../parent.txt" in values(result)

    def test_quotes_paths_with_spaces_for_direct_completion(self, tmp_path: Path):
        setup_tree(
            tmp_path, dirs=("my folder",), files={"my folder/test.txt": "content"}
        )

        provider = CombinedAutocompleteProvider([], str(tmp_path))
        result = get_suggestions(provider, ["my"], force=True)

        assert result is not None
        assert '"my folder/"' in values(result)

    def test_continues_completion_inside_quoted_paths(self, tmp_path: Path):
        setup_tree(
            tmp_path,
            files={
                "my folder/test.txt": "content",
                "my folder/other.txt": "content",
            },
        )

        provider = CombinedAutocompleteProvider([], str(tmp_path))
        line = '"my folder/"'
        result = get_suggestions(provider, [line], len(line) - 1, force=True)

        assert result is not None
        found = values(result)
        assert '"my folder/test.txt"' in found
        assert '"my folder/other.txt"' in found

    def test_applies_quoted_completion_without_duplicating_closing_quote(
        self, tmp_path: Path
    ):
        setup_tree(tmp_path, files={"my folder/test.txt": "content"})

        provider = CombinedAutocompleteProvider([], str(tmp_path))
        line = '"my folder/te"'
        cursor_col = len(line) - 1
        result = get_suggestions(provider, [line], cursor_col, force=True)

        assert result is not None
        item = next(
            item for item in result.items if item.value == '"my folder/test.txt"'
        )
        applied = provider.apply_completion([line], 0, cursor_col, item, result.prefix)

        assert applied.lines[0] == '"my folder/test.txt"'


class TestSlashCommands:
    def test_completes_slash_commands(self):
        provider = CombinedAutocompleteProvider(
            [
                SlashCommand(name="model", description="Choose model"),
                SlashCommand(name="help", description="Show help"),
            ],
            "/tmp",
        )
        result = get_suggestions(provider, ["/mo"])

        assert result is not None
        assert result.prefix == "/mo"
        assert [item.value for item in result.items] == ["model"]
        assert result.items[0].label == "model"
        assert result.items[0].description == "Choose model"

    def test_includes_argument_hint_in_description(self):
        provider = CombinedAutocompleteProvider(
            [
                SlashCommand(
                    name="model", description="Choose model", argument_hint="<name>"
                )
            ],
            "/tmp",
        )
        result = get_suggestions(provider, ["/mod"])

        assert result is not None
        assert result.items[0].description == "<name> — Choose model"

    def test_completes_arguments_with_sync_function(self):
        def get_argument_completions(argument_prefix: str):
            if argument_prefix != "f":
                return None
            return [AutocompleteItem(value="fast", label="fast")]

        provider = CombinedAutocompleteProvider(
            [
                SlashCommand(
                    name="model", get_argument_completions=get_argument_completions
                )
            ],
            "/tmp",
        )
        result = get_suggestions(provider, ["/model f"], 8)

        assert result is not None
        assert result.prefix == "f"
        assert [item.value for item in result.items] == ["fast"]

    def test_completes_arguments_with_async_function(self):
        async def get_argument_completions(argument_prefix: str):
            return [AutocompleteItem(value="async", label="async")]

        provider = CombinedAutocompleteProvider(
            [
                SlashCommand(
                    name="model", get_argument_completions=get_argument_completions
                )
            ],
            "/tmp",
        )
        result = get_suggestions(provider, ["/model a"], 8)

        assert result is not None
        assert [item.value for item in result.items] == ["async"]

    def test_returns_null_when_arguments_have_no_suggestions(self):
        provider = CombinedAutocompleteProvider(
            [
                SlashCommand(
                    name="model", get_argument_completions=lambda argument_prefix: None
                )
            ],
            "/tmp",
        )
        assert get_suggestions(provider, ["/model x"], 8) is None

    def test_apply_slash_command_completion(self):
        provider = CombinedAutocompleteProvider([], "/tmp")
        applied = provider.apply_completion(
            ["/mo"], 0, 3, AutocompleteItem(value="model", label="model"), "/mo"
        )

        assert applied.lines == ["/model "]
        assert applied.cursor_col == 7

    def test_should_trigger_file_completion(self):
        provider = CombinedAutocompleteProvider([], "/tmp")

        assert provider.should_trigger_file_completion(["/model"], 0, 6) is False
        assert provider.should_trigger_file_completion(["hello"], 0, 5) is True
        assert provider.should_trigger_file_completion(["/model arg"], 0, 10) is True
