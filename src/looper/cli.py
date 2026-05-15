"""Typer CLI -- the main entrypoint for looper."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from looper import LOOPER_DIR, CONFIG_FILE, display
from looper.analyzer import analyze_prompt, prompt_hash
from looper.configure import (
    DEFAULT_OUTPUT,
    list_projects,
    load_config,
    migrate_to_project,
    project_config_path,
    save_config,
)
from looper.loop import run_loop
from looper.models import AgentConfig, LoopConfig, SandboxSettings, ViolationMode

DEFAULT_CONFIG = str(Path(LOOPER_DIR) / CONFIG_FILE)

app = typer.Typer(
    name="looper",
    help="Autonomous execute/commit loop powered by Claude Agent SDK.",
    no_args_is_help=True,
)
console = Console()


def _resolve_model(
    model: str | None,
    select_model: bool,
) -> str | None:
    """Return the model to use, possibly via interactive selection."""
    if model and select_model:
        console.print("[red]Cannot use both --model and --select-model.[/]")
        raise typer.Exit(1)

    if select_model:
        return _interactive_model_selection()

    return model


def _interactive_model_selection() -> str | None:
    from looper.client import get_anthropic_client

    client = get_anthropic_client()
    try:
        page = client.models.list(limit=50)
        models = [{"id": m.id} for m in page.data]
    except Exception as exc:
        console.print(f"[red]Failed to list models: {exc}[/]")
        raise typer.Exit(1)

    selected = display.show_model_selection(models)
    if not selected:
        raise typer.Exit(1)

    console.print(f"Using model: [bold]{selected}[/]")
    return selected


def _resolve_project(
    project: str | None,
    config: Path | None,
) -> Path | None:
    """Resolve --project to a config path, or return the explicit --config path.

    When project is the empty string (flag given without a value), launches
    an interactive picker.
    """
    if project is not None and config is not None:
        console.print("[red]Cannot use both --project and --config.[/]")
        raise typer.Exit(1)

    if project is not None:
        if project == "":
            projects = list_projects()
            selected = display.show_project_selection(projects)
            if not selected:
                raise typer.Exit(1)
            project = selected
        cfg = Path(project_config_path(project))
        if not cfg.is_file():
            console.print(f"[red]Project config not found: {cfg}[/]")
            raise typer.Exit(1)
        console.print(f"[dim]Using project: {project}[/]")
        return cfg

    return config


def _load_config(config_path: Path) -> dict:
    """Load a YAML config file and return its contents as a dict."""
    data = load_config(str(config_path))
    if not data:
        console.print(f"[red]Config file is empty or invalid: {config_path}[/]")
        raise typer.Exit(1)
    return data


def _build_agent_config(raw: dict, default_name: str = "agent") -> AgentConfig:
    """Parse a single agent config dict into an AgentConfig."""
    sandbox = None
    if "sandbox" in raw:
        sandbox = SandboxSettings.model_validate(raw["sandbox"])
    return AgentConfig(
        name=raw.get("name", default_name),
        prompt=raw.get("prompt"),
        prompt_file=raw.get("prompt_file"),
        model=raw.get("model"),
        weight=raw.get("weight", 1.0),
        sandbox=sandbox,
        prompt_hash=raw.get("_prompt_hash"),
    )


def _build_agents_from_config(cfg_data: dict) -> list[AgentConfig]:
    """Parse the agents list from a config dict."""
    raw_agents = cfg_data.get("agents", [])
    if not raw_agents:
        return []
    return [_build_agent_config(raw) for raw in raw_agents]


def _build_hook_agent(cfg_data: dict, key: str) -> AgentConfig | None:
    """Parse an optional setup/teardown agent from the config."""
    raw = cfg_data.get(key)
    if not raw:
        return None
    agent = _build_agent_config(raw, default_name=key)
    if not agent.prompt and not agent.prompt_file:
        console.print(f"[red]{key} has neither prompt nor prompt_file.[/]")
        raise typer.Exit(1)
    return agent


def _build_loop_config(cfg_data: dict, **cli_overrides) -> LoopConfig:
    """Build LoopConfig from config file loop section + CLI flag overrides."""
    loop_section = cfg_data.get("loop", {})
    return LoopConfig(
        max_iterations=cli_overrides.get("max_iterations") or loop_section.get("max_iterations"),
        success_condition=(
            cli_overrides.get("success_condition") or loop_section.get("success_condition")
        ),
        ignore_exit=cli_overrides.get("ignore_exit") or loop_section.get("ignore_exit", False),
        on_violation=cli_overrides.get("on_violation", ViolationMode.DENY),
    )


@app.command("refine")
def refine_cmd(
    prompt: Optional[str] = typer.Argument(  # noqa: UP007
        None,
        help="Initial prompt text to refine (standalone mode).",
    ),
    prompt_file: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--prompt-file",
        "-f",
        help="Read the initial prompt from a file (standalone mode).",
    ),
    output: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--output",
        "-o",
        help="Write the refined prompt to this file (standalone mode).",
    ),
    config: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--config",
        "-c",
        help="Load a looper config and refine its agents/setup/teardown.",
    ),
    project: Optional[str] = typer.Option(  # noqa: UP007
        None,
        "--project",
        "-p",
        help="Select a named project to refine (from .looper/projects/).",
    ),
    model: Optional[str] = typer.Option(  # noqa: UP007
        None,
        "--model",
        "-m",
        help="Model to use for the refinement conversation.",
    ),
    fleet: bool = typer.Option(
        False,
        "--fleet",
        help="Refine all agents holistically in one conversation.",
    ),
) -> None:
    """Interactively refine prompts with Claude.

    Three modes:

    \b
    Standalone: pass a prompt or --prompt-file to refine a single prompt.
    Config:     pass --config, --project, or omit to auto-detect
                .looper/config.yaml and refine agents in-place.
    Fleet:      pass --fleet to refine the entire agent fleet holistically.
    """
    resolved = _resolve_project(project, config)
    config = resolved or config

    # --- fleet mode ---
    if fleet:
        cfg_path = config or Path(DEFAULT_CONFIG)
        if not cfg_path.is_file():
            console.print(f"[red]Config file not found: {cfg_path}[/]")
            raise typer.Exit(1)
        from looper.refine import run_refine_fleet

        cfg_data = _load_config(cfg_path)
        run_refine_fleet(cfg_data, str(cfg_path), model=model)
        return

    # --- config-aware mode ---
    if config or (not prompt and not prompt_file):
        cfg_path = config or Path(DEFAULT_CONFIG)
        if cfg_path.is_file():
            from looper.refine import run_refine_config

            cfg_data = _load_config(cfg_path)
            run_refine_config(cfg_data, str(cfg_path), model=model)
            return

        if config:
            console.print(f"[red]Config file not found: {cfg_path}[/]")
            raise typer.Exit(1)

        # no config and no prompt -- fall through to standalone from-scratch mode

    # --- standalone mode ---
    from looper.refine import run_refine_session

    initial = ""
    if prompt and prompt_file:
        console.print("[red]Cannot use both PROMPT argument and --prompt-file.[/]")
        raise typer.Exit(1)

    if prompt_file:
        try:
            initial = prompt_file.read_text().strip()
        except OSError as exc:
            console.print(f"[red]Failed to read prompt file: {exc}[/]")
            raise typer.Exit(1)
    elif prompt:
        initial = prompt

    result = run_refine_session(initial_content=initial, model=model)
    if result is None:
        raise typer.Exit(0)

    if output:
        out_path = output.resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(result + "\n")
        console.print(f"[green]Refined prompt written to {out_path}[/]")
    else:
        dest = typer.prompt("Save to file (leave blank to print only)", default="")
        if dest.strip():
            p = Path(dest.strip()).resolve()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(result + "\n")
            console.print(f"[green]Refined prompt written to {p}[/]")
        else:
            console.print("\n[bold]Refined prompt:[/]")
            console.print(result)


@app.command("configure")
def configure_cmd(
    output: str = typer.Option(
        DEFAULT_CONFIG,
        "--output",
        "-o",
        help="Output file path for the generated config.",
    ),
    project: Optional[str] = typer.Option(  # noqa: UP007
        None,
        "--project",
        "-p",
        help="Create or reconfigure a named project in .looper/projects/.",
    ),
) -> None:
    """Interactively build a looper config file."""
    from looper.configure import run_configure

    if project is not None:
        if project == "":
            project = typer.prompt("Project name")
        output = project_config_path(project)
        console.print(f"[dim]Configuring project: {project}[/]")

    run_configure(output_path=output)


@app.command("projects")
def projects_cmd() -> None:
    """List available projects in .looper/projects/."""
    from rich.table import Table

    projects = list_projects()
    if not projects:
        console.print("[dim]No projects found in .looper/projects/[/]")
        console.print("  Create one with: looper configure --project <name>")
        return

    table = Table(title="Projects")
    table.add_column("Name", style="bold cyan")
    table.add_column("Agents")
    table.add_column("Path", style="dim")

    for p in projects:
        agents = ", ".join(p["agents"]) if p["agents"] else "(none)"
        table.add_row(p["name"], agents, p["path"])

    console.print(table)


@app.command("migrate")
def migrate_cmd(
    project_name: str = typer.Argument(
        ...,
        help="Name for the new project.",
    ),
    config: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--config",
        "-c",
        help="Config file to migrate (default: .looper/config.yaml).",
    ),
    remove: bool = typer.Option(
        False,
        "--remove",
        help="Remove the source config after migration.",
    ),
) -> None:
    """Migrate a standalone config into a named project."""
    source = str(config) if config else DEFAULT_CONFIG
    if not Path(source).is_file():
        console.print(f"[red]Config not found: {source}[/]")
        raise typer.Exit(1)

    dest = project_config_path(project_name)
    if Path(dest).is_file():
        console.print(f"[red]Project '{project_name}' already exists: {dest}[/]")
        raise typer.Exit(1)

    try:
        new_path = migrate_to_project(source, project_name, remove_source=remove)
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1)

    console.print(f"[green]Migrated to project '{project_name}': {new_path}[/]")


@app.command("run")
def run_cmd(
    prompt: Optional[str] = typer.Argument(  # noqa: UP007
        None,
        help="The task prompt (single-agent mode).",
    ),
    model: Optional[str] = typer.Option(  # noqa: UP007
        None,
        "--model",
        "-m",
        help="Claude model to use. In multi-agent mode, overrides all agents.",
    ),
    select_model: bool = typer.Option(
        False,
        "--select-model",
        help="Interactively pick from available models.",
    ),
    max_iterations: Optional[int] = typer.Option(  # noqa: UP007
        None,
        "--max-iterations",
        "-n",
        help="Hard cap on iterations.",
    ),
    success_condition: Optional[str] = typer.Option(  # noqa: UP007
        None,
        "--success-condition",
        "-s",
        help="Shell command; stop when exit code 0.",
    ),
    ignore_exit: bool = typer.Option(
        False,
        "--ignore-exit",
        help="Ignore agent exit signal; run until max iterations or Ctrl+C.",
    ),
    on_violation: ViolationMode = typer.Option(
        ViolationMode.DENY,
        "--on-violation",
        help="Behavior when agent hits sandbox boundary: deny or ask.",
    ),
    config: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--config",
        help="YAML config file.",
    ),
    project: Optional[str] = typer.Option(  # noqa: UP007
        None,
        "--project",
        "-p",
        help="Run a named project from .looper/projects/.",
    ),
    prompt_file: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--prompt-file",
        "-f",
        help="Read the prompt from a file instead of the command line.",
    ),
    reanalyze: bool = typer.Option(
        False,
        "--reanalyze",
        help="Force re-analysis of sandbox settings even if cached.",
    ),
    cwd: Optional[str] = typer.Option(  # noqa: UP007
        None,
        "--cwd",
        help="Working directory (defaults to current directory).",
    ),
    follow: bool = typer.Option(
        False,
        "--follow",
        help="Stream the agent's conversation live to the terminal.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show what would happen without executing.",
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        help="Enable debug logging.",
    ),
) -> None:
    """Run an autonomous execute/commit loop."""
    if verbose:
        logging.basicConfig(level=logging.DEBUG)
    else:
        logging.basicConfig(level=logging.INFO, format="%(message)s")

    resolved = _resolve_project(project, config)
    config = resolved or config

    cfg_data: dict = {}
    if config:
        cfg_data = _load_config(config)
    else:
        auto_config = Path(DEFAULT_CONFIG)
        if auto_config.is_file():
            console.print(f"[dim]Auto-detected config: {auto_config.resolve()}[/]")
            cfg_data = _load_config(auto_config)

    # --- if no usable config, offer project picker ---
    has_content = (
        prompt or prompt_file
        or cfg_data.get("agents")
        or cfg_data.get("prompt")
        or cfg_data.get("prompt_file")
    )
    if not has_content:
        projects = list_projects()
        if projects:
            console.print("[dim]No prompt or agents configured. Found projects:[/]")
            selected = display.show_project_selection(projects)
            if selected:
                config = Path(project_config_path(selected))
                cfg_data = _load_config(config)
                console.print(f"[dim]Using project: {selected}[/]")

    # --- detect multi-agent mode ---
    agents = _build_agents_from_config(cfg_data)
    multi_agent = len(agents) > 0

    if multi_agent:
        if prompt or prompt_file:
            console.print(
                "[yellow]Config contains agents -- ignoring positional prompt / --prompt-file.[/]"
            )
        for a in agents:
            if not a.prompt and not a.prompt_file:
                console.print(f"[red]Agent '{a.name}' has neither prompt nor prompt_file.[/]")
                raise typer.Exit(1)
        effective_prompt = ""
    else:
        # --- single-agent prompt resolution ---
        if prompt and prompt_file:
            console.print("[red]Cannot use both PROMPT argument and --prompt-file.[/]")
            raise typer.Exit(1)

        if prompt_file:
            try:
                effective_prompt = prompt_file.read_text().strip()
            except OSError as exc:
                console.print(f"[red]Failed to read prompt file: {exc}[/]")
                raise typer.Exit(1)
        else:
            effective_prompt = prompt or cfg_data.get("prompt", "")

        if not effective_prompt:
            console.print(
                "[red]No prompt provided. Pass as argument, "
                "--prompt-file, --config, or --project <name>.[/]"
            )
            raise typer.Exit(1)

    # --- resolve working directory ---
    work_dir = os.path.abspath(cwd or cfg_data.get("cwd", "."))

    from looper.git_ops import get_git_root, is_git_repo

    if not is_git_repo(work_dir):
        console.print(
            f"[red]Working directory is not a git repository: {work_dir}[/]\n"
            "  Run looper from inside a git repo, or use --cwd."
        )
        raise typer.Exit(1)

    git_root = get_git_root(work_dir)
    if git_root:
        work_dir = git_root
    console.print(f"[dim]Working directory: {work_dir}[/]")

    # --- resolve model ---
    resolved_model = _resolve_model(
        model or cfg_data.get("model"),
        select_model,
    )

    if multi_agent and resolved_model:
        console.print(f"[yellow]--model overrides all agents to: {resolved_model}[/]")
        for a in agents:
            a.model = resolved_model

    # --- loop config (CLI flags override config file) ---
    loop_config = _build_loop_config(
        cfg_data,
        max_iterations=max_iterations,
        success_condition=success_condition,
        ignore_exit=ignore_exit,
        on_violation=on_violation,
    )

    # --- follow can come from config too ---
    effective_follow = follow or cfg_data.get("loop", {}).get("follow", False)

    sandbox_override = cfg_data.get("sandbox")

    # --- parse setup/teardown hooks ---
    setup_agent = _build_hook_agent(cfg_data, "setup")
    teardown_agent = _build_hook_agent(cfg_data, "teardown")

    if multi_agent:
        console.print(f"[bold]Multi-agent mode: {len(agents)} agents configured[/]")
        for a in agents:
            pct = a.weight / sum(ag.weight for ag in agents) * 100
            console.print(f"  [cyan]{a.name}[/] -- weight {a.weight} ({pct:.0f}%), model: {a.model or '(default)'}")
    if setup_agent:
        console.print(f"  [dim]setup:[/] {setup_agent.prompt_file or '(inline)'}")
    if teardown_agent:
        console.print(f"  [dim]teardown:[/] {teardown_agent.prompt_file or '(inline)'}")

    config_path = str(config) if config else DEFAULT_CONFIG
    asyncio.run(
        _run_async(
            prompt=effective_prompt,
            model=resolved_model,
            loop_config=loop_config,
            sandbox_override=sandbox_override,
            reanalyze=reanalyze,
            work_dir=work_dir,
            dry_run=dry_run,
            follow=effective_follow,
            agents=agents if multi_agent else None,
            setup_agent=setup_agent,
            teardown_agent=teardown_agent,
            config_path=config_path,
            cfg_data=cfg_data,
        )
    )


def _persist_sandbox(
    config_path: str,
    cfg_data: dict,
    *,
    agents: list[AgentConfig] | None = None,
    sandbox: SandboxSettings | None = None,
    prompt_hash_value: str | None = None,
) -> None:
    """Write approved sandbox settings and prompt hashes back into the config file."""
    if agents:
        raw_agents = cfg_data.get("agents", [])
        agent_map = {a["name"]: a for a in raw_agents}
        for a in agents:
            if a.sandbox and a.name in agent_map:
                agent_map[a.name]["sandbox"] = a.sandbox.model_dump(exclude_defaults=False)
                if a.prompt_hash:
                    agent_map[a.name]["_prompt_hash"] = a.prompt_hash
        cfg_data["agents"] = list(agent_map.values())
    elif sandbox:
        cfg_data["sandbox"] = sandbox.model_dump(exclude_defaults=False)
        if prompt_hash_value:
            cfg_data["_prompt_hash"] = prompt_hash_value

    save_config(cfg_data, config_path)
    console.print("[dim]Sandbox settings persisted to config.[/]")


def _needs_analysis(
    agent: AgentConfig,
    reanalyze: bool,
) -> bool:
    """Determine whether an agent's sandbox needs (re-)analysis."""
    if reanalyze:
        return True
    if not agent.sandbox:
        return True
    if not agent.prompt_hash:
        return True
    current = prompt_hash(agent.resolved_prompt())
    if current != agent.prompt_hash:
        return True
    return False


