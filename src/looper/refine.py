"""Interactive prompt refinement via a multi-turn Claude conversation."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from prompt_toolkit import prompt as pt_prompt
from prompt_toolkit.formatted_text import HTML
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

from looper import LOOPER_DIR, PROMPTS_DIR
from looper.client import get_anthropic_client

console = Console()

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
) -> str | None:
    """Interactive chat loop. Returns the final prompt or None."""
    while True:
        try:
            user_input = pt_prompt(
                HTML("<b><ansigreen>you</ansigreen></b> › "),
            ).strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]Session ended.[/]")
            return None

        if not user_input:
            continue

        if user_input.lower() in ("/quit", "/back"):
            return None

        if user_input.lower() == "/done":
            user_input = (
                "Please finalize the prompt now. Output the complete, refined "
                "prompt between <final_prompt> and </final_prompt> tags."
            )
        elif user_input.lower() == "/show":
            user_input = (
                "Show me the full current draft of the prompt as it stands, "
                "incorporating all changes we've discussed so far."
            )

        messages.append({"role": "user", "content": user_input})
        response_text = _send(client, model, messages)
        if response_text is None:
            return None
        messages.append({"role": "assistant", "content": response_text})

        final = _FINAL_RE.search(response_text)
        if final:
            refined = final.group(1).strip()
            console.print()
            console.print(Panel(refined, title="[bold green]Final prompt[/]"))
            return refined


def _send(
    client,
    model: str,
    messages: list[dict],
) -> str | None:
    """Send messages and stream the response, retrying on rate limits."""
    from looper.retry import _is_retryable, _get_retry_after, MAX_RETRIES, BASE_DELAY, MAX_DELAY

    console.print()
    for attempt in range(MAX_RETRIES + 1):
        try:
            with client.messages.stream(
                model=model,
                max_tokens=4096,
                system=REFINE_SYSTEM,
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
    console.print("  [cyan]1-N[/] = refine    [cyan]a[/] = add new    [cyan]r[/] = remove    [cyan]q[/] = quit")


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

        choice = Prompt.ask("\nRefine \\[1-N], \\[a]dd, \\[r]emove, or \\[q]uit")

        if choice.lower() == "q":
            break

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
    console.print(Panel(
        f"[bold]Interactive Prompt Refinement[/]\n\nCommands:\n{cmds}",
        title="refine",
    ))
    console.print(f"[dim]Model: {model}[/]\n")
