"""Git operations for the execute/commit loop."""

from __future__ import annotations

import logging
import subprocess

from rich.console import Console

logger = logging.getLogger(__name__)
console = Console()


def is_git_repo(cwd: str) -> bool:
    """Return True if cwd is inside a git repository."""
    result = subprocess.run(
        ["git", "rev-parse", "--git-dir"],
        cwd=cwd,
        capture_output=True,
    )
    return result.returncode == 0


def get_git_root(cwd: str) -> str | None:
    """Return the root of the git repository containing cwd."""
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        return result.stdout.strip()
    return None


def has_changes(cwd: str) -> bool:
    """Return True if the working tree has uncommitted changes."""
    result = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    return bool(result.stdout.strip())


def commit_iteration(
    iteration: int, summary: str, cwd: str, agent_name: str = ""
) -> str | None:
    """Stage all changes and commit. Returns the short SHA, or None if nothing to commit."""
    if not is_git_repo(cwd):
        console.print(f"  [yellow]Warning: {cwd} is not a git repository, skipping commit[/]")
        return None

    if not has_changes(cwd):
        console.print(f"  [yellow]Warning: no changes detected in {cwd}, skipping commit[/]")
        return None

    subprocess.run(["git", "add", "-A"], cwd=cwd, check=True)

    clean_summary = summary.replace("\n", " ").strip()[:72]
    agent_tag = f" ({agent_name})" if agent_name else ""
    message = f"looper: iteration {iteration}{agent_tag} -- {clean_summary}"

    subprocess.run(
        ["git", "commit", "-m", message],
        cwd=cwd,
        capture_output=True,
        check=True,
    )

    result = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def get_recent_looper_commits(cwd: str, count: int = 20) -> list[str]:
    """Return recent commit one-liners that match looper commits."""
    result = subprocess.run(
        ["git", "log", f"--max-count={count}", "--oneline", "--grep=looper:"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip().splitlines()
