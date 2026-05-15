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

from looper import LOOPER_DIR, CONFIG_FILE, PROMPTS_DIR, PROJECTS_DIR

console = Console()
_path_completer = PathCompleter(expanduser=True)

DEFAULT_OUTPUT = str(Path(LOOPER_DIR) / CONFIG_FILE)


def list_projects() -> list[dict]:
    """Scan .looper/projects/ and return metadata for each project.

    Returns a list of dicts: {"name", "path", "agents", "loop"}.
    """
    projects_root = Path(LOOPER_DIR) / PROJECTS_DIR
    if not projects_root.is_dir():
        return []

    results: list[dict] = []
    for child in sorted(projects_root.iterdir()):
        cfg_path = child / CONFIG_FILE
        if not child.is_dir() or not cfg_path.is_file():
            continue
        data = load_config(str(cfg_path))
        if not data:
            continue
        agents = data.get("agents", [])
        results.append({
            "name": child.name,
            "path": str(cfg_path),
            "agents": [a.get("name", "?") for a in agents],
            "loop": data.get("loop", {}),
        })
    return results


def project_config_path(project_name: str) -> str:
    """Return the config file path for a named project."""
    return str(Path(LOOPER_DIR) / PROJECTS_DIR / project_name / CONFIG_FILE)


def migrate_to_project(
    source_config: str,
    project_name: str,
    *,
    remove_source: bool = False,
) -> str:
    """Migrate a standalone config into a named project.

    Copies the config and all referenced prompt files into
    .looper/projects/<name>/, updating prompt_file paths to be
    project-relative. Returns the new config path.
    """
    import shutil

    src = Path(source_config)
    if not src.is_file():
        raise FileNotFoundError(f"Source config not found: {source_config}")

    data = load_config(source_config)
    if not data:
        raise ValueError(f"Source config is empty or invalid: {source_config}")

    project_dir = Path(LOOPER_DIR) / PROJECTS_DIR / project_name
    project_prompts = project_dir / PROMPTS_DIR
    project_prompts.mkdir(parents=True, exist_ok=True)

    def _migrate_prompt(entry: dict) -> None:
        pf = entry.get("prompt_file")
        if not pf:
            return
        src_file = Path(pf)
        if not src_file.is_file():
            return
        dest = project_prompts / src_file.name
        shutil.copy2(str(src_file), str(dest))
        entry["prompt_file"] = str(dest)

    for agent in data.get("agents", []):
        _migrate_prompt(agent)

    if data.get("setup"):
        _migrate_prompt(data["setup"])
    if data.get("teardown"):
        _migrate_prompt(data["teardown"])

    if data.get("prompt_file"):
        _migrate_prompt(data)

    dest_config = project_dir / CONFIG_FILE
    save_config(data, str(dest_config))

    if remove_source:
        src.unlink()
        console.print(f"[dim]Removed source config: {src}[/]")

    return str(dest_config)


def _ask_file_path(label: str, default: str = "") -> str:
    """Prompt for a file path with tab-completion."""
    return pt_prompt(f"{label}: ", completer=_path_completer, default=default).strip()


