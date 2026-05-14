"""Analyze a user prompt and suggest sandbox settings."""

from __future__ import annotations

import json
import logging
import re

from looper.client import get_anthropic_client
from looper.models import SandboxSettings

logger = logging.getLogger(__name__)

ANALYSIS_SYSTEM_PROMPT = """\
You are a security analyzer for an autonomous coding agent.

Given a user's task prompt (and optionally a file listing of the working \
directory), determine the COMPLETE set of permissions the agent needs. \
Respond with ONLY a JSON object (no markdown fences) matching this schema:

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
- Always include Read, Glob, Grep as they are safe read-only tools.
- Include Write AND Edit whenever the task creates or modifies files.
- File patterns should be as narrow as practical, but MUST cover all files \
the agent will actually need. Err on the side of including a pattern rather \
than missing one the agent will need.
- bash_allow_list entries are prefix-matched (e.g. "pytest" allows "pytest -v").
- Set network to true only if the task explicitly needs web access.

CRITICAL -- how to detect required permissions:
1. EXPLICIT FILE REFERENCES: every file or directory mentioned by name in the \
prompt MUST appear in file_patterns_read. The agent cannot do its job if it \
cannot read files the prompt tells it to work with. Scan the entire prompt \
for filenames (e.g. "found-patterns.md", "src/utils.py"), paths \
(e.g. "docs/api/"), and glob patterns (e.g. "tests/**/*.py") and add them \
ALL to file_patterns_read. If a write verb is associated with the file, also \
add it to file_patterns_write.
2. IMPLICIT operations: if the prompt says "document", "create", "add", \
"write", "update", "fix", "refactor", "edit", etc., the agent will need \
Write and Edit tools plus appropriate write patterns for the target files.
3. SHARED STATE files: if the prompt references a file that coordinates work \
across iterations (e.g. a queue file, a tracking file, a TODO list, a \
patterns file), the agent MUST have BOTH read AND write access to it.
4. OUTPUT files: if the task produces output (docs, code, configs), include \
write patterns for the output locations.
5. When a file listing is provided, cross-reference it with the prompt to \
identify specific files and directories mentioned or implied. Every match \
MUST be readable.
6. When in doubt, INCLUDE the pattern -- the user will review and can remove \
it. A missing permission causes the agent to fail silently.
"""


def _get_file_tree(cwd: str | None, max_depth: int = 3, max_files: int = 200) -> str:
    """Build a compact file tree listing for the working directory."""
    if not cwd:
        return ""
    import os

    lines: list[str] = []
    base = os.path.abspath(cwd)
    for root, dirs, files in os.walk(base):
        # skip hidden dirs and common noise
        dirs[:] = [
            d for d in dirs
            if not d.startswith(".") and d not in ("node_modules", "__pycache__", ".git", "vendor")
        ]
        depth = root.replace(base, "").count(os.sep)
        if depth >= max_depth:
            dirs.clear()
            continue
        rel = os.path.relpath(root, base)
        if rel == ".":
            rel = ""
        for f in files:
            if f.startswith("."):
                continue
            path = f"{rel}/{f}" if rel else f
            lines.append(path)
            if len(lines) >= max_files:
                lines.append("... (truncated)")
                return "\n".join(lines)
    return "\n".join(lines)


def _pick_analysis_model() -> str:
    """Pick a fast/cheap model for analysis from the available models."""
    models = _fetch_available_models()
    if models:
        # prefer haiku variants (cheapest), then sonnet, then whatever is first
        for keyword in ("haiku", "sonnet"):
            for m in models:
                if keyword in m.lower():
                    return m
        return models[0]
    return "claude-sonnet-4-20250514"


async def analyze_prompt(
    prompt: str, model: str | None = None, cwd: str | None = None,
) -> SandboxSettings:
    """Send the prompt to Claude for sandbox analysis and return suggested settings.

    Uses the Anthropic client directly (not the Agent SDK) since this is a
    simple prompt -> JSON call with no tool use.  Always picks a fast/cheap
    model for analysis rather than using the agent's own model.
    """
    from looper.retry import retry_sync

    client = get_anthropic_client()
    analysis_model = model or _pick_analysis_model()

    user_content = prompt
    file_tree = _get_file_tree(cwd)
    if file_tree:
        user_content += (
            "\n\n---\n\nFile listing of the working directory:\n\n"
            + file_tree
        )

    logger.info("Sandbox analysis using model: %s", analysis_model)

    response = retry_sync(
        client.messages.create,
        model=analysis_model,
        max_tokens=1024,
        system=ANALYSIS_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_content}],
    )

    result_text = response.content[0].text if response.content else ""
    settings = _parse_settings(result_text)
    return _patch_from_prompt(settings, prompt, cwd)


