"""coding_agent.utils.ignore 的测试。"""

from coding_agent.utils.ignore import IgnoreMatcher


class TestIgnoreMatcher:
    def test_basename_pattern_matches_nested_paths(self) -> None:
        matcher = IgnoreMatcher()
        matcher.add(["*.log"])
        assert matcher.ignores("a.log")
        assert matcher.ignores("sub/a.log")
        assert not matcher.ignores("a.txt")

    def test_negation_restores_path(self) -> None:
        matcher = IgnoreMatcher()
        matcher.add(["dist/", "!dist/keep.txt"])
        assert matcher.ignores("dist/a.txt")
        assert not matcher.ignores("dist/keep.txt")

    def test_anchored_pattern_only_matches_from_root(self) -> None:
        matcher = IgnoreMatcher()
        matcher.add(["/root.txt"])
        assert matcher.ignores("root.txt")
        assert not matcher.ignores("sub/root.txt")

    def test_directory_pattern_matches_contents(self) -> None:
        matcher = IgnoreMatcher()
        matcher.add(["build/"])
        assert matcher.ignores("build")
        assert matcher.ignores("build/output.txt")
        assert matcher.ignores("src/build/output.txt")
        assert not matcher.ignores("builder")

    def test_glob_wildcards(self) -> None:
        matcher = IgnoreMatcher()
        matcher.add(["logs/**/tmp?.log", "file[0-9].txt"])
        assert matcher.ignores("logs/tmp1.log")
        assert matcher.ignores("logs/a/b/tmp2.log")
        assert matcher.ignores("file7.txt")
        assert not matcher.ignores("filex.txt")

    def test_comment_and_blank_patterns_are_skipped(self) -> None:
        matcher = IgnoreMatcher()
        matcher.add(["# comment", "", "*.tmp"])
        assert matcher.ignores("a.tmp")
        assert not matcher.ignores("# comment")
