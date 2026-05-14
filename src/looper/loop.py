"""Loop controller: orchestrates iterations and checks termination."""

from __future__ import annotations

import asyncio
import logging
import random
import subprocess

from looper import display, git_ops
from looper.executor import run_iteration
from looper.models import AgentConfig, IterationResult, LoopConfig, SandboxSettings
from looper.sandbox import SandboxEnforcer

logger = logging.getLogger(__name__)


def pick_agent(agents: list[AgentConfig]) -> AgentConfig:
    """Select an agent via weighted random choice."""
    weights = [a.weight for a in agents]
    return random.choices(agents, weights=weights, k=1)[0]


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
    agents: list[AgentConfig] | None = None,
) -> tuple[list[IterationResult], str]:
    """Run the execute/commit loop. Returns (results, termination_reason).

    In multi-agent mode (agents is not None), each iteration picks an agent
    via weighted random choice and uses its prompt, model, and sandbox.
    In single-agent mode, the top-level prompt/model/sandbox are used.
    """
    multi_agent = agents is not None and len(agents) > 0
    effective_max = config.effective_max
    results: list[IterationResult] = []
    previous_result: str | None = None

    try:
        for i in range(1, effective_max + 1):
            if multi_agent:
                agent = pick_agent(agents)
                iter_prompt = agent.resolved_prompt()
                iter_model = agent.model or model
                iter_sandbox = agent.sandbox or sandbox
                agent_name = agent.name
            else:
                iter_prompt = prompt
                iter_model = model
                iter_sandbox = sandbox
                agent_name = ""

            display.show_iteration_start(i, effective_max, agent_name=agent_name)

            enforcer = SandboxEnforcer(iter_sandbox, config.on_violation, cwd=cwd)

            result = await run_iteration(
                prompt=iter_prompt,
                iteration=i,
                enforcer=enforcer,
                cwd=cwd,
                model=iter_model,
                previous_result=previous_result,
                follow=follow,
            )
            result.agent_name = agent_name

            sha = git_ops.commit_iteration(
                iteration=i,
                summary=result.result_text[:72],
                cwd=cwd,
                agent_name=agent_name,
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