# ---------------------------------------------------------------------------
# Deterministic prompt scanning -- catches what the LLM misses
# ---------------------------------------------------------------------------

_WRITE_VERBS = re.compile(
    r"\b(create|write|update|add|append|modify|edit|remove|delete|fix|refactor|"
    r"document|generate|produce|output|save|store|record|log|track|maintain)\b",
    re.IGNORECASE,
)

_FILE_REF = re.compile(
    r"(?:^|[\s\"`'(,])("
    r"[a-zA-Z0-9_\-./]+\.(?:md|txt|yaml|yml|json|toml|py|go|js|ts|rs|sh|cfg|ini|csv)"
    r")(?:[\s\"`'),.]|$)",
    re.MULTILINE,
)

_DIR_REF = re.compile(
    r"(?:^|[\s\"`'(,])("
    r"[a-zA-Z0-9_\-]+(?:/[a-zA-Z0-9_\-]+)+/?"
    r")(?:[\s\"`'),.]|$)",
    re.MULTILINE,
)


def _patch_from_prompt(
    settings: SandboxSettings, prompt: str, cwd: str | None,
) -> SandboxSettings:
    """Scan the prompt for file references and ensure the sandbox covers them.

    Every explicitly mentioned file or directory is guaranteed readable.
    Files near write verbs also get write access.
    """
    import os

    file_refs = set(_FILE_REF.findall(prompt))
    dir_refs = set(_DIR_REF.findall(prompt))

    real_files: set[str] = set()
    real_dirs: set[str] = set()
    if cwd:
        for ref in file_refs:
            if os.path.exists(os.path.join(cwd, ref)):
                real_files.add(ref)
        for ref in dir_refs:
            if os.path.isdir(os.path.join(cwd, ref)):
                real_dirs.add(ref)

    # --- ensure every mentioned file/dir is readable ---
    read_patterns_to_add: list[str] = []
    for ref in file_refs:
        if ref in real_files or not cwd:
            read_patterns_to_add.append(ref)
    for ref in dir_refs:
        if ref in real_dirs or not cwd:
            d = ref.rstrip("/")
            read_patterns_to_add.append(f"{d}/**")

    for pat in read_patterns_to_add:
        if pat not in settings.file_patterns_read:
            settings.file_patterns_read.append(pat)

    # --- files near write verbs also need write access ---
    has_write_intent = bool(_WRITE_VERBS.search(prompt))
    needs_write_tool = False
    write_patterns_to_add: list[str] = []

    if has_write_intent:
        for ref in file_refs:
            for m in re.finditer(re.escape(ref), prompt):
                context = prompt[max(0, m.start() - 100) : m.end() + 100]
                if _WRITE_VERBS.search(context):
                    if ref in real_files or not cwd:
                        write_patterns_to_add.append(ref)
                    needs_write_tool = True
                    break

        for ref in dir_refs:
            for m in re.finditer(re.escape(ref), prompt):
                context = prompt[max(0, m.start() - 100) : m.end() + 100]
                if _WRITE_VERBS.search(context):
                    d = ref.rstrip("/")
                    write_patterns_to_add.append(f"{d}/**")
                    needs_write_tool = True
                    break

    if needs_write_tool:
        for tool in ("Write", "Edit"):
            if tool not in settings.tools:
                settings.tools.append(tool)

    for pat in write_patterns_to_add:
        if pat not in settings.file_patterns_write:
            settings.file_patterns_write.append(pat)

    return settings


