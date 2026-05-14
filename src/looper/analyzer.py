"""Analyze a user prompt and suggest sandbox settings."""

from __future__ import annotations

import json
import logging

from looper.client import get_anthropic_client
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
    """Send the prompt to Claude for sandbox analysis and return suggested settings.

    Uses the Anthropic client directly (not the Agent SDK) since this is a
    simple prompt -> JSON call with no tool use.
    """
    client = get_anthropic_client()

    response = client.messages.create(
        model=model or "claude-sonnet-4-20250514",
        max_tokens=1024,
        system=ANALYSIS_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": prompt}],
    )

    result_text = response.content[0].text if response.content else ""
    return _parse_settings(result_text)


SPLIT_SYSTEM_PROMPT = """\
You are a task decomposition expert for an autonomous coding agent system.

Given a user's task prompt, split it into independent sub-tasks that can be \
performed by separate agents in a loop. Each agent will be activated randomly \
based on a probability weight.

Respond with ONLY a JSON array (no markdown fences) where each element is:

{
  "name": "short-kebab-case-name",
  "prompt": "A complete, self-contained prompt for this sub-agent. Rephrase \
the relevant portion of the original prompt so the agent can work independently \
without seeing the other agents' prompts.",
  "suggested_weight": 1
}

Rules:
- Each sub-agent prompt must be fully self-contained and actionable on its own.
- Split by logical concern (e.g. documentation vs testing vs refactoring).
- Use suggested_weight to indicate relative importance (higher = more likely).
- Aim for 2-5 agents. Don't over-split simple tasks.
- Preserve all relevant context from the original prompt in each sub-prompt.
"""


def split_prompt(prompt: str, model: str | None = None) -> list[dict]:
    """Ask Claude to decompose a prompt into sub-agent definitions.

    Returns a list of dicts with keys: name, prompt, suggested_weight.
    """
    client = get_anthropic_client()

    response = client.messages.create(
        model=model or "claude-sonnet-4-20250514",
        max_tokens=4096,
        system=SPLIT_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": prompt}],
    )

    raw = response.content[0].text if response.content else "[]"
    return _parse_split(raw)


def _parse_split(raw: str) -> list[dict]:
    """Parse Claude's JSON array of sub-agent definitions."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
    if raw.endswith("```"):
        raw = raw[: raw.rfind("```")]

    try:
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("Expected a JSON array")
        return data
    except (json.JSONDecodeError, ValueError) as exc:
        logger.warning("Failed to parse split response: %s", exc)
        return []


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
