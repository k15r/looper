"""Interactive config builder for looper."""

from __future__ import annotations

from pathlib import Path

import yaml
from prompt_toolkit import prompt as pt_prompt
from prompt_toolkit.completion import PathCompleter
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from looper import LOOPER_DIR, CONFIG_FILE, PROMPTS_DIR

console = Console()
_path_completer = PathCompleter(expanduser=True)

DEFAULT_OUTPUT = str(Path(LOOPER_DIR) / CONFIG_FILE)


def _ask_file_path(label: str, default: str = "") -> str:
    """Prompt for a file path with tab-completion."""
    return pt_prompt(f"{label}: ", completer=_path_completer, default=default).strip()


def run_configure(output_path: str = DEFAULT_OUTPUT) -> None:
    """Walk the user through building a looper config and write it to YAML."""
    console.rule("[bold]Looper Configuration Builder")
    console.print()

    # ensure the .looper directory exists
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    config: dict = {}

    # --- loop settings ---
    config["loop"] = _configure_loop()

    # --- agents: auto-split or manual ---
    console.print()
    mode = Prompt.ask(
        r"Agent setup: \[s]plit a prompt automatically or \[m]anual",
        choices=["s", "m"],
        default="s",
    )

    deny_paths: list[str] = []
    if mode == "s":
        config["agents"], deny_paths = _configure_agents_from_split(output_path)
    else:
        config["agents"] = _configure_agents_manual()

    if deny_paths:
        config["deny_prompt_files"] = deny_paths

    # --- write ---
    console.print()
    out.write_text(yaml.dump(config, default_flow_style=False, sort_keys=False))
    console.print(f"[green]Config written to {out.resolve()}[/]")


def _configure_loop() -> dict:
    console.print("[bold]Loop settings[/]")

    max_iter_str = Prompt.ask("Max iterations (leave blank for agent-controlled)", default="")
    max_iterations = int(max_iter_str) if max_iter_str else None

    success_condition = Prompt.ask(
        "Success condition command (leave blank for none)", default=""
    ) or None

    indefinite = Confirm.ask("Run indefinitely (ignore agent done signal)?", default=False)

    on_violation = Prompt.ask(
        "On sandbox violation: deny or ask",
        choices=["deny", "ask"],
        default="deny",
    )

    follow = Confirm.ask("Follow agent output live?", default=True)

    loop: dict = {"on_violation": on_violation, "follow": follow}
    if max_iterations is not None:
        loop["max_iterations"] = max_iterations
    if success_condition:
        loop["success_condition"] = success_condition
    if indefinite:
        loop["indefinite"] = True

    return loop


# ---------------------------------------------------------------------------
# Auto-split: one big prompt -> LLM splits into sub-agents
# ---------------------------------------------------------------------------


def _configure_agents_from_split(output_path: str) -> tuple[list[dict], list[str]]:
    console.print()
    console.print("[bold]Auto-split: provide one prompt and the LLM will decompose it[/]")

    prompt_file = _ask_file_path("Prompt file path (leave blank for inline)")
    source_path: Path | None = None
    if prompt_file:
        source_path = Path(prompt_file).resolve()
        prompt_text = source_path.read_text().strip()
    else:
        prompt_text = Prompt.ask("Prompt")

    console.print("[bold]Splitting prompt into sub-agents...[/]")
    from looper.analyzer import split_prompt

    suggestions = split_prompt(prompt_text)
    if not suggestions:
        console.print("[red]Failed to split prompt. Falling back to manual setup.[/]")
        return _configure_agents_manual(), []

    # show the suggestions
    _show_split_suggestions(suggestions)

    choice = Prompt.ask(
        r"\[a]ccept / \[e]dit individually / \[r]estart manually",
        choices=["a", "e", "r"],
        default="a",
    )

    if choice == "r":
        return _configure_agents_manual(), []

    prompts_dir = Path(output_path).parent / PROMPTS_DIR
    prompts_dir.mkdir(parents=True, exist_ok=True)

    agents: list[dict] = []
    for s in suggestions:
        name = s.get("name", f"agent-{len(agents) + 1}")
        prompt = s.get("prompt", "")
        weight = s.get("suggested_weight", 1)
        suggested_model = s.get("suggested_model", "")

        if choice == "e":
            console.print(f"\n[bold cyan]--- {name} ---[/]")
            name = Prompt.ask("Agent name", default=name)
            console.print(f"  [dim]Current prompt:[/] {prompt[:120]}...")
            if Confirm.ask("  Edit prompt?", default=False):
                prompt = Prompt.ask("  New prompt")
            weight_str = Prompt.ask("  Weight", default=str(weight))
            weight = float(weight_str)
            if suggested_model:
                console.print(f"  [dim]Suggested model:[/] {suggested_model}")
                if Confirm.ask("  Use suggested model?", default=True):
                    model = suggested_model
                else:
                    model = _pick_model()
            else:
                model = _pick_model()
        else:
            model = suggested_model or None
            if not model:
                model = _pick_model()

        # write the sub-agent prompt to a file
        prompt_path = prompts_dir / f"{name}.md"
        prompt_path.write_text(prompt + "\n")
        console.print(f"  [dim]Wrote {prompt_path}[/]")

        agent: dict = {
            "name": name,
            "prompt_file": str(prompt_path),
            "weight": weight,
        }

        if model:
            agent["model"] = model

        agents.append(agent)

    # move the source prompt file into prompts/ to keep it out of the working tree
    deny_paths: list[str] = []
    if source_path and source_path.exists():
        dest = prompts_dir / f"_source_{source_path.name}"
        import shutil

        shutil.move(str(source_path), str(dest))
        console.print(f"  [yellow]Moved source prompt to {dest}[/]")
        deny_paths.append(str(dest))

    # deny all prompt files (source + sub-agent prompts) from agent reads
    for a in agents:
        pf = a.get("prompt_file")
        if pf:
            deny_paths.append(str(Path(pf).resolve()))

    if deny_paths:
        console.print(
            f"  [dim]Deny list: agents will be blocked from reading "
            f"{len(deny_paths)} prompt file(s)[/]"
        )

    return agents, deny_paths


