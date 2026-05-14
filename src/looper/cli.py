"""Typer CLI -- the main entrypoint for looper."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Optional

import typer
import yaml
from rich.console import Console

from looper import display
from looper.analyzer import analyze_prompt
from looper.loop import run_loop
from looper.models import LoopConfig, SandboxSettings, ViolationMode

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


def _load_claude_settings_env() -> None:
    """Load env vars from ~/.claude/settings.json so the anthropic client
    picks up proxy config (ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN, etc.)."""
    settings_path = Path.home() / ".claude" / "settings.json"
    if not settings_path.exists():
        return
    try:
        import json

        data = json.loads(settings_path.read_text())
        for key, value in data.get("env", {}).items():
            os.environ.setdefault(key, value)
    except Exception:
        pass


def _interactive_model_selection() -> str | None:
    import anthropic

    _load_claude_settings_env()

    base_url = os.environ.get("ANTHROPIC_BASE_URL")
    api_key = os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")

    client = anthropic.Anthropic(
        base_url=base_url,
        api_key=api_key or "not-set",
    )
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
    with open(config_path) as f:
        data = yaml.safe_load(f.read())
    if not isinstance(data, dict):
        console.print("[red]Config file must contain a YAML mapping.[/]")
        raise typer.Exit(1)
    return data


@app.command()
def run(
    prompt: Optional[str] = typer.Argument(  # noqa: UP007
        None,
        help="The task prompt.",
    ),
    model: Optional[str] = typer.Option(  # noqa: UP007
        None,
        "--model",
        "-m",
        help="Claude model to use.",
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
        effective_prompt = prompt or cfg_data.get("prompt")

    if not effective_prompt:
        console.print("[red]No prompt provided. Pass as argument, --prompt-file, or --config.[/]")
        raise typer.Exit(1)

    work_dir = os.path.abspath(cwd or cfg_data.get("cwd", "."))

    resolved_model = _resolve_model(
        model or cfg_data.get("model"),
        select_model,
    )

    loop_config = LoopConfig(
        max_iterations=max_iterations or cfg_data.get("max_iterations"),
        success_condition=success_condition or cfg_data.get("success_condition"),
        indefinite=indefinite or cfg_data.get("indefinite", False),
        on_violation=on_violation,
    )

    sandbox_override = cfg_data.get("sandbox")

    asyncio.run(
        _run_async(
            prompt=effective_prompt,
            model=resolved_model,
            loop_config=loop_config,
            sandbox_override=sandbox_override,
            skip_analysis=skip_analysis,
            work_dir=work_dir,
            dry_run=dry_run,
            follow=follow,
        )
    )


async def _run_async(
    prompt: str,
    model: str | None,
    loop_config: LoopConfig,
    sandbox_override: dict | None,
    skip_analysis: bool,
    work_dir: str,
    dry_run: bool,
    follow: bool = False,
) -> None:
    # --- Phase 1: Determine sandbox settings ---
    if sandbox_override:
        sandbox = SandboxSettings.model_validate(sandbox_override)
        console.print("[dim]Using sandbox settings from config file.[/]")
    elif skip_analysis:
        sandbox = SandboxSettings()
        console.print("[dim]Using default sandbox settings (analysis skipped).[/]")
    else:
        console.print("[bold]Analyzing prompt...[/]")
        sandbox = await analyze_prompt(prompt, model=model)

    # --- Phase 2: User approval ---
    approved = display.show_sandbox_for_approval(sandbox)
    if approved is None:
        console.print("[yellow]Rejected. Aborting.[/]")
        raise typer.Exit(0)
    sandbox = approved

    if dry_run:
        console.print("[yellow]Dry run -- would start loop with the above settings.[/]")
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
    )

    # --- Phase 4: Summary ---
    display.show_summary(results, reason)
