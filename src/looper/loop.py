"""Loop controller: orchestrates iterations and checks termination."""

from __future__ import annotations

import asyncio
import logging
import subprocess

from looper import display, git_ops
from looper.executor import run_iteration
from looper.models import IterationResult, LoopConfig, SandboxSettings
from looper.sandbox import SandboxEnforcer

logger = logging.getLogger(__name__)


def _check_success_condition(cmd: str, cwd: str) -> bool:
    """Run the success condition command and return True if exit code is 0."""
    try:
        result = subprocess.run(
            cmd,
            shell=True,  # noqa: S602
            cwd=cwd,
            capture_output=True,
            timeout=120,
        )
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        logger.warning("Success condition timed out: %s", cmd)
        return False


async def run_loop(
    prompt: str,
    sandbox: SandboxSettings,
    config: LoopConfig,
    cwd: str,
    model: str | None = None,
    follow: bool = False,
) -> tuple[list[IterationResult], str]:
    """Run the execute/commit loop. Returns (results, termination_reason)."""
    effective_max = config.effective_max
    results: list[IterationResult] = []
    previous_result: str | None = None

    try:
        for i in range(1, effective_max + 1):
            display.show_iteration_start(i, effective_max)

            enforcer = SandboxEnforcer(sandbox, config.on_violation)

            result = await run_iteration(
                prompt=prompt,
                iteration=i,
                enforcer=enforcer,
                cwd=cwd,
                model=model,
                previous_result=previous_result,
                follow=follow,
            )

            sha = git_ops.commit_iteration(
                iteration=i,
                summary=result.result_text[:72],
                cwd=cwd,
            )
            result.commit_sha = sha

            if config.success_condition:
                result.success_condition_met = _check_success_condition(
                    config.success_condition, cwd
                )

            results.append(result)
            display.show_iteration_result(result)
            previous_result = result.result_text

            # --- termination checks ---
            if result.agent_signaled_done and not config.indefinite:
                return results, "agent signaled completion"

            if result.success_condition_met:
                return results, f"success condition met: {config.success_condition}"

            if i >= effective_max:
                return results, f"max iterations reached ({effective_max})"

    except KeyboardInterrupt:
        return results, "interrupted by user (Ctrl+C)"
    except asyncio.CancelledError:
        return results, "cancelled"

    return results, "loop ended"