async def _run_async(
    prompt: str,
    model: str | None,
    loop_config: LoopConfig,
    sandbox_override: dict | None,
    reanalyze: bool,
    work_dir: str,
    dry_run: bool,
    follow: bool = False,
    agents: list[AgentConfig] | None = None,
    setup_agent: AgentConfig | None = None,
    teardown_agent: AgentConfig | None = None,
    config_path: str = DEFAULT_OUTPUT,
    cfg_data: dict | None = None,
) -> None:
    multi_agent = agents is not None and len(agents) > 0
    cfg_data = cfg_data or {}
    sandbox_changed = False

    async def _resolve_agent_sandbox(a: AgentConfig, label: str) -> None:
        nonlocal sandbox_changed
        if not _needs_analysis(a, reanalyze):
            console.print(f"  [dim]{label}: using cached sandbox[/]")
            return

        console.print(f"\n[bold]Analyzing prompt for {label}...[/]")
        suggested = await analyze_prompt(a.resolved_prompt(), cwd=work_dir)
        console.print(f"\n[bold]Sandbox for {label}:[/]")
        approved = display.show_sandbox_for_approval(suggested)
        if approved is None:
            console.print(f"[yellow]Sandbox for {label} rejected. Aborting.[/]")
            raise typer.Exit(0)
        a.sandbox = approved
        a.prompt_hash = prompt_hash(a.resolved_prompt())
        sandbox_changed = True

    # --- Phase 1: Determine sandbox settings ---
    if multi_agent:
        sandbox = SandboxSettings()
        for a in agents:
            await _resolve_agent_sandbox(a, f"agent '{a.name}'")
    else:
        current_hash = prompt_hash(prompt)
        stored_hash = cfg_data.get("_prompt_hash")
        has_sandbox = sandbox_override is not None
        need_analysis = reanalyze or not has_sandbox or not stored_hash or stored_hash != current_hash

        if need_analysis:
            console.print("[bold]Analyzing prompt...[/]")
            sandbox = await analyze_prompt(prompt, cwd=work_dir)

            approved = display.show_sandbox_for_approval(sandbox)
            if approved is None:
                console.print("[yellow]Rejected. Aborting.[/]")
                raise typer.Exit(0)
            if approved != sandbox:
                sandbox_changed = True
            sandbox = approved
            sandbox_changed = True
        else:
            sandbox = SandboxSettings.model_validate(sandbox_override)
            console.print("[dim]Using cached sandbox settings.[/]")

    if setup_agent:
        await _resolve_agent_sandbox(setup_agent, "setup")
    if teardown_agent:
        await _resolve_agent_sandbox(teardown_agent, "teardown")

    # --- Phase 1b: Persist approved sandbox settings ---
    if sandbox_changed:
        _persist_sandbox(
            config_path, cfg_data,
            agents=agents if multi_agent else None,
            sandbox=sandbox if not multi_agent else None,
            prompt_hash_value=prompt_hash(prompt) if not multi_agent else None,
        )

    if dry_run:
        console.print("[yellow]Dry run -- would start loop with the above settings.[/]")
        if not multi_agent:
            console.print(f"  Prompt: {prompt[:100]}...")
        console.print(f"  Max iterations: {loop_config.effective_max}")
        console.print(f"  Model: {model or '(default)'}")
        raise typer.Exit(0)

    # --- Phase 3: Execute loop ---
    console.print()
    console.rule("[bold]Starting loop")
    results, reason = await run_loop(
        prompt=prompt,
        sandbox=sandbox,
        config=loop_config,
        cwd=work_dir,
        model=model,
        follow=follow,
        agents=agents,
        setup_agent=setup_agent,
        teardown_agent=teardown_agent,
    )

    # --- Phase 4: Summary ---
    display.show_summary(results, reason)
