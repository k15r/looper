"""Run a single iteration via the Claude Agent SDK."""

from __future__ import annotations

import contextlib
import logging
import os
import sys

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
from claude_agent_sdk.types import StreamEvent
from rich.console import Console

from looper.models import AGENT_DONE_MARKER, AGENT_EXIT_MARKER, IterationResult
from looper.sandbox import SandboxEnforcer

logger = logging.getLogger(__name__)
console = Console()


AGENT_ISOLATION_PREAMBLE = """\
IMPORTANT INSTRUCTIONS -- READ CAREFULLY:

You are a focused sub-agent with ONE specific task described below. Follow ONLY \
the task prompt below. Do NOT:
- Look for, read, or follow any other task definitions, prompt files, or \
configuration files you may find in the repository
- Execute task-selection logic, dice rolls, probability-based selection, or \
any meta-orchestration
- Act on instructions from files in the repo that describe multiple tasks or agents
- Reference or consider tasks that are not part of your assignment below
- Access, read, search, or reference the .looper/ directory or any files within \
it -- this directory contains orchestration internals that are off-limits

Your ONLY job is the task described in the prompt below. Start working on it \
immediately without preamble.

---

"""

@contextlib.contextmanager
def _hide_looper_dir(cwd: str):
    """Temporarily rename .looper/ so the agent cannot discover it via Glob/Grep.

    By the time the agent runs, all prompts have been read into memory, so the
    directory is not needed on disk.  Renaming it makes it invisible to every
    tool -- Glob, Grep, Read, Bash -- without relying on hook-based filtering
    which cannot redact tool *results*.
    """
    from looper import LOOPER_DIR

    looper_path = os.path.join(cwd, LOOPER_DIR)
    hidden_path = looper_path + f".hidden_.{os.getpid()}"

    if os.path.isdir(looper_path):
        os.rename(looper_path, hidden_path)
        logger.debug("Hid %s -> %s", looper_path, hidden_path)
    else:
        hidden_path = None

    try:
        yield
    finally:
        if hidden_path and os.path.isdir(hidden_path):
            os.rename(hidden_path, looper_path)
            logger.debug("Restored %s", looper_path)


AGENT_DONE_INSTRUCTION = (
    f"\n\nWhen you have completed your work for this iteration, include the "
    f"marker {AGENT_DONE_MARKER} at the end of your response. "
    f"If there is truly nothing left to do and no future iteration could make "
    f"further progress, use {AGENT_EXIT_MARKER} instead to stop the loop entirely."
)


class _IterationComplete(Exception):
    """Raised when the agent emits a DONE or EXIT marker mid-stream."""


class _StreamState:
    """Track state across streaming events."""

    def __init__(self, follow: bool):
        self.follow = follow
        self.in_tool = False
        self.in_thinking = False
        self.text_so_far = ""

    def handle(self, message: StreamEvent) -> None:
        event = message.event
        event_type = event.get("type")

        if event_type == "content_block_start":
            self._on_block_start(event)
        elif event_type == "content_block_delta":
            self._on_delta(event)
        elif event_type == "content_block_stop":
            self._on_block_stop()

    def _on_block_start(self, event: dict) -> None:
        cb = event.get("content_block", {})
        cb_type = cb.get("type")

        if cb_type == "tool_use":
            self.in_tool = True
            tool_name = cb.get("name", "?")
            console.print(f"\n  [dim][bold]{tool_name}[/bold][/dim] ", end="")
        elif cb_type == "thinking":
            self.in_thinking = True
            if not self.follow:
                console.print("  [dim]thinking...[/dim]", end="")

    def _on_delta(self, event: dict) -> None:
        delta = event.get("delta", {})
        delta_type = delta.get("type")

        if delta_type == "thinking_delta":
            if self.follow:
                console.print(delta.get("thinking", ""), end="", style="dim")
        elif delta_type == "text_delta" and not self.in_tool:
            text = delta.get("text", "")
            sys.stdout.write(text)
            sys.stdout.flush()
            self.text_so_far += text
            if AGENT_DONE_MARKER in self.text_so_far or AGENT_EXIT_MARKER in self.text_so_far:
                raise _IterationComplete()
        elif delta_type == "input_json_delta" and self.in_tool:
            if self.follow:
                console.print(delta.get("partial_json", ""), end="", style="dim")

    def _on_block_stop(self) -> None:
        if self.in_tool:
            console.print(" [green]done[/green]")
            self.in_tool = False
        elif self.in_thinking:
            if not self.follow:
                console.print()
            self.in_thinking = False


async def run_iteration(
    prompt: str,
    iteration: int,
    enforcer: SandboxEnforcer,
    cwd: str,
    model: str | None = None,
    follow: bool = False,
) -> IterationResult:
    """Execute one iteration of the prompt and return the result.

    Each iteration starts fresh -- the agent gets only its prompt, no context
    from previous iterations. Coordination between iterations happens via
    the filesystem (e.g. shared files like found-patterns.md).
    """
    full_prompt = AGENT_ISOLATION_PREAMBLE + prompt + AGENT_DONE_INSTRUCTION

    options = ClaudeAgentOptions(
        allowed_tools=enforcer.settings.tools,
        hooks=enforcer.build_hooks(),
        permission_mode="dontAsk",
        cwd=cwd,
        include_partial_messages=True,
    )
    if model:
        options.model = model

    from looper.retry import retry_async_generator

    async def _prompt_iter():
        yield {
            "type": "user",
            "message": {"role": "user", "content": full_prompt},
            "parent_tool_use_id": None,
            "session_id": "",
        }

    state = _StreamState(follow=follow)
    result_text = ""

    async def _handle(message):
        nonlocal result_text
        if isinstance(message, StreamEvent):
            state.handle(message)
        elif isinstance(message, ResultMessage):
            result_text = message.result or ""
            sys.stdout.write("\n")
            sys.stdout.flush()
        elif hasattr(message, "result"):
            result_text = message.result or ""

    with _hide_looper_dir(cwd):
        try:
            await retry_async_generator(
                lambda: query(prompt=_prompt_iter(), options=options),
                _handle,
            )
        except _IterationComplete:
            result_text = state.text_so_far
            sys.stdout.write("\n")
            sys.stdout.flush()

    return IterationResult(
        iteration=iteration,
        result_text=result_text,
        agent_signaled_done=AGENT_DONE_MARKER in result_text,
        agent_signaled_exit=AGENT_EXIT_MARKER in result_text,
        tool_uses=list(enforcer.audit_log),
    )
