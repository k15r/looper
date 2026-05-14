"""Analyze a user prompt and suggest sandbox settings."""

from __future__ import annotations

import json
import logging

from claude_agent_sdk import ClaudeAgentOptions, query

from looper.models import SandboxSettings

logger = logging.getLogger(__name__)

ANALYSIS_SYSTEM_PROMPT = """\
You are a security analyzer for an autonomous coding agent.

Given a user's task prompt, determine the minimum set of permissions the agent \
needs. Respond with ONLY a JSON object (no markdown fences) matching this schema:

{
  "tools": ["Read", "Write", ...],
  "file_patterns_read": ["src/**/*.py", ...],
  "file_patterns_write": ["src/**/*.py", ...],
  "bash_allow_list": ["pytest", "ruff check", ...],
  "network": false,
  "risk_assessment": "Brief explanation of what this prompt does and its risk level."
}

Available tools: Read, Write, Edit, Bash, Glob, Grep, WebSearch, WebFetch.

Rules:
- Only include tools the task actually requires.
- File patterns should be as narrow as possible.
- bash_allow_list entries are prefix-matched (e.g. "pytest" allows "pytest -v").
- Set network to true only if the task explicitly needs web access.
- Always include Read, Glob, Grep as they are safe read-only tools.
- Be conservative: when in doubt, leave it out.
"""


async def analyze_prompt(prompt: str, model: str | None = None) -> SandboxSettings:
    """Send the prompt to Claude for sandbox analysis and return suggested settings."""
    options = ClaudeAgentOptions(
        allowed_tools=[],
        system_prompt=ANALYSIS_SYSTEM_PROMPT,
    )
    if model:
        options.model = model

    result_text = ""
    async for message in query(prompt=prompt, options=options):
        if hasattr(message, "result"):
            result_text = message.result

    return _parse_settings(result_text)


def _parse_settings(raw: str) -> SandboxSettings:
    """Parse Claude's JSON response into SandboxSettings, with fallback defaults."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
    if raw.endswith("```"):
        raw = raw[: raw.rfind("```")]

    try:
        data = json.loads(raw)
        return SandboxSettings.model_validate(data)
    except (json.JSONDecodeError, Exception) as exc:
        logger.warning("Failed to parse analyzer response, using defaults: %s", exc)
        return SandboxSettings(risk_assessment=f"Analysis parse failed: {raw[:200]}")
