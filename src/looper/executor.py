"""Run a single iteration via the Claude Agent SDK."""

from __future__ import annotations

import logging
import sys

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
from claude_agent_sdk.types import StreamEvent
from rich.console import Console

from looper.models import AGENT_DONE_MARKER, IterationResult
from looper.sandbox import SandboxEnforcer

logger = logging.getLogger(__name__)
console = Console()

CONTINUATION_PREFIX = (
    "Continue from where you left off. The previous iteration's result was:\n\n"
)

AGENT_DONE_INSTRUCTION = (
    "\n\nWhen you have fully completed the task and there is nothing left to do, "
    f"include the marker {AGENT_DONE_MARKER} at the end of your response. "
    "Only use this marker when the ENTIRE task is done, not after a single step."
)


async def run_iteration(
    prompt: str,
    iteration: int,
    enforcer: SandboxEnforcer,
    cwd: str,
    model: str | None = None,
    previous_result: str | None = None,
    follow: bool = False,
) -> IterationResult:
    """Execute one iteration of the prompt and return the result."""
    full_prompt = prompt + AGENT_DONE_INSTRUCTION

    if previous_result and iteration > 1:
        full_prompt = CONTINUATION_PREFIX + previous_result + "\n\n" + full_prompt

    options = ClaudeAgentOptions(
        allowed_tools=enforcer.settings.tools,
        hooks=enforcer.build_hooks(),
        cwd=cwd,
    )
    if follow:
        options.include_partial_messages = True
    if model:
        options.model = model

    result_text = ""
    in_tool = False

    async for message in query(prompt=full_prompt, options=options):
        if follow and isinstance(message, StreamEvent):
            _handle_stream_event(message, in_tool)
            event = message.event
            event_type = event.get("type")
            if event_type == "content_block_start":
                cb = event.get("content_block", {})
                if cb.get("type") == "tool_use":
                    in_tool = True
            elif event_type == "content_block_stop":
                in_tool = False

        if isinstance(message, ResultMessage):
            result_text = message.result
            if follow:
                sys.stdout.write("\n")
                sys.stdout.flush()
        elif hasattr(message, "result"):
            result_text = message.result

    agent_done = AGENT_DONE_MARKER in result_text

    return IterationResult(
        iteration=iteration,
        result_text=result_text,
        agent_signaled_done=agent_done,
        tool_uses=list(enforcer.audit_log),
    )


def _handle_stream_event(message: StreamEvent, in_tool: bool) -> None:
    """Print streaming events to the terminal."""
    event = message.event
    event_type = event.get("type")

    if event_type == "content_block_start":
        cb = event.get("content_block", {})
        if cb.get("type") == "tool_use":
            tool_name = cb.get("name", "?")
            console.print(f"\n  [dim][bold]{tool_name}[/bold][/dim] ", end="")
    elif event_type == "content_block_delta":
        delta = event.get("delta", {})
        if delta.get("type") == "text_delta" and not in_tool:
            sys.stdout.write(delta.get("text", ""))
            sys.stdout.flush()
        elif delta.get("type") == "input_json_delta" and in_tool:
            console.print(delta.get("partial_json", ""), end="", style="dim")
    elif event_type == "content_block_stop":
        if in_tool:
            console.print(" [green]done[/green]")
