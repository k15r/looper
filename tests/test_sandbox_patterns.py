"""Unit tests for SandboxEnforcer pattern matching."""

from looper.models import SandboxSettings, ViolationMode
from looper.sandbox import SandboxEnforcer


def _enforcer(cwd: str = "/repo") -> SandboxEnforcer:
    settings = SandboxSettings(
        file_patterns_read=["**/*"],
        file_patterns_write=["./found-patterns.md", "docs/**/*.md", "docs/contributor/**/*"],
    )
    return SandboxEnforcer(settings, ViolationMode.DENY, cwd=cwd)


def test_dot_slash_pattern_matches_relative_path():
    e = _enforcer()
    assert e._matches_file_patterns("found-patterns.md", e.settings.file_patterns_write)


def test_dot_slash_pattern_matches_absolute_path():
    e = _enforcer(cwd="/repo")
    assert e._matches_file_patterns("/repo/found-patterns.md", e.settings.file_patterns_write)


def test_dot_slash_pattern_matches_itself():
    e = _enforcer()
    assert e._matches_file_patterns("./found-patterns.md", e.settings.file_patterns_write)


def test_glob_pattern_matches():
    e = _enforcer()
    assert e._matches_file_patterns("docs/contributor/foo.md", e.settings.file_patterns_write)
    assert e._matches_file_patterns("/repo/docs/contributor/foo.md", e.settings.file_patterns_write)


def test_non_matching_path_denied():
    e = _enforcer()
    assert not e._matches_file_patterns("src/main.go", e.settings.file_patterns_write)
    assert not e._matches_file_patterns("other.md", e.settings.file_patterns_write)
