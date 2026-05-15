"""Interactive prompt refinement via a multi-turn Claude conversation."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml
from prompt_toolkit import prompt as pt_prompt
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.key_binding import KeyBindings
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from looper import LOOPER_DIR, PROMPTS_DIR
from looper.client import get_anthropic_client

console = Console()

_multiline_bindings = KeyBindings()


@_multiline_bindings.add("enter")
def _submit(event):
    event.current_buffer.validate_and_handle()


@_multiline_bindings.add("escape", "enter")
def _newline(event):
    event.current_buffer.insert_text("\n")


# ---------------------------------------------------------------------------
# System prompt -- shared context about looper for every refinement session
# ---------------------------------------------------------------------------

REFINE_SYSTEM = """\
You are an expert prompt engineer for "looper" -- an autonomous execute/commit \
loop powered by the Claude Agent SDK.

## How looper works

Looper runs agents in a loop. Each iteration:
1. **Setup** (optional) -- a separate agent invocation that prepares the workspace \
(e.g. pull latest changes, update a queue file).
2. **Main agent** -- receives a prompt, works on it using tools (Read, Write, Edit, \
Bash, Glob, Grep, WebSearch, WebFetch), then signals completion.
3. **Teardown** (optional) -- a separate agent invocation for cleanup/validation \
(e.g. run linters, verify output).
4. **Commit** -- looper auto-commits changes.

Key constraints the prompt author must understand:
- Agents have NO memory across iterations. All coordination happens via the \
filesystem (shared files, queue files, tracking files).
- Each agent (setup, main, teardown) runs in complete isolation -- they never \
share conversation context.
- The agent signals "[LOOPER:DONE]" when its iteration work is finished, or \
"[LOOPER:EXIT]" when there is truly nothing left to do across all iterations.
- A sandbox restricts which files and tools the agent can access.
- In multi-agent mode, multiple agent prompts are configured and one is randomly \
selected per iteration based on weights.

## Prompt roles

A prompt can serve different roles in the looper system:
- **Main agent prompt** -- the core task (e.g. "document code patterns", \
"refactor module X", "fix lint errors one by one").
- **Setup prompt** -- pre-iteration prep (e.g. "read the task queue and mark the \
next item as in-progress").
- **Teardown prompt** -- post-iteration validation (e.g. "run tests, revert if \
failing").
- **Sub-agent prompt** (multi-agent) -- one of several specialized prompts picked \
by weighted random selection.

## Your job

1. When the user provides a prompt (or idea), **first state what role and purpose \
you see for it**, e.g.:
   "This looks like a **main agent prompt** for documentation refinement -- the \
agent iterates over source files and writes doc pages."
   or: "This is a **setup prompt** that manages a work queue for a multi-agent \
pattern-documentation pipeline."
2. Then suggest concrete improvements. Focus on:
   - Clarity and specificity
   - Explicit shared-state files (what to read on entry, what to write on exit)
   - Handling the "nothing left to do" case (when to signal EXIT vs DONE)
   - Edge cases across iterations (partial work, conflicts, idempotency)
   - Structure (headings, numbered steps, constraints)
3. Have a normal conversation: ask clarifying questions, show draft sections.
4. When the user asks to finalize, output the complete refined prompt between \
<final_prompt> and </final_prompt> tags. Include ONLY the prompt text inside \
the tags.
"""

_FINAL_RE = re.compile(
    r"<final_prompt>\s*(.*?)\s*</final_prompt>", re.DOTALL,
)

# ---------------------------------------------------------------------------
# Fleet-wide system prompt -- holistic refinement across all agents
# ---------------------------------------------------------------------------

FLEET_REFINE_SYSTEM = """\
You are an expert prompt engineer for "looper" -- an autonomous execute/commit \
loop powered by the Claude Agent SDK.

## How looper works

Looper runs agents in a loop. Each iteration:
1. **Setup** (optional) -- a separate agent invocation that prepares the workspace \
(e.g. pull latest changes, update a queue file).
2. **Main agent** -- receives a prompt, works on it using tools (Read, Write, Edit, \
Bash, Glob, Grep, WebSearch, WebFetch), then signals completion.
3. **Teardown** (optional) -- a separate agent invocation for cleanup/validation \
(e.g. run linters, verify output).
4. **Commit** -- looper auto-commits changes.

