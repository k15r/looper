"""Interactive config builder for looper."""

from __future__ import annotations

from pathlib import Path

import yaml
from rich.console import Console
from rich.prompt import Confirm, Prompt

console = Console()


def run_configure(output_path: str = "looper.yaml") -> None:
    """Walk the user through building a looper config and write it to YAML."""
    console.rule("[bold]Looper Configuration Builder")
    console.print()

    config: dict = {}

    # --- loop settings ---
    config["loop"] = _configure_loop()

    # --- agents ---
    config["agents"] = _configure_agents()

    # --- write ---
    console.print()
    out = Path(output_path)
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


def _configure_agents() -> list[dict]:
    console.print()
    console.print("[bold]Agent configuration[/]")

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

    # prompt: file or inline
    prompt_file = Prompt.ask("Prompt file path (leave blank for inline)", default="")
    if prompt_file:
        agent["prompt_file"] = prompt_file
    else:
        agent["prompt"] = Prompt.ask("Prompt")

    # model
    model = _pick_model()
    if model:
        agent["model"] = model

    # weight
    weight_str = Prompt.ask("Activation probability weight", default="1")
    agent["weight"] = float(weight_str)

    # sandbox
    if Confirm.ask("Configure sandbox?", default=False):
        agent["sandbox"] = _configure_sandbox()

    return agent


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
