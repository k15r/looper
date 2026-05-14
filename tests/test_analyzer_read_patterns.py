"""Verify read/write permission logic.

- In-repo reads are always allowed (no pattern check needed).
- Out-of-repo reads require explicit file_patterns_read entries.
- Write patterns are detected from prompt references near write verbs.
"""

from __future__ import annotations

import textwrap

import pytest

from looper.analyzer import _patch_from_prompt
from looper.models import SandboxSettings, ViolationMode
from looper.sandbox import SandboxEnforcer


# ---------------------------------------------------------------------------
# Sandbox enforcer: in-repo reads always allowed
# ---------------------------------------------------------------------------


def _enforcer(cwd: str = "/repo", **kwargs) -> SandboxEnforcer:
    settings = SandboxSettings(
        file_patterns_read=kwargs.get("file_patterns_read", []),
        file_patterns_write=kwargs.get("file_patterns_write", ["**/*"]),
    )
    return SandboxEnforcer(settings, ViolationMode.DENY, cwd=cwd)


def _read_input(path: str) -> dict:
    return {
        "tool_name": "Read",
        "tool_input": {"path": path},
    }


class TestInRepoReadsAllowed:
    """Any file inside the repo is readable without explicit patterns."""

    @pytest.mark.asyncio
    async def test_absolute_path_inside_repo(self):
        e = _enforcer(cwd="/repo")
        result = await e.enforce_file_access(_read_input("/repo/src/main.go"), "", None)
        assert result == {}

    @pytest.mark.asyncio
    async def test_relative_path_inside_repo(self):
        e = _enforcer(cwd="/repo")
        result = await e.enforce_file_access(_read_input("src/main.go"), "", None)
        assert result == {}

    @pytest.mark.asyncio
    async def test_deeply_nested_file(self):
        e = _enforcer(cwd="/repo")
        result = await e.enforce_file_access(
            _read_input("/repo/docs/contributor/patterns/foo.md"), "", None
        )
        assert result == {}

    @pytest.mark.asyncio
    async def test_looper_dir_still_denied(self):
        e = _enforcer(cwd="/repo")
        result = await e.enforce_file_access(
            _read_input("/repo/.looper/config.yaml"), "", None
        )
        assert result.get("decision") == "block"


class TestOutOfRepoReadsChecked:
    """Files outside the repo require explicit read patterns."""

    @pytest.mark.asyncio
    async def test_out_of_repo_without_pattern_blocked(self):
        e = _enforcer(cwd="/repo", file_patterns_read=[])
        result = await e.enforce_file_access(_read_input("/etc/passwd"), "", None)
        assert result.get("decision") == "block"

    @pytest.mark.asyncio
    async def test_out_of_repo_with_matching_pattern_allowed(self):
        e = _enforcer(cwd="/repo", file_patterns_read=["/etc/hosts"])
        result = await e.enforce_file_access(_read_input("/etc/hosts"), "", None)
        assert result == {}

    @pytest.mark.asyncio
    async def test_out_of_repo_with_glob_pattern_allowed(self):
        e = _enforcer(cwd="/repo", file_patterns_read=["/other-project/**/*.py"])
        result = await e.enforce_file_access(
            _read_input("/other-project/src/main.py"), "", None
        )
        assert result == {}


# ---------------------------------------------------------------------------
# _patch_from_prompt: write detection still works
# ---------------------------------------------------------------------------


class TestWritePatternDetection:
    """Write verbs near file references still produce write patterns."""

    def test_write_verb_adds_write_pattern(self):
        prompt = "Update `found-patterns.md` with new entries."
        settings = SandboxSettings(tools=["Read", "Glob", "Grep"])
        patched = _patch_from_prompt(settings, prompt, cwd=None)
        assert "found-patterns.md" in patched.file_patterns_write

    def test_write_verb_adds_write_and_edit_tools(self):
        prompt = "Create `docs/guide.md` with usage instructions."
        settings = SandboxSettings(tools=["Read", "Glob", "Grep"])
        patched = _patch_from_prompt(settings, prompt, cwd=None)
        assert "Write" in patched.tools
        assert "Edit" in patched.tools

    def test_no_write_verb_no_write_pattern(self):
        prompt = "Read `config.yaml` and check for errors."
        settings = SandboxSettings(tools=["Read", "Glob", "Grep"])
        patched = _patch_from_prompt(settings, prompt, cwd=None)
        assert "config.yaml" not in patched.file_patterns_write

    def test_dir_ref_near_write_verb(self):
        prompt = "Write documentation to `docs/contributor/patterns/`."
        settings = SandboxSettings(tools=["Read", "Glob", "Grep"])
        patched = _patch_from_prompt(settings, prompt, cwd=None)
        assert any("docs/contributor/patterns" in p for p in patched.file_patterns_write)

    def test_read_patterns_not_modified(self):
        prompt = textwrap.dedent("""\
            Read `config.yaml` and `found-patterns.md`.
            Follow `docs/CLAUDE.md` for style.
        """)
        settings = SandboxSettings(
            tools=["Read", "Glob", "Grep"],
            file_patterns_read=["**/*.go"],
        )
        patched = _patch_from_prompt(settings, prompt, cwd=None)
        assert patched.file_patterns_read == ["**/*.go"]
