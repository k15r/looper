"""Run a single iteration via the Claude Agent SDK."""

from __future__ import annotations

import logging

from claude_agent_sdk import ClaudeAgentOptions, query

from looper.models import AGENT_DONE_MARKER, IterationResult, SandboxSettings
from looper.sandbox import SandboxEnforcer

logger = logging.getLogger(__name__)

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
    sandbox: SandboxSettings,
    enforcer: SandboxEnforcer,
    cwd: str,
    model: str | None = None,
    previous_result: str | None = None,
) -> IterationResult:
    """Execute one iteration of the prompt and return the result."""
    full_prompt = prompt + AGENT_DONE_INSTRUCTION

    if previous_result and iteration > 1:
        full_prompt = CONTINUATION_PREFIX + previous_result + "\n\n" + full_prompt

    options = ClaudeAgentOptions(
        allowed_tools=sandbox.tools,
        hooks=enforcer.build_hooks(),
        cwd=cwd,
    )
    if model:
        options.model = model

    result_text = ""
    async for message in query(prompt=full_prompt, options=options):
        if hasattr(message, "result"):
            result_text = message.result

    agent_done = AGENT_DONE_MARKER in result_text

    return IterationResult(
        iteration=iteration,
        result_text=result_text,
        agent_signaled_done=agent_done,
        tool_uses=list(enforcer.audit_log),
    )
