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
from looper.analyzer import analyze_prompt
from looper.configure import load_config, save_config, DEFAULT_OUTPUT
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


def _load_config(config_path: Path) -> dict:
    """Load a YAML config file and return its contents as a dict."""
    data = load_config(str(config_path))
    if not data:
        console.print(f"[red]Config file is empty or invalid: {config_path}[/]")
        raise typer.Exit(1)
    return data


def _build_agents_from_config(cfg_data: dict) -> list[AgentConfig]:
    """Parse the agents list from a config dict."""
    raw_agents = cfg_data.get("agents", [])
    if not raw_agents:
        return []
    agents = []
    for raw in raw_agents:
        sandbox = None
        if "sandbox" in raw:
            sandbox = SandboxSettings.model_validate(raw["sandbox"])
        agents.append(
            AgentConfig(
                name=raw["name"],
                prompt=raw.get("prompt"),
                prompt_file=raw.get("prompt_file"),
                model=raw.get("model"),
                weight=raw.get("weight", 1.0),
                sandbox=sandbox,
            )
        )
    return agents


def _build_loop_config(cfg_data: dict, **cli_overrides) -> LoopConfig:
    """Build LoopConfig from config file loop section + CLI flag overrides."""
    loop_section = cfg_data.get("loop", {})
    return LoopConfig(
        max_iterations=cli_overrides.get("max_iterations") or loop_section.get("max_iterations"),
        success_condition=(
            cli_overrides.get("success_condition") or loop_section.get("success_condition")
        ),
        indefinite=cli_overrides.get("indefinite") or loop_section.get("indefinite", False),
        on_violation=cli_overrides.get("on_violation", ViolationMode.DENY),
    )