Key constraints the prompt author must understand:
- Agents have NO memory across iterations. All coordination happens via the \
filesystem (shared files, queue files, tracking files).
- Each agent (setup, main, teardown) runs in complete isolation -- they never \
share conversation context.
- The agent signals "[LOOPER:DONE]" when its iteration work is finished, or \
"[LOOPER:EXIT]" when there is truly nothing left to do across all iterations.
- A sandbox restricts which files and tools the agent can access.
- In multi-agent mode, multiple agent prompts are configured and one is randomly \
selected per iteration based on weights.

## Your job -- FLEET-WIDE refinement

You are refining the **entire agent fleet** holistically. You see all agents \
(setup, main agents, teardown) at once and can:

1. **Rewrite** any or all prompts to improve clarity, coordination, and coverage.
2. **Add** new sub-agents if the workload benefits from specialization.
3. **Remove** agents that are redundant or should be merged.
4. **Adjust metadata** (name, weight, model) for any agent.
5. **Leave security hints** as YAML frontmatter in each prompt (see below).

Think holistically: ensure agents complement each other, shared-state files are \
consistent across the fleet, and the pipeline as a whole is coherent.

## Work in plan mode

Start by analyzing the fleet and **proposing changes as a plan** -- describe \
what you would change and why, without outputting full prompts yet. Keep your \
analysis concise: summarize each agent's role in one line, then list proposed \
changes as bullet points. Do NOT output the full `<fleet>` block until the \
user explicitly asks you to finalize (via /done). During the conversation, \
refer to agents by name and discuss changes at the plan level. Only produce \
the complete `<fleet>` output when finalizing.

## Security hints via frontmatter

Each prompt can optionally start with YAML frontmatter (between `---` markers). \
These are advisory hints for the security analyzer -- you are NOT configuring \
the sandbox directly; you are leaving notes about what the agent will need.

Recognized keys (all optional):
- `writes_to` -- list of glob patterns the agent needs write access to
- `tools_hint` -- list of tools the agent likely needs
- `bash_commands` -- list of shell commands the agent needs
- `needs_network` -- boolean, whether the agent needs web access
- `notes` -- free-text notes for the security analyzer

Example:
```
---
writes_to:
  - docs/**/*.md
tools_hint: [Read, Write, Edit, Glob, Grep]
---

Your actual prompt starts here...
```

## Output format

When asked to finalize, output the complete fleet between `<fleet>` and \
`</fleet>` tags. Each agent is wrapped in `<agent>` tags with attributes:

```
<fleet>
<agent name="agent-name" role="agent" weight="40" model="claude-sonnet-4-20250514">
---
writes_to:
  - docs/**/*.md
---

The prompt content here...
</agent>

<agent name="prep" role="setup">
Setup prompt content...
</agent>
</fleet>
```