SPLIT_SYSTEM_PROMPT = """\
You are a task decomposition expert for an autonomous coding agent system.

Given a user's task prompt, split it into independent sub-tasks that can be \
performed by separate agents in a loop. Each agent will be activated randomly \
based on a probability weight.

IMPORTANT -- analyze the prompt structure carefully before splitting:

1. IDENTIFY SHARED CONTEXT: Look for general sections, preambles, style guides, \
constraints, repository descriptions, file conventions, or any instructions that \
apply across ALL tasks. These are typically marked with headings like "# General", \
"# Context", "# Rules", "# Style Guide", etc., or appear at the top of the prompt \
before task-specific sections.

2. IDENTIFY TASK-SPECIFIC SECTIONS: Find the distinct tasks, goals, or concerns \
that can be split into separate agents.

3. COMPOSE SUB-PROMPTS: For EVERY sub-agent prompt, you MUST:
   - Include the FULL shared context / general section verbatim or faithfully \
rephrased at the top of the sub-prompt
   - Then append the task-specific instructions for that agent
   - The result must be a complete, self-contained prompt that makes sense on \
its own without any other context
   - You MAY improve, clarify, or restructure the prompt language to make each \
sub-prompt clearer, more precise, and more effective for an autonomous agent. \
Fix ambiguities, add missing details you can infer, tighten instructions, and \
remove unnecessary filler -- but preserve the original intent and requirements

4. SUGGEST A MODEL for each sub-agent based on task complexity:
   - Use a smaller/faster model for simple, repetitive, or mechanical tasks \
(e.g. linting, formatting, simple docs)
   - Use a larger/more capable model for tasks requiring deep reasoning, \
architecture decisions, or complex refactoring
   - The available models will be listed in the user message.

Respond with ONLY a JSON array (no markdown fences) where each element is:

{
  "name": "short-kebab-case-name",
  "prompt": "The complete sub-agent prompt including all shared context + \
the specific task for this agent.",
  "suggested_weight": 1,
  "suggested_model": "model-id-from-available-list"
}

Rules:
- NEVER drop shared/general sections -- they MUST appear in every sub-prompt.
- Each sub-agent prompt must be fully self-contained and actionable on its own.
- A reader of any single sub-prompt must understand all constraints, conventions, \
and context without seeing the original combined prompt.
- Split by logical concern (e.g. documentation vs testing vs refactoring).
- Use suggested_weight to indicate relative importance (higher = more likely).
- Pick the most cost-effective model that can handle each task well.
- Aim for 2-5 agents. Don't over-split simple tasks.
"""


def _fetch_available_models() -> list[str]:
    """Fetch model IDs from the API for the splitter to choose from."""
    try:
        client = get_anthropic_client()
        page = client.models.list(limit=50)
        return [m.id for m in page.data]
    except Exception:
        return []


def split_prompt(prompt: str, model: str | None = None) -> list[dict]:
    """Ask Claude to decompose a prompt into sub-agent definitions.

    Returns a list of dicts with keys: name, prompt, suggested_weight, suggested_model.
    """
    from looper.retry import retry_sync

    client = get_anthropic_client()

    available_models = _fetch_available_models()
    models_section = ""
    if available_models:
        models_list = "\n".join(f"- {m}" for m in available_models)
        models_section = f"\n\nAvailable models:\n{models_list}"

    user_message = prompt + models_section

    response = retry_sync(
        client.messages.create,
        model=model or "claude-sonnet-4-20250514",
        max_tokens=4096,
        system=SPLIT_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_message}],
    )

    raw = response.content[0].text if response.content else "[]"
    return _parse_split(raw)


def _extract_json(raw: str, expect_type: str = "object") -> str:
    """Extract the first JSON object or array from a string that may contain prose."""
    raw = raw.strip()

    # strip markdown code fences
    raw = re.sub(r"^```\w*\n?", "", raw)
    raw = re.sub(r"\n?```$", "", raw)

    # try parsing as-is first
    try:
        json.loads(raw)
        return raw
    except json.JSONDecodeError:
        pass

    # find the first { or [ and its matching closer
    open_char = "{" if expect_type == "object" else "["
    close_char = "}" if expect_type == "object" else "]"

    start = raw.find(open_char)
    if start == -1:
        return raw

    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(raw)):
        c = raw[i]
        if escape:
            escape = False
            continue
        if c == "\\":
            escape = True
            continue
        if c == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if c == open_char:
            depth += 1
        elif c == close_char:
            depth -= 1
            if depth == 0:
                return raw[start : i + 1]

    return raw[start:]


def _parse_split(raw: str) -> list[dict]:
    """Parse Claude's JSON array of sub-agent definitions."""
    extracted = _extract_json(raw, expect_type="array")
    try:
        data = json.loads(extracted)
        if not isinstance(data, list):
            raise ValueError("Expected a JSON array")
        return data
    except (json.JSONDecodeError, ValueError) as exc:
        logger.warning("Failed to parse split response: %s", exc)
        return []


def _parse_settings(raw: str) -> SandboxSettings:
    """Parse Claude's JSON response into SandboxSettings, with fallback defaults."""
    extracted = _extract_json(raw, expect_type="object")
    try:
        data = json.loads(extracted)
        return SandboxSettings.model_validate(data)
    except (json.JSONDecodeError, Exception) as exc:
        logger.warning("Failed to parse analyzer response, using defaults: %s", exc)
        return SandboxSettings(risk_assessment=f"Analysis parse failed: {raw[:200]}")