def _edit_in_editor(content: str, suffix: str = ".md") -> str:
    """Open content in $EDITOR and return the edited text."""
    import os
    import subprocess
    import tempfile

    editor = os.environ.get("EDITOR") or os.environ.get("VISUAL") or "vi"

    with tempfile.NamedTemporaryFile(suffix=suffix, mode="w", delete=False) as f:
        f.write(content)
        tmp_path = f.name

    try:
        subprocess.run([editor, tmp_path], check=True)
        return Path(tmp_path).read_text()
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        console.print(f"[red]Editor failed: {exc}[/]")
        return content
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def load_config(config_path: str = DEFAULT_OUTPUT) -> dict:
    """Load an existing config, returning {} if the file doesn't exist."""
    p = Path(config_path)
    if not p.is_file():
        return {}
    try:
        data = yaml.safe_load(p.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(config: dict, config_path: str = DEFAULT_OUTPUT) -> None:
    """Write config dict to YAML, creating parent directories as needed."""
    out = Path(config_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(yaml.dump(config, default_flow_style=False, sort_keys=False))
    console.print(f"[green]Config written to {out.resolve()}[/]")


def run_configure(output_path: str = DEFAULT_OUTPUT) -> None:
    """Walk the user through building a looper config and write it to YAML."""
    console.rule("[bold]Looper Configuration Builder")
    console.print()

    existing = load_config(output_path)
    if existing:
        console.print(f"[dim]Loaded existing config from {output_path}[/]")

    existing_loop = existing.get("loop", {})
    existing_agents = existing.get("agents", [])

    config: dict = {}

    # --- loop settings ---
    config["loop"] = _configure_loop(existing_loop)

    # --- agents: reconfigure existing or build new ---
    console.print()
    if existing_agents:
        reuse = Confirm.ask(
            f"Existing config has {len(existing_agents)} agent(s). Reconfigure them?",
            default=True,
        )
        if reuse:
            config["agents"] = _reconfigure_agents(existing_agents, output_path)
        else:
            config["agents"] = _new_agents(output_path)
    else:
        config["agents"] = _new_agents(output_path)

    # --- write ---
    console.print()
    save_config(config, output_path)


def _new_agents(output_path: str) -> list[dict]:
    """Ask whether to auto-split or manually add agents."""
    mode = Prompt.ask(
        r"Agent setup: \[s]plit a prompt automatically or \[m]anual",
        choices=["s", "m"],
        default="s",
    )
    if mode == "s":
        return _configure_agents_from_split(output_path)
    return _configure_agents_manual()


def _configure_loop(existing: dict | None = None) -> dict:
    ex = existing or {}
    console.print("[bold]Loop settings[/]")

    prev_max = str(ex.get("max_iterations", ""))
    max_iter_str = Prompt.ask(
        "Max iterations (leave blank for agent-controlled)", default=prev_max,
    )
    max_iterations = int(max_iter_str) if max_iter_str else None

    success_condition = Prompt.ask(
        "Success condition command (leave blank for none)",
        default=ex.get("success_condition", "") or "",
    ) or None

    ignore_exit = Confirm.ask(
        "Ignore agent exit signal (force all iterations)?",
        default=ex.get("ignore_exit", False),
    )

    on_violation = Prompt.ask(
        "On sandbox violation: deny or ask",
        choices=["deny", "ask"],
        default=ex.get("on_violation", "deny"),
    )

    follow = Confirm.ask(
        "Follow agent output live?",
        default=ex.get("follow", True),
    )

    loop: dict = {"on_violation": on_violation, "follow": follow}
    if max_iterations is not None:
        loop["max_iterations"] = max_iterations
    if success_condition:
        loop["success_condition"] = success_condition
    if ignore_exit:
        loop["ignore_exit"] = True

    return loop


# ---------------------------------------------------------------------------
# Reconfigure existing agents
# ---------------------------------------------------------------------------


def _reconfigure_agents(
    existing_agents: list[dict], output_path: str,
) -> list[dict]:
    """Walk through existing agents, letting the user tweak each one."""
    agents: list[dict] = []

    for raw in existing_agents:
        name = raw.get("name", f"agent-{len(agents) + 1}")
        console.print(f"\n[bold cyan]--- {name} ---[/]")

        name = Prompt.ask("Agent name", default=name)

        prev_pf = raw.get("prompt_file", "")
        prev_prompt = raw.get("prompt", "")
        if prev_pf:
            console.print(f"  [dim]Prompt file:[/] {prev_pf}")
        elif prev_prompt:
            console.print(f"  [dim]Prompt:[/] {prev_prompt[:120]}...")

        if Confirm.ask("  Edit prompt?", default=False):
            if prev_pf:
                prev_content = Path(prev_pf).read_text() if Path(prev_pf).exists() else ""
                edited = _edit_in_editor(prev_content).strip()
                if edited != prev_content.strip():
                    Path(prev_pf).write_text(edited + "\n")
                    console.print(f"  [dim]Updated {prev_pf}[/]")
                agent: dict = {"name": name, "prompt_file": prev_pf}
            elif prev_prompt:
                edited = _edit_in_editor(prev_prompt).strip()
                agent = {"name": name, "prompt": edited}
            else:
                edited = _edit_in_editor("").strip()
                agent = {"name": name, "prompt": edited}
        else:
            agent = {"name": name}
            if prev_pf:
                agent["prompt_file"] = prev_pf
            elif prev_prompt:
                agent["prompt"] = prev_prompt

        prev_model = raw.get("model", "")
        if prev_model:
            console.print(f"  [dim]Model:[/] {prev_model}")
        if Confirm.ask("  Change model?", default=False):
            m = _pick_model()
            if m:
                agent["model"] = m
        elif prev_model:
            agent["model"] = prev_model

        weight = float(Prompt.ask("  Weight", default=str(raw.get("weight", 1))))
        agent["weight"] = weight

        prev_sandbox = raw.get("sandbox")
        if prev_sandbox:
            console.print("  [dim]Has existing sandbox settings[/]")
            if Confirm.ask("  Edit sandbox?", default=False):
                agent["sandbox"] = _configure_sandbox(prev_sandbox)
            else:
                agent["sandbox"] = prev_sandbox
        elif Confirm.ask("  Configure sandbox?", default=False):
            agent["sandbox"] = _configure_sandbox()

        agents.append(agent)

    if Confirm.ask("\nAdd another agent?", default=False):
        more = _configure_agents_manual(start_index=len(agents) + 1)
        agents.extend(more)

    return agents


# ---------------------------------------------------------------------------
# Auto-split: one big prompt -> LLM splits into sub-agents
# ---------------------------------------------------------------------------


def _configure_agents_from_split(output_path: str) -> list[dict]:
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
        return _configure_agents_manual()

    # show the suggestions
    _show_split_suggestions(suggestions)

    choice = Prompt.ask(
        r"\[a]ccept / \[e]dit individually / \[r]estart manually",
        choices=["a", "e", "r"],
        default="a",
    )

    if choice == "r":
        return _configure_agents_manual()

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
            console.print(f"  [dim]Prompt:[/] {prompt[:120]}...")
            if Confirm.ask("  Edit prompt?", default=False):
                prompt = _edit_in_editor(prompt).strip()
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

    # move the source prompt file into .looper/prompts/ to keep it out of the working tree
    if source_path and source_path.exists():
        dest = prompts_dir / f"_source_{source_path.name}"
        import shutil

        shutil.move(str(source_path), str(dest))
        console.print(f"  [yellow]Moved source prompt to {dest}[/]")

    console.print(f"  [dim]All files in .looper/ are automatically denied from agent reads[/]")

    return agents


def _show_split_suggestions(suggestions: list[dict]) -> None:
    table = Table(title="Suggested Agent Split", show_lines=True)
    table.add_column("#", style="bold", width=3)
    table.add_column("Name", style="cyan")
    table.add_column("Model")
    table.add_column("Weight", width=8)

    for i, s in enumerate(suggestions, 1):
        table.add_row(
            str(i),
            s.get("name", "?"),
            s.get("suggested_model", "(none)"),
            str(s.get("suggested_weight", 1)),
        )

    console.print(table)

    for i, s in enumerate(suggestions, 1):
        name = s.get("name", "?")
        prompt_text = s.get("prompt", "(empty)")
        console.print()
        console.print(Panel(prompt_text, title=f"[bold cyan]{i}. {name}[/] prompt", expand=True))


# ---------------------------------------------------------------------------
# Manual: add agents one by one
# ---------------------------------------------------------------------------


def _configure_agents_manual(start_index: int = 1) -> list[dict]:
    console.print()
    console.print("[bold]Manual agent configuration[/]")

    agents: list[dict] = []
    index = start_index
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

    prompt_file = _ask_file_path("Prompt file path (leave blank to open editor)")
    if prompt_file:
        agent["prompt_file"] = prompt_file
    else:
        agent["prompt"] = _edit_in_editor("").strip()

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


def _configure_sandbox(existing: dict | None = None) -> dict:
    ex = existing or {}
    all_tools = ["Read", "Write", "Edit", "Bash", "Glob", "Grep", "WebSearch", "WebFetch"]

    console.print(f"  Available tools: {', '.join(all_tools)}")
    prev_tools = ", ".join(ex.get("tools", ["Read", "Glob", "Grep"]))
    tools_str = Prompt.ask("  Tools (comma-separated)", default=prev_tools)
    tools = [t.strip() for t in tools_str.split(",") if t.strip()]

    sandbox: dict = {"tools": tools}

    prev_read = ", ".join(ex.get("file_patterns_read", []))
    read_patterns = Prompt.ask(
        "  Read file patterns (comma-separated)", default=prev_read or "**/*",
    )
    sandbox["file_patterns_read"] = [p.strip() for p in read_patterns.split(",") if p.strip()]

    prev_write = ", ".join(ex.get("file_patterns_write", []))
    write_patterns = Prompt.ask(
        "  Write file patterns (comma-separated, e.g. 'src/**/*.py, docs/**')",
        default=prev_write,
    )
    if write_patterns:
        sandbox["file_patterns_write"] = [p.strip() for p in write_patterns.split(",")]

    prev_deny = ", ".join(ex.get("file_patterns_deny", []))
    deny_patterns = Prompt.ask(
        "  Deny file patterns (comma-separated, never readable)",
        default=prev_deny,
    )
    if deny_patterns:
        sandbox["file_patterns_deny"] = [p.strip() for p in deny_patterns.split(",")]

    if "Bash" in tools:
        prev_bash = ", ".join(ex.get("bash_allow_list", []))
        bash_cmds = Prompt.ask(
            "  Allowed bash commands (comma-separated, e.g. 'pytest, ruff')",
            default=prev_bash,
        )
        if bash_cmds:
            sandbox["bash_allow_list"] = [c.strip() for c in bash_cmds.split(",")]

    if "WebSearch" in tools or "WebFetch" in tools:
        sandbox["network"] = True
    else:
        sandbox["network"] = ex.get("network", False)

    return sandbox