Rules:
- `role` must be one of: `agent`, `setup`, `teardown`
- `weight` is optional (defaults to 1), only meaningful for role="agent"
- `model` is optional (defaults to the system default)
- There can be at most one `setup` and one `teardown`
- Frontmatter inside the agent tags is optional
- Include ALL agents in the output, even unchanged ones
"""

_FLEET_RE = re.compile(r"<fleet>\s*(.*?)\s*</fleet>", re.DOTALL)
_AGENT_RE = re.compile(
    r'<agent\s+([^>]*)>\s*(.*?)\s*</agent>',
    re.DOTALL,
)
_AGENT_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


def _parse_fleet_output(text: str) -> list[dict] | None:
    """Parse the <fleet> block from LLM output into a list of agent dicts."""
    fleet_match = _FLEET_RE.search(text)
    if not fleet_match:
        return None

    agents: list[dict] = []
    for m in _AGENT_RE.finditer(fleet_match.group(1)):
        attrs_str, content = m.group(1), m.group(2)
        attrs = dict(_AGENT_ATTR_RE.findall(attrs_str))
        agents.append({
            "name": attrs.get("name", "unnamed"),
            "role": attrs.get("role", "agent"),
            "weight": float(attrs.get("weight", "1")),
            "model": attrs.get("model", ""),
            "prompt_content": content.strip(),
        })
    return agents if agents else None


# ---------------------------------------------------------------------------
# Frontmatter utilities
# ---------------------------------------------------------------------------

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?\n)---\s*\n", re.DOTALL)


def parse_frontmatter(content: str) -> tuple[dict, str]:
    """Split YAML frontmatter from prompt body.

    Returns (frontmatter_dict, body). If no frontmatter, returns ({}, content).
    """
    m = _FRONTMATTER_RE.match(content)
    if not m:
        return {}, content
    try:
        fm = yaml.safe_load(m.group(1))
        if not isinstance(fm, dict):
            return {}, content
    except yaml.YAMLError:
        return {}, content
    body = content[m.end():]
    return fm, body


def render_with_frontmatter(frontmatter: dict, body: str) -> str:
    """Combine a frontmatter dict and body into a prompt string."""
    if not frontmatter:
        return body
    fm_str = yaml.dump(frontmatter, default_flow_style=False, sort_keys=False).rstrip()
    return f"---\n{fm_str}\n---\n\n{body}"


def _pick_refine_model() -> str:
    """Pick a capable model for prompt refinement."""
    try:
        client = get_anthropic_client()
        page = client.models.list(limit=50)
        ids = [m.id for m in page.data]
        for keyword in ("sonnet", "opus"):
            for mid in ids:
                if keyword in mid.lower():
                    return mid
        if ids:
            return ids[0]
    except Exception:
        pass
    return "claude-sonnet-4-20250514"


# ---------------------------------------------------------------------------
# Chat loop -- shared by standalone and config-aware modes
# ---------------------------------------------------------------------------


def _chat_loop(
    client,
    model: str,
    messages: list[dict],
    system: str = REFINE_SYSTEM,
    max_tokens: int = 4096,
    done_instruction: str | None = None,
    show_instruction: str | None = None,
    final_re: re.Pattern | None = None,
    on_final: str | None = None,
    on_final_fn: callable | None = None,
) -> str | None:
    """Interactive chat loop. Returns the matched final text or None.

    on_final_fn, if provided, is called with the matched text instead of
    printing a Panel. It should display the result however it sees fit.
    """
    done_instruction = done_instruction or (
        "Please finalize the prompt now. Output the complete, refined "
        "prompt between <final_prompt> and </final_prompt> tags."
    )
    show_instruction = show_instruction or (
        "Show me the full current draft of the prompt as it stands, "
        "incorporating all changes we've discussed so far."
    )
    final_re = final_re or _FINAL_RE
    on_final = on_final or "[bold green]Final prompt[/]"

    while True:
        try:
            user_input = pt_prompt(
                HTML("<b><ansigreen>you</ansigreen></b> › "),
                multiline=True,
                key_bindings=_multiline_bindings,
                prompt_continuation=HTML("<ansibrightblack>  …  </ansibrightblack>"),
            ).strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]Session ended.[/]")
            return None

        if not user_input:
            continue

        if user_input.lower() in ("/quit", "/back"):
            return None

        if user_input.lower() == "/done":
            user_input = done_instruction
        elif user_input.lower() == "/show":
            user_input = show_instruction

        messages.append({"role": "user", "content": user_input})
        response_text = _send(client, model, messages, system=system, max_tokens=max_tokens)
        if response_text is None:
            return None
        messages.append({"role": "assistant", "content": response_text})

        final = final_re.search(response_text)
        if final:
            refined = final.group(1).strip()
            console.print()
            if on_final_fn:
                on_final_fn(refined)
            else:
                console.print(Panel(refined, title=on_final))
            return refined


def _send(
    client,
    model: str,
    messages: list[dict],
    system: str = REFINE_SYSTEM,
    max_tokens: int = 4096,
) -> str | None:
    """Send messages and stream the response, retrying on rate limits."""
    from looper.retry import _is_retryable, _get_retry_after, MAX_RETRIES, BASE_DELAY, MAX_DELAY

    console.print()
    for attempt in range(MAX_RETRIES + 1):
        try:
            with client.messages.stream(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
            ) as stream:
                chunks: list[str] = []
                for text in stream.text_stream:
                    sys.stdout.write(text)
                    sys.stdout.flush()
                    chunks.append(text)
                sys.stdout.write("\n\n")
                sys.stdout.flush()
                return "".join(chunks)
        except Exception as exc:
            if _is_retryable(exc) and attempt < MAX_RETRIES:
                import time
                delay = _get_retry_after(exc) or min(BASE_DELAY * (2 ** attempt), MAX_DELAY)
                console.print(
                    f"  [yellow]Rate limited, retrying in {delay:.0f}s "
                    f"(attempt {attempt + 1}/{MAX_RETRIES})...[/]"
                )
                time.sleep(delay)
                continue
            console.print(f"\n[red]API error: {exc}[/]")
            return None
    return None


# ---------------------------------------------------------------------------
# Standalone mode -- refine a single prompt (original behavior)
# ---------------------------------------------------------------------------


def run_refine_session(
    initial_content: str = "",
    model: str | None = None,
) -> str | None:
    """Run an interactive prompt-refinement session.

    Returns the final refined prompt text, or None if the user quits.
    """
    client = get_anthropic_client()
    refine_model = model or _pick_refine_model()

    _print_help_banner(refine_model)

    messages: list[dict] = []

    if initial_content.strip():
        console.print(Panel(
            initial_content[:500] + ("..." if len(initial_content) > 500 else ""),
            title="[dim]Input prompt[/]",
        ))
        messages.append({
            "role": "user",
            "content": (
                "Here is the prompt I want to improve:\n\n"
                f"---\n{initial_content}\n---\n\n"
                "First, tell me what role and purpose you see for this prompt "
                "in the looper system (e.g. main agent for X, setup for Y, "
                "teardown for Z, sub-agent for W). Then suggest how to improve it."
            ),
        })

        response_text = _send(client, refine_model, messages)
        if response_text is None:
            return None
        messages.append({"role": "assistant", "content": response_text})
    else:
        messages.append({
            "role": "user",
            "content": (
                "I want to create a new prompt for looper. I'll describe what I "
                "need -- please help me figure out the right role (main agent, "
                "setup, teardown, or sub-agent) and craft a good prompt for it."
            ),
        })

        response_text = _send(client, refine_model, messages)
        if response_text is None:
            return None
        messages.append({"role": "assistant", "content": response_text})

    return _chat_loop(client, refine_model, messages)


# ---------------------------------------------------------------------------
# Config-aware mode -- refine agents within an existing looper config
# ---------------------------------------------------------------------------


def _read_prompt_content(agent_data: dict) -> str:
    """Read the prompt text for an agent entry (inline or from file)."""
    if agent_data.get("prompt"):
        return agent_data["prompt"]
    pf = agent_data.get("prompt_file")
    if pf:
        p = Path(pf)
        if p.exists():
            return p.read_text().strip()
        return f"(file not found: {pf})"
    return "(no prompt)"


def _build_config_summary(cfg_data: dict) -> str:
    """Build a textual summary of the full config for Claude."""
    parts: list[str] = []

    loop = cfg_data.get("loop", {})
    if loop:
        parts.append(f"Loop settings: max_iterations={loop.get('max_iterations', 'unset')}, "
                      f"ignore_exit={loop.get('ignore_exit', False)}, "
                      f"on_violation={loop.get('on_violation', 'deny')}")

    setup = cfg_data.get("setup")
    if setup:
        content = _read_prompt_content(setup)
        parts.append(f"\n## Setup (runs before every iteration)\n"
                      f"Name: {setup.get('name', 'setup')}\n"
                      f"Source: {setup.get('prompt_file', '(inline)')}\n"
                      f"Prompt:\n```\n{content}\n```")

    agents = cfg_data.get("agents", [])
    if agents:
        parts.append(f"\n## Agents ({len(agents)} configured)")
        for i, a in enumerate(agents, 1):
            content = _read_prompt_content(a)
            parts.append(
                f"\n### Agent {i}: {a.get('name', '?')}\n"
                f"Weight: {a.get('weight', 1)}, "
                f"Model: {a.get('model', '(default)')}\n"
                f"Source: {a.get('prompt_file', '(inline)')}\n"
                f"Prompt:\n```\n{content}\n```"
            )

    teardown = cfg_data.get("teardown")
    if teardown:
        content = _read_prompt_content(teardown)
        parts.append(f"\n## Teardown (runs after every iteration)\n"
                      f"Name: {teardown.get('name', 'teardown')}\n"
                      f"Source: {teardown.get('prompt_file', '(inline)')}\n"
                      f"Prompt:\n```\n{content}\n```")

    if not agents and not setup and not teardown:
        prompt = cfg_data.get("prompt", "")
        pf = cfg_data.get("prompt_file", "")
        if pf:
            content = Path(pf).read_text().strip() if Path(pf).exists() else "(not found)"
            parts.append(f"\n## Single-agent mode\nSource: {pf}\nPrompt:\n```\n{content}\n```")
        elif prompt:
            parts.append(f"\n## Single-agent mode\nPrompt:\n```\n{prompt}\n```")

    return "\n".join(parts)


def _show_fleet_diff(
    old_entries: list[tuple[str, str, dict | None]],
    new_agents: list[dict],
) -> None:
    """Display a summary of what changed between old and new fleet."""
    old_names = {(e[0], e[1]) for e in old_entries}
    new_names = {(a["role"], a["name"]) for a in new_agents}

    added = new_names - old_names
    removed = old_names - new_names
    kept = old_names & new_names

    table = Table(title="Fleet Changes", show_lines=True)
    table.add_column("Status", width=10)
    table.add_column("Role", style="cyan", width=12)
    table.add_column("Name")

    for role, name in sorted(removed):
        table.add_row("[red]removed[/]", role, name)
    for a in new_agents:
        key = (a["role"], a["name"])
        if key in added:
            table.add_row("[green]added[/]", a["role"], a["name"])
        elif key in kept:
            table.add_row("[dim]updated[/]", a["role"], a["name"])

    console.print(table)


def _apply_fleet_result(
    cfg_data: dict,
    new_agents: list[dict],
    config_path: str,
    prompts_dir: Path,
) -> None:
    """Apply parsed fleet output to config and prompt files."""
    from looper.configure import save_config

    prompts_dir.mkdir(parents=True, exist_ok=True)

    cfg_data.pop("setup", None)
    cfg_data.pop("teardown", None)
    cfg_data["agents"] = []

    for agent in new_agents:
        role = agent["role"]
        name = agent["name"]
        content = agent["prompt_content"]

        prompt_path = prompts_dir / f"{name}.md"
        prompt_path.write_text(content + "\n")
        console.print(f"  [dim]Wrote {prompt_path}[/]")

        entry: dict = {"name": name, "prompt_file": str(prompt_path)}
        if agent.get("model"):
            entry["model"] = agent["model"]

        if role == "setup":
            cfg_data["setup"] = entry
        elif role == "teardown":
            cfg_data["teardown"] = entry
        else:
            entry["weight"] = agent.get("weight", 1)
            cfg_data["agents"].append(entry)

    save_config(cfg_data, config_path)


def _show_fleet_final(raw_fleet: str) -> None:
    """Display a fleet finalization result as a summary table with temp files."""
    import tempfile

    full_text = f"<fleet>{raw_fleet}</fleet>"
    parsed = _parse_fleet_output(full_text)
    if not parsed:
        console.print("[yellow]Could not parse fleet output (will retry on /done).[/]")
        return

    table = Table(title="[bold green]Fleet Output[/]", show_lines=True)
    table.add_column("Role", style="cyan", width=12)
    table.add_column("Name")
    table.add_column("Weight", width=8)
    table.add_column("Prompt file", style="dim")

    tmpdir = tempfile.mkdtemp(prefix="looper-fleet-")
    for agent in parsed:
        tmp_path = Path(tmpdir) / f"{agent['name']}.md"
        tmp_path.write_text(agent["prompt_content"] + "\n")
        w = str(agent["weight"]) if agent["role"] == "agent" else ""
        table.add_row(agent["role"], agent["name"], w, str(tmp_path))

    console.print(table)
    console.print(f"\n  [dim]Full prompts written to {tmpdir}[/]")


_FLEET_MAX_TOKENS = 16384


def run_refine_fleet(
    cfg_data: dict,
    config_path: str,
    model: str | None = None,
) -> dict:
    """Fleet-wide refinement: refine all agents holistically in one conversation."""
    from looper.configure import save_config

    client = get_anthropic_client()
    refine_model = model or _pick_refine_model()

    config_summary = _build_config_summary(cfg_data)
    old_entries = _get_menu_entries(cfg_data)

    console.print("\n[bold]Fleet-wide refinement[/]")
    _print_help_banner(
        refine_model,
        extra_cmd="  [cyan]/back[/] -- return without saving",
    )

    messages: list[dict] = [{
        "role": "user",
        "content": (
            "Here is my current looper fleet configuration. I want you to "
            "review and refine all agents holistically.\n\n"
            f"{config_summary}\n\n---\n\n"
            "Analyze the fleet and propose a plan of changes. Do not output "
            "full prompts yet -- summarize each agent's role in one line, then "
            "list what you would change and why."
        ),
    }]

    response_text = _send(
        client, refine_model, messages,
        system=FLEET_REFINE_SYSTEM, max_tokens=_FLEET_MAX_TOKENS,
    )
    if response_text is None:
        return cfg_data
    messages.append({"role": "assistant", "content": response_text})

    raw = _chat_loop(
        client,
        refine_model,
        messages,
        system=FLEET_REFINE_SYSTEM,
        max_tokens=_FLEET_MAX_TOKENS,
        done_instruction=(
            "Please finalize the entire fleet now. Output all agents between "
            "<fleet> and </fleet> tags, using the format specified in your "
            "instructions. Include ALL agents, even unchanged ones."
        ),
        show_instruction=(
            "Show me the full current fleet as it stands, with all agents "
            "and their prompts incorporating all changes discussed so far. "
            "Use the <fleet>/<agent> format."
        ),
        final_re=_FLEET_RE,
        on_final_fn=_show_fleet_final,
    )

    if raw is None:
        return cfg_data

    full_text = f"<fleet>{raw}</fleet>"
    parsed = _parse_fleet_output(full_text)
    if not parsed:
        console.print("[red]Failed to parse fleet output.[/]")
        return cfg_data

    _show_fleet_diff(old_entries, parsed)

    if not Confirm.ask("\nApply these changes?", default=True):
        console.print("[yellow]Changes discarded.[/]")
        return cfg_data

    prompts_dir = Path(config_path).parent / PROMPTS_DIR
    _apply_fleet_result(cfg_data, parsed, config_path, prompts_dir)

    console.print("[green]Fleet updated.[/]")
    return cfg_data


def _show_config_menu(cfg_data: dict) -> None:
    """Display the config overview as a table."""
    table = Table(title="Current Configuration", show_lines=True)
    table.add_column("#", style="bold", width=4)
    table.add_column("Role", style="cyan", width=12)
    table.add_column("Name")
    table.add_column("Source", style="dim")

    idx = 1
    setup = cfg_data.get("setup")
    if setup:
        table.add_row(str(idx), "setup", setup.get("name", "setup"),
                       setup.get("prompt_file", "(inline)"))
        idx += 1

    for a in cfg_data.get("agents", []):
        table.add_row(str(idx), "agent", a.get("name", "?"),
                       a.get("prompt_file", "(inline)"))
        idx += 1

    teardown = cfg_data.get("teardown")
    if teardown:
        table.add_row(str(idx), "teardown", teardown.get("name", "teardown"),
                       teardown.get("prompt_file", "(inline)"))
        idx += 1

    if idx == 1:
        pf = cfg_data.get("prompt_file", "")
        table.add_row("1", "main", "(single)", pf or "(inline)")

    console.print(table)
    console.print()
    console.print(
        "  [cyan]1-N[/] = refine    [cyan]f[/] = fleet-wide    "
        "[cyan]a[/] = add new    [cyan]r[/] = remove    [cyan]q[/] = quit"
    )


def _get_menu_entries(cfg_data: dict) -> list[tuple[str, str, dict | None]]:
    """Build ordered list of (role, name, raw_dict) for menu indexing."""
    entries: list[tuple[str, str, dict | None]] = []
    if cfg_data.get("setup"):
        entries.append(("setup", cfg_data["setup"].get("name", "setup"), cfg_data["setup"]))
    for a in cfg_data.get("agents", []):
        entries.append(("agent", a.get("name", "?"), a))
    if cfg_data.get("teardown"):
        entries.append(("teardown", cfg_data["teardown"].get("name", "teardown"), cfg_data["teardown"]))
    if not entries:
        pf = cfg_data.get("prompt_file", "")
        prompt = cfg_data.get("prompt", "")
        if pf or prompt:
            entries.append(("main", "(single)", {"prompt": prompt, "prompt_file": pf}))
    return entries


def _ensure_prompt_file(agent_data: dict) -> Path:
    """Ensure the agent has a prompt_file, creating one if it only has inline prompt."""
    pf = agent_data.get("prompt_file")
    if pf:
        return Path(pf)

    name = agent_data.get("name", "agent")
    p = Path(LOOPER_DIR) / PROMPTS_DIR / f"{name}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    agent_data["prompt_file"] = str(p)
    agent_data.pop("prompt", None)
    return p


def _write_prompt_back(agent_data: dict, refined: str) -> None:
    """Write refined prompt to file, converting inline prompts to files."""
    p = _ensure_prompt_file(agent_data)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(refined + "\n")
    console.print(f"[green]Updated {p}[/]")


def _refine_entry(
    client,
    model: str,
    role: str,
    name: str,
    agent_data: dict,
    config_summary: str,
) -> str | None:
    """Refine a single config entry. Returns the refined prompt or None."""
    content = _read_prompt_content(agent_data)

    console.print(f"\n[bold]Refining {role}: {name}[/]")
    _print_help_banner(model, extra_cmd="  [cyan]/back[/] -- return to menu without saving")

    messages: list[dict] = [{
        "role": "user",
        "content": (
            f"I'm refining a looper configuration. Here is the full config "
            f"for context:\n\n{config_summary}\n\n---\n\n"
            f"I want to improve the **{role}** prompt (name: \"{name}\").\n"
            f"Current prompt:\n\n---\n{content}\n---\n\n"
            f"First, state the role and purpose of this prompt within the "
            f"overall pipeline. Then suggest improvements."
        ),
    }]

    response_text = _send(client, model, messages)
    if response_text is None:
        return None
    messages.append({"role": "assistant", "content": response_text})

    return _chat_loop(client, model, messages)


def _add_entry(
    client,
    model: str,
    cfg_data: dict,
    config_summary: str,
) -> tuple[str, dict] | None:
    """Interactively add a new setup/teardown/agent. Returns (role, raw_dict) or None."""
    role = Prompt.ask(
        "What to add",
        choices=["agent", "setup", "teardown"],
    )

    if role == "setup" and cfg_data.get("setup"):
        console.print("[yellow]Setup already exists. Refine it instead.[/]")
        return None
    if role == "teardown" and cfg_data.get("teardown"):
        console.print("[yellow]Teardown already exists. Refine it instead.[/]")
        return None

    name = Prompt.ask("Name", default=role)
    default_file = str(Path(LOOPER_DIR) / PROMPTS_DIR / f"{name}.md")
    prompt_file = Prompt.ask("Prompt file path", default=default_file)

    console.print(f"\n[bold]Creating {role}: {name}[/]")
    _print_help_banner(model, extra_cmd="  [cyan]/back[/] -- cancel")

    messages: list[dict] = [{
        "role": "user",
        "content": (
            f"I'm adding a new **{role}** to my looper configuration.\n"
            f"Name: \"{name}\"\n\n"
            f"Here is the current full config for context:\n\n"
            f"{config_summary}\n\n---\n\n"
            f"Help me write a prompt for this new {role}. "
            f"First, confirm what role and purpose this serves in the pipeline. "
            f"Then let's build the prompt together."
        ),
    }]

    response_text = _send(client, model, messages)
    if response_text is None:
        return None
    messages.append({"role": "assistant", "content": response_text})

    refined = _chat_loop(client, model, messages)
    if refined is None:
        return None

    entry: dict = {"name": name, "prompt_file": prompt_file.strip()}
    p = Path(prompt_file.strip())
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(refined + "\n")
    console.print(f"[green]Wrote {p}[/]")

    if role == "agent":
        weight = Prompt.ask("Weight", default="1")
        entry["weight"] = float(weight)

    return role, entry


def _remove_entry(cfg_data: dict, entries: list[tuple[str, str, dict | None]]) -> bool:
    """Interactively remove an entry. Returns True if something was removed."""
    choice = Prompt.ask("Number to remove (or 'c' to cancel)")
    if choice.lower() == "c":
        return False
    try:
        idx = int(choice) - 1
    except ValueError:
        console.print("[red]Invalid selection.[/]")
        return False

    if idx < 0 or idx >= len(entries):
        console.print("[red]Out of range.[/]")
        return False

    role, name, _ = entries[idx]
    if role == "setup":
        del cfg_data["setup"]
    elif role == "teardown":
        del cfg_data["teardown"]
    elif role == "agent":
        agents = cfg_data.get("agents", [])
        cfg_data["agents"] = [a for a in agents if a.get("name") != name]
    else:
        console.print("[red]Cannot remove single-agent prompt from config mode.[/]")
        return False

    console.print(f"[yellow]Removed {role}: {name}[/]")
    return True


def run_refine_config(
    cfg_data: dict,
    config_path: str,
    model: str | None = None,
) -> dict:
    """Config-aware refinement loop. Returns the (possibly modified) config dict."""
    from looper.configure import save_config

    client = get_anthropic_client()
    refine_model = model or _pick_refine_model()

    while True:
        config_summary = _build_config_summary(cfg_data)
        entries = _get_menu_entries(cfg_data)
        _show_config_menu(cfg_data)

        choice = Prompt.ask("\nRefine \\[1-N], \\[f]leet, \\[a]dd, \\[r]emove, or \\[q]uit")

        if choice.lower() == "q":
            break

        if choice.lower() == "f":
            cfg_data = run_refine_fleet(cfg_data, config_path, model=refine_model)
            continue

        if choice.lower() == "a":
            result = _add_entry(client, refine_model, cfg_data, config_summary)
            if result:
                role, entry = result
                if role == "setup":
                    cfg_data["setup"] = entry
                elif role == "teardown":
                    cfg_data["teardown"] = entry
                elif role == "agent":
                    cfg_data.setdefault("agents", []).append(entry)
                save_config(cfg_data, config_path)
            continue

        if choice.lower() == "r":
            if _remove_entry(cfg_data, entries):
                save_config(cfg_data, config_path)
            continue

        try:
            idx = int(choice) - 1
        except ValueError:
            console.print("[red]Invalid selection.[/]")
            continue

        if idx < 0 or idx >= len(entries):
            console.print("[red]Out of range.[/]")
            continue

        role, name, agent_data = entries[idx]
        if agent_data is None:
            continue

        refined = _refine_entry(
            client, refine_model, role, name, agent_data, config_summary,
        )
        if refined:
            _write_prompt_back(agent_data, refined)
            save_config(cfg_data, config_path)

    return cfg_data


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _print_help_banner(model: str, extra_cmd: str = "") -> None:
    cmds = (
        "  [cyan]/done[/]  -- finalize the prompt\n"
        "  [cyan]/show[/]  -- show the current draft\n"
        "  [cyan]/quit[/]  -- exit without saving"
    )
    if extra_cmd:
        cmds += "\n" + extra_cmd
    cmds += "\n\n  [dim]Enter[/] sends, [dim]Alt+Enter[/] inserts a newline"
    console.print(Panel(
        f"[bold]Interactive Prompt Refinement[/]\n\nCommands:\n{cmds}",
        title="refine",
    ))
    console.print(f"[dim]Model: {model}[/]\n")