@app.command("configure")
def configure_cmd(
    output: str = typer.Option(
        DEFAULT_CONFIG,
        "--output",
        "-o",
        help="Output file path for the generated config.",
    ),
) -> None:
    """Interactively build a looper config file."""
    from looper.configure import run_configure

    run_configure(output_path=output)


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
        help="Claude model to use (single-agent mode).",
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
    indefinite: bool = typer.Option(
        False,
        "--indefinite",
        help="Ignore agent done signal, run until max or Ctrl+C.",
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
    prompt_file: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--prompt-file",
        "-f",
        help="Read the prompt from a file instead of the command line.",
    ),
    skip_analysis: bool = typer.Option(
        False,
        "--skip-analysis",
        help="Skip prompt analysis, use defaults or config sandbox.",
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

    cfg_data: dict = {}
    if config:
        cfg_data = _load_config(config)
    else:
        auto_config = Path(DEFAULT_CONFIG)
        if auto_config.is_file():
            console.print(f"[dim]Auto-detected config: {auto_config.resolve()}[/]")
            cfg_data = _load_config(auto_config)

    # --- detect multi-agent mode ---
    agents = _build_agents_from_config(cfg_data)
    multi_agent = len(agents) > 0

    if multi_agent:
        if prompt or prompt_file:
            console.print(
                "[yellow]Config contains agents -- ignoring positional prompt / --prompt-file.[/]"
            )
        # validate all agents have a prompt source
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
                "[red]No prompt provided. Pass as argument, --prompt-file, or --config.[/]"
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

    # --- resolve model (single-agent only) ---
    resolved_model: str | None = None
    if not multi_agent:
        resolved_model = _resolve_model(
            model or cfg_data.get("model"),
            select_model,
        )

    # --- loop config (CLI flags override config file) ---
    loop_config = _build_loop_config(
        cfg_data,
        max_iterations=max_iterations,
        success_condition=success_condition,
        indefinite=indefinite,
        on_violation=on_violation,
    )

    # --- follow can come from config too ---
    effective_follow = follow or cfg_data.get("loop", {}).get("follow", False)

    sandbox_override = cfg_data.get("sandbox")

    # --- inject deny list into all agent sandboxes ---
    deny_files = cfg_data.get("deny_prompt_files", [])
    if multi_agent and deny_files:
        for a in agents:
            if a.sandbox is None:
                a.sandbox = SandboxSettings()
            a.sandbox.file_patterns_deny.extend(deny_files)
        console.print(f"[dim]Deny list: {len(deny_files)} prompt file(s) blocked from agent reads[/]")

    if multi_agent:
        console.print(f"[bold]Multi-agent mode: {len(agents)} agents configured[/]")
        for a in agents:
            pct = a.weight / sum(ag.weight for ag in agents) * 100
            console.print(f"  [cyan]{a.name}[/] -- weight {a.weight} ({pct:.0f}%), model: {a.model or '(default)'}")

    config_path = str(config) if config else DEFAULT_CONFIG
    asyncio.run(
        _run_async(
            prompt=effective_prompt,
            model=resolved_model,
            loop_config=loop_config,
            sandbox_override=sandbox_override,
            skip_analysis=skip_analysis,
            work_dir=work_dir,
            dry_run=dry_run,
            follow=effective_follow,
            agents=agents if multi_agent else None,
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
) -> None:
    """Write approved sandbox settings back into the config file."""
    if agents:
        raw_agents = cfg_data.get("agents", [])
        agent_map = {a["name"]: a for a in raw_agents}
        for a in agents:
            if a.sandbox and a.name in agent_map:
                agent_map[a.name]["sandbox"] = a.sandbox.model_dump(exclude_defaults=False)
        cfg_data["agents"] = list(agent_map.values())
    elif sandbox:
        cfg_data["sandbox"] = sandbox.model_dump(exclude_defaults=False)

    save_config(cfg_data, config_path)
    console.print("[dim]Sandbox settings persisted to config.[/]")


async def _run_async(
    prompt: str,
    model: str | None,
    loop_config: LoopConfig,
    sandbox_override: dict | None,
    skip_analysis: bool,
    work_dir: str,
    dry_run: bool,
    follow: bool = False,
    agents: list[AgentConfig] | None = None,
    config_path: str = DEFAULT_OUTPUT,
    cfg_data: dict | None = None,
) -> None:
    multi_agent = agents is not None and len(agents) > 0
    cfg_data = cfg_data or {}
    sandbox_changed = False

    # --- Phase 1: Determine sandbox settings ---
    if multi_agent:
        sandbox = SandboxSettings()
        for a in agents:
            if a.sandbox:
                console.print(f"\n[bold]Sandbox for agent '{a.name}':[/]")
                approved = display.show_sandbox_for_approval(a.sandbox)
                if approved is None:
                    console.print(f"[yellow]Sandbox for '{a.name}' rejected. Aborting.[/]")
                    raise typer.Exit(0)
                a.sandbox = approved
                sandbox_changed = True
            elif not skip_analysis:
                console.print(f"\n[bold]Analyzing prompt for agent '{a.name}'...[/]")
                suggested = await analyze_prompt(a.resolved_prompt(), model=a.model or model)
                approved = display.show_sandbox_for_approval(suggested)
                if approved is None:
                    console.print(f"[yellow]Sandbox for '{a.name}' rejected. Aborting.[/]")
                    raise typer.Exit(0)
                a.sandbox = approved
                sandbox_changed = True
            else:
                a.sandbox = SandboxSettings()
    else:
        if sandbox_override:
            sandbox = SandboxSettings.model_validate(sandbox_override)
            console.print("[dim]Using sandbox settings from config file.[/]")
        elif skip_analysis:
            sandbox = SandboxSettings()
            console.print("[dim]Using default sandbox settings (analysis skipped).[/]")
        else:
            console.print("[bold]Analyzing prompt...[/]")
            sandbox = await analyze_prompt(prompt, model=model)
            sandbox_changed = True

        approved = display.show_sandbox_for_approval(sandbox)
        if approved is None:
            console.print("[yellow]Rejected. Aborting.[/]")
            raise typer.Exit(0)
        if approved != sandbox:
            sandbox_changed = True
        sandbox = approved

    # --- Phase 1b: Persist approved sandbox settings ---
    if sandbox_changed:
        _persist_sandbox(
            config_path, cfg_data,
            agents=agents if multi_agent else None,
            sandbox=sandbox if not multi_agent else None,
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
    )

    # --- Phase 4: Summary ---
    display.show_summary(results, reason)
