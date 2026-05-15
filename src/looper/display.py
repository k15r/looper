"""Rich terminal output for sandbox approval and progress display."""

from __future__ import annotations

import os
import subprocess
import tempfile

import yaml
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

from looper.models import IterationResult, SandboxSettings

console = Console()


def show_sandbox_for_approval(settings: SandboxSettings) -> SandboxSettings | None:
    """Display sandbox settings and get user approval.

    Returns the (possibly edited) settings, or None if rejected.
    """
    _render_settings(settings)
    console.print()

    choice = Prompt.ask(
        r"\[a]pprove / \[e]dit / \[r]eject",
        choices=["a", "e", "r"],
        default="a",
    )

    if choice == "r":
        return None
    if choice == "e":
        return _edit_settings(settings)
    return settings


def _render_settings(settings: SandboxSettings) -> None:
    table = Table(title="Suggested Sandbox Settings", show_lines=True)
    table.add_column("Setting", style="bold cyan", width=20)
    table.add_column("Value")

    table.add_row("Tools", ", ".join(settings.tools))
    table.add_row("Read patterns", "\n".join(settings.file_patterns_read) or "(none)")
    table.add_row("Write patterns", "\n".join(settings.file_patterns_write) or "(none)")
    table.add_row("Bash allow list", "\n".join(settings.bash_allow_list) or "(none)")
    deny_lines = [".looper/** (always blocked)"]
    if settings.file_patterns_deny:
        deny_lines.extend(settings.file_patterns_deny)
    table.add_row("Deny patterns", "\n".join(deny_lines))
    table.add_row("Network", "yes" if settings.network else "no")
    table.add_row("Risk assessment", settings.risk_assessment or "(none)")

    console.print(Panel(table))


def _edit_settings(settings: SandboxSettings) -> SandboxSettings | None:
    """Open settings as YAML in $EDITOR for the user to modify."""
    data = settings.model_dump()
    raw = yaml.dump(data, default_flow_style=False, sort_keys=False)

    with tempfile.NamedTemporaryFile(suffix=".yaml", mode="w", delete=False) as f:
        f.write(raw)
        tmp_path = f.name

    try:
        editor = os.environ.get("EDITOR", "vi")
        subprocess.run([editor, tmp_path], check=True)  # noqa: S603
        with open(tmp_path) as f:
            edited = yaml.safe_load(f.read())
        return SandboxSettings.model_validate(edited)
    except Exception as exc:
        console.print(f"[red]Failed to parse edited settings: {exc}[/]")
        return None
    finally:
        os.unlink(tmp_path)


def show_iteration_start(iteration: int, max_iter: int, agent_name: str = "") -> None:
    console.print()
    label = f"[bold blue]Iteration {iteration}/{max_iter}"
    if agent_name:
        label += f" [bold cyan]({agent_name})"
    console.rule(label)


def show_iteration_result(result: IterationResult) -> None:
    status = "[green]done[/]" if result.agent_signaled_done else "[yellow]continuing[/]"
    console.print(f"  Status: {status}")
    if result.commit_sha:
        console.print(f"  Commit: [dim]{result.commit_sha}[/]")
    blocked = [t for t in result.tool_uses if t.blocked]
    if blocked:
        console.print(f"  [red]Blocked tool uses: {len(blocked)}[/]")


def show_summary(results: list[IterationResult], reason: str) -> None:
    console.print()
    console.rule("[bold green]Loop Complete")
    console.print(f"  Iterations: {len(results)}")
    console.print(f"  Termination: {reason}")

    total_tools = sum(len(r.tool_uses) for r in results)
    total_blocked = sum(1 for r in results for t in r.tool_uses if t.blocked)
    console.print(f"  Tool uses: {total_tools} ({total_blocked} blocked)")

    # per-agent breakdown if multi-agent
    agent_names = {r.agent_name for r in results if r.agent_name}
    if agent_names:
        console.print()
        console.print("  [bold]Per-agent breakdown:[/]")
        for name in sorted(agent_names):
            agent_results = [r for r in results if r.agent_name == name]
            agent_commits = sum(1 for r in agent_results if r.commit_sha)
            console.print(
                f"    {name}: {len(agent_results)} iterations, {agent_commits} commits"
            )

    commits = [r for r in results if r.commit_sha]
    if commits:
        console.print(f"  Commits: {len(commits)}")
        for r in commits:
            tag = f" ({r.agent_name})" if r.agent_name else ""
            console.print(f"    [dim]{r.commit_sha}{tag}[/]")


def show_project_selection(projects: list[dict]) -> str | None:
    """Display a numbered list of projects and return the selected name."""
    if not projects:
        console.print("[red]No projects found in .looper/projects/[/]")
        return None

    table = Table(title="Available Projects")
    table.add_column("#", style="bold", width=4)
    table.add_column("Project", style="cyan")
    table.add_column("Agents")
    table.add_column("Models", style="dim")

    for i, p in enumerate(projects, 1):
        agents = p.get("agents", [])
        agent_names = ", ".join(agents) if agents else "(none)"
        table.add_row(str(i), p["name"], agent_names, "")

    console.print(table)

    choice = Prompt.ask(f"Select project [1-{len(projects)}]")
    try:
        idx = int(choice) - 1
        if 0 <= idx < len(projects):
            return projects[idx]["name"]
    except ValueError:
        pass

    console.print("[red]Invalid selection.[/]")
    return None


def show_model_selection(models: list[dict]) -> str | None:
    """Display a numbered list of models and return the selected model ID."""
    if not models:
        console.print("[red]No models available.[/]")
        return None

    table = Table(title="Available Models")
    table.add_column("#", style="bold", width=4)
    table.add_column("Model ID")

    for i, m in enumerate(models, 1):
        table.add_row(str(i), m["id"])

    console.print(table)

    choice = Prompt.ask(f"Select model [1-{len(models)}]")
    try:
        idx = int(choice) - 1
        if 0 <= idx < len(models):
            return models[idx]["id"]
    except ValueError:
        pass

    console.print("[red]Invalid selection.[/]")
    return None
