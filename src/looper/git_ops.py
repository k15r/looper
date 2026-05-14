"""Git operations for the execute/commit loop."""

from __future__ import annotations

import logging
import subprocess

logger = logging.getLogger(__name__)


def has_changes(cwd: str) -> bool:
    """Return True if the working tree has uncommitted changes."""
    result = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    return bool(result.stdout.strip())


def commit_iteration(iteration: int, summary: str, cwd: str) -> str | None:
    """Stage all changes and commit. Returns the short SHA, or None if nothing to commit."""
    if not has_changes(cwd):
        logger.info("No changes to commit for iteration %d", iteration)
        return None

    subprocess.run(["git", "add", "-A"], cwd=cwd, check=True)

    clean_summary = summary.replace("\n", " ").strip()[:72]
    message = f"looper: iteration {iteration} -- {clean_summary}"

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