def _show_split_suggestions(suggestions: list[dict]) -> None:
    table = Table(title="Suggested Agent Split", show_lines=True)
    table.add_column("#", style="bold", width=3)
    table.add_column("Name", style="cyan", width=20)
    table.add_column("Model", width=28)
    table.add_column("Weight", width=8)
    table.add_column("Prompt")

    for i, s in enumerate(suggestions, 1):
        prompt_preview = s.get("prompt", "")[:100]
        if len(s.get("prompt", "")) > 100:
            prompt_preview += "..."
        table.add_row(
            str(i),
            s.get("name", "?"),
            s.get("suggested_model", "(none)"),
            str(s.get("suggested_weight", 1)),
            prompt_preview,
        )

    console.print(Panel(table))


# ---------------------------------------------------------------------------
# Manual: add agents one by one
# ---------------------------------------------------------------------------


def _configure_agents_manual() -> list[dict]:
    console.print()
    console.print("[bold]Manual agent configuration[/]")

    agents: list[dict] = []
    index = 1
    while True:
        console.print()
        console.print(f"[bold cyan]--- Agent {index} ---[/]")
        agents.append(_configure_one_agent(index))
        index += 1
        if not Confirm.ask("Add another agent?", default=False):
            break

    return agents


def _configure_one_agent(index: int) -> dict:
    name = Prompt.ask("Agent name", default=f"agent-{index}")

    agent: dict = {"name": name}

    prompt_file = _ask_file_path("Prompt file path (leave blank for inline)")
    if prompt_file:
        agent["prompt_file"] = prompt_file
    else:
        agent["prompt"] = Prompt.ask("Prompt")

    model = _pick_model()
    if model:
        agent["model"] = model

    weight_str = Prompt.ask("Activation probability weight", default="1")
    agent["weight"] = float(weight_str)

    if Confirm.ask("Configure sandbox?", default=False):
        agent["sandbox"] = _configure_sandbox()

    return agent


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _pick_model() -> str | None:
    try:
        from looper.client import get_anthropic_client
        from looper.display import show_model_selection

        client = get_anthropic_client()
        page = client.models.list(limit=50)
        models = [{"id": m.id} for m in page.data]
        return show_model_selection(models)
    except Exception as exc:
        console.print(f"[red]Failed to list models: {exc}[/]")
        model_str = Prompt.ask("Enter model name manually (or leave blank)", default="")
        return model_str or None


def _configure_sandbox() -> dict:
    all_tools = ["Read", "Write", "Edit", "Bash", "Glob", "Grep", "WebSearch", "WebFetch"]

    console.print(f"  Available tools: {', '.join(all_tools)}")
    tools_str = Prompt.ask(
        "  Tools (comma-separated)", default="Read, Glob, Grep"
    )
    tools = [t.strip() for t in tools_str.split(",") if t.strip()]

    sandbox: dict = {"tools": tools}

    write_patterns = Prompt.ask(
        "  Write file patterns (comma-separated, e.g. 'src/**/*.py, docs/**')",
        default="",
    )
    if write_patterns:
        sandbox["file_patterns_write"] = [p.strip() for p in write_patterns.split(",")]

    if "Bash" in tools:
        bash_cmds = Prompt.ask(
            "  Allowed bash commands (comma-separated, e.g. 'pytest, ruff')",
            default="",
        )
        if bash_cmds:
            sandbox["bash_allow_list"] = [c.strip() for c in bash_cmds.split(",")]

    if "WebSearch" in tools or "WebFetch" in tools:
        sandbox["network"] = True

    return sandbox
