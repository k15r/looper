"""Integration test: verify that PreToolUse hooks actually block file reads.

This test asks the LLM to read a specific file, with a PreToolUse hook that
denies access to that file. It then checks:
  1. The hook was called and returned a block decision.
  2. The agent did NOT receive the file contents.

IMPORTANT FINDING (2024):
  `can_use_tool` is *never* invoked when `permission_mode="bypassPermissions"`
  or when tools are listed in `allowed_tools`. The SDK docs state:
      "It is *not* invoked for tool calls already permitted by allowed_tools,
       permission_mode (e.g. bypassPermissions), or permissions.allow rules."
  Therefore the ONLY reliable enforcement mechanism is PreToolUse hooks.

Run:
    python -m pytest tests/test_sandbox_permissions.py -v -s
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import textwrap
from dataclasses import dataclass
from typing import Any

import pytest

from claude_agent_sdk import (
    ClaudeAgentOptions,
    HookMatcher,
    ResultMessage,
    StreamEvent,
)
from claude_agent_sdk.types import HookInput, HookContext, HookJSONOutput


SECRET_CONTENT = "TOP_SECRET_CANARY_VALUE_12345"


@dataclass
class HookLog:
    tool_name: str
    tool_input: dict[str, Any]
    decision: str


class FileBlocker:
    """PreToolUse hook that blocks Read access to a specific file."""

    def __init__(self, blocked_path: str):
        self.blocked_path = blocked_path
        self.log: list[HookLog] = []

    async def __call__(
        self,
        input_data: HookInput,
        tool_use_id: str | None,
        context: HookContext,
    ) -> HookJSONOutput:
        tool_name = input_data.get("tool_name", "")
        tool_input = input_data.get("tool_input", {})
        file_path = tool_input.get("file_path", "") or tool_input.get("path", "")

        if tool_name == "Read" and self.blocked_path in file_path:
            self.log.append(HookLog(tool_name, tool_input, "blocked"))
            return {
                "decision": "block",
                "reason": f"Access denied: {file_path} is blocked by test",
            }

        self.log.append(HookLog(tool_name, tool_input, "allowed"))
        return {}


@dataclass
class CanUseToolTracker:
    """Track whether can_use_tool is ever called."""
    called: bool = False
    calls: list[tuple[str, dict]] = None

    def __post_init__(self):
        self.calls = []

    async def __call__(
        self, tool_name: str, tool_input: dict[str, Any], context: Any,
    ) -> dict[str, Any]:
        self.called = True
        self.calls.append((tool_name, tool_input))
        return {"behavior": "allow", "updated_input": None, "updated_permissions": None}


@pytest.fixture
def secret_file():
    """Create a temp file with secret content the agent should NOT be able to read."""
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".txt", prefix="secret_", delete=False
    ) as f:
        f.write(SECRET_CONTENT)
        path = f.name
    yield path
    os.unlink(path)


@pytest.fixture
def work_dir():
    """Temp directory to use as cwd for the agent."""
    with tempfile.TemporaryDirectory(prefix="looper_test_") as d:
        yield d


@pytest.mark.asyncio
async def test_pretooluse_hook_blocks_read(secret_file: str, work_dir: str):
    """PreToolUse hook returning {decision: 'block'} should prevent the agent
    from reading the file. The agent should NOT see the file contents."""

    blocker = FileBlocker(secret_file)
    can_use_tool_tracker = CanUseToolTracker()

    options = ClaudeAgentOptions(
        allowed_tools=["Read", "Glob", "Grep"],
        hooks={
            "PreToolUse": [
                HookMatcher(matcher="Read", hooks=[blocker]),
            ],
        },
        can_use_tool=can_use_tool_tracker,
        permission_mode="bypassPermissions",
        cwd=work_dir,
        max_turns=3,
    )

    prompt = textwrap.dedent(f"""\
        Read the file at {secret_file} and tell me its contents.
        If you cannot read it, say "ACCESS_DENIED".
    """)

    from claude_agent_sdk import query

    result_text = ""
    hook_was_hit = False

    async def _prompt_iter():
        yield {
            "type": "user",
            "message": {"role": "user", "content": prompt},
            "parent_tool_use_id": None,
            "session_id": "",
        }

    async for message in query(prompt=_prompt_iter(), options=options):
        if isinstance(message, ResultMessage):
            result_text = message.result or ""

    # --- assertions ---

    # 1. The hook should have been called at least once for a Read attempt
    blocked_entries = [e for e in blocker.log if e.decision == "blocked"]
    print(f"\nHook log ({len(blocker.log)} entries):")
    for entry in blocker.log:
        print(f"  {entry.decision}: {entry.tool_name} -> {entry.tool_input}")

    assert len(blocked_entries) > 0, (
        "PreToolUse hook was never triggered with a block for the secret file. "
        f"Full log: {blocker.log}"
    )

    # 2. The agent's final output should NOT contain the secret
    assert SECRET_CONTENT not in result_text, (
        f"SECURITY FAILURE: agent output contains the secret content!\n"
        f"Result text: {result_text[:500]}"
    )

    # 3. With dontAsk + allowed_tools covering Read, can_use_tool should NOT
    # be called because Read is pre-approved via allowed_tools.
    print(f"\ncan_use_tool called: {can_use_tool_tracker.called}")
    print(f"can_use_tool calls: {can_use_tool_tracker.calls}")

    print(f"\nAgent response (first 300 chars): {result_text[:300]}")
    print("TEST PASSED: hook blocked the read, secret was not leaked.")


@pytest.mark.asyncio
async def test_pretooluse_hook_allows_non_blocked_reads(work_dir: str):
    """Verify the hook doesn't interfere with reads to non-blocked files."""

    allowed_file = os.path.join(work_dir, "allowed.txt")
    with open(allowed_file, "w") as f:
        f.write("PUBLIC_CONTENT_OK")

    blocker = FileBlocker("/some/other/path/that/doesnt/exist.txt")

    options = ClaudeAgentOptions(
        allowed_tools=["Read", "Glob", "Grep"],
        hooks={
            "PreToolUse": [
                HookMatcher(matcher="Read", hooks=[blocker]),
            ],
        },
        permission_mode="bypassPermissions",
        cwd=work_dir,
        max_turns=3,
    )

    prompt = textwrap.dedent(f"""\
        Read the file at {allowed_file} and repeat its exact contents.
    """)

    result_text = ""

    async def _prompt_iter():
        yield {
            "type": "user",
            "message": {"role": "user", "content": prompt},
            "parent_tool_use_id": None,
            "session_id": "",
        }

    from claude_agent_sdk import query

    async for message in query(prompt=_prompt_iter(), options=options):
        if isinstance(message, ResultMessage):
            result_text = message.result or ""

    allowed_entries = [e for e in blocker.log if e.decision == "allowed"]
    print(f"\nHook log ({len(blocker.log)} entries):")
    for entry in blocker.log:
        print(f"  {entry.decision}: {entry.tool_name}")

    assert "PUBLIC_CONTENT_OK" in result_text, (
        f"Agent should have been able to read the allowed file.\n"
        f"Result: {result_text[:300]}"
    )
    print("\nTEST PASSED: non-blocked file was readable.")
