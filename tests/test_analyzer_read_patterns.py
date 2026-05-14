"""Verify that _patch_from_prompt adds explicitly mentioned files to read patterns.

Uses real prompts from consumption-reporter/.looper/prompts/ as test cases.
The prompts reference docs/CLAUDE.md, found-patterns.md, and
docs/contributor/patterns/ — all must end up readable.
"""

from __future__ import annotations

import os
import textwrap

import pytest

from looper.analyzer import _patch_from_prompt
from looper.models import SandboxSettings

CONSUMPTION_REPORTER = (
    "/Users/D064028/SAPDevelop/src/github.tools.sap/kyma/consumption-reporter"
)
PROMPTS_DIR = os.path.join(CONSUMPTION_REPORTER, ".looper/prompts")


def _load_prompt(name: str) -> str:
    path = os.path.join(PROMPTS_DIR, name)
    if not os.path.exists(path):
        pytest.skip(f"Prompt file not available: {path}")
    with open(path) as f:
        return f.read()


def _default_settings() -> SandboxSettings:
    """Mimics the LLM returning a minimal sandbox with no explicit read patterns."""
    return SandboxSettings(
        tools=["Read", "Glob", "Grep"],
        file_patterns_read=["**/*.go"],
        file_patterns_write=[],
    )


class TestClaudeMdReadable:
    """Prompts that reference docs/CLAUDE.md must make it readable."""

    @pytest.mark.parametrize("prompt_file", [
        "pattern-documentation.md",
        "documentation-improvement.md",
        "validation.md",
    ])
    def test_docs_claude_md_in_read_patterns(self, prompt_file: str):
        prompt = _load_prompt(prompt_file)
        settings = _default_settings()
        patched = _patch_from_prompt(settings, prompt, cwd=CONSUMPTION_REPORTER)

        readable = patched.file_patterns_read
        assert any("CLAUDE.md" in p for p in readable), (
            f"docs/CLAUDE.md not found in read patterns after patching {prompt_file}.\n"
            f"Read patterns: {readable}"
        )


class TestFoundPatternsMdReadable:
    """Prompts that reference found-patterns.md must make it readable."""

    @pytest.mark.parametrize("prompt_file", [
        "pattern-discovery.md",
        "pattern-documentation.md",
        "pattern-prioritization.md",
        "validation.md",
    ])
    def test_found_patterns_md_in_read_patterns(self, prompt_file: str):
        prompt = _load_prompt(prompt_file)
        settings = _default_settings()
        patched = _patch_from_prompt(settings, prompt, cwd=CONSUMPTION_REPORTER)

        readable = patched.file_patterns_read
        assert "found-patterns.md" in readable, (
            f"found-patterns.md not found in read patterns after patching {prompt_file}.\n"
            f"Read patterns: {readable}"
        )


class TestDirRefsReadable:
    """Prompts that reference directories must make them readable."""

    def test_docs_contributor_patterns_readable(self):
        prompt = _load_prompt("pattern-documentation.md")
        settings = _default_settings()
        patched = _patch_from_prompt(settings, prompt, cwd=CONSUMPTION_REPORTER)

        readable = patched.file_patterns_read
        assert any("docs/contributor/patterns" in p for p in readable), (
            f"docs/contributor/patterns/ not found in read patterns.\n"
            f"Read patterns: {readable}"
        )


class TestReadPatternsWithoutCwd:
    """Without cwd, all mentioned files should be added unconditionally."""

    def test_all_file_refs_added_without_cwd(self):
        prompt = textwrap.dedent("""\
            Read `config.yaml` and `found-patterns.md`.
            Follow `docs/CLAUDE.md` for style.
            Check files in `docs/contributor/patterns/`.
        """)
        settings = _default_settings()
        patched = _patch_from_prompt(settings, prompt, cwd=None)

        readable = patched.file_patterns_read
        assert "config.yaml" in readable
        assert "found-patterns.md" in readable
        assert "docs/CLAUDE.md" in readable
        assert any("docs/contributor/patterns" in p for p in readable)
