"""Core data models for looper."""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class ViolationMode(str, Enum):
    DENY = "deny"
    ASK = "ask"


class SandboxSettings(BaseModel):
    """Describes what the agent is allowed to do."""

    tools: list[str] = Field(
        default_factory=lambda: ["Read", "Glob", "Grep"],
        description="SDK tools the agent may use",
    )
    file_patterns_read: list[str] = Field(
        default_factory=lambda: ["**/*"],
        description="Glob patterns for files the agent may read",
    )
    file_patterns_write: list[str] = Field(
        default_factory=list,
        description="Glob patterns for files the agent may write/edit",
    )
    file_patterns_deny: list[str] = Field(
        default_factory=list,
        description="Glob patterns or exact paths the agent must NEVER read (overrides allow)",
    )
    bash_allow_list: list[str] = Field(
        default_factory=list,
        description="Shell commands the agent may run (prefix match)",
    )
    network: bool = Field(
        default=False,
        description="Whether WebSearch/WebFetch are allowed",
    )
    risk_assessment: str = Field(
        default="",
        description="Brief explanation of what the prompt intends to do",
    )


class LoopConfig(BaseModel):
    """Controls how the execute/commit loop runs."""

    max_iterations: Optional[int] = Field(
        default=None,
        description="Hard cap on iterations. None means no hard cap (safety cap of 50 applies).",
    )
    success_condition: Optional[str] = Field(
        default=None,
        description="Shell command; loop stops when exit code is 0.",
    )
    ignore_exit: bool = Field(
        default=False,
        description="If true, agent exit signal is ignored; loop runs until max_iterations.",
    )
    on_violation: ViolationMode = Field(
        default=ViolationMode.DENY,
        description="Behavior when agent hits sandbox boundary.",
    )

    @property
    def effective_max(self) -> int:
        """Return the actual iteration limit, applying the safety cap."""
        if self.max_iterations is not None:
            return self.max_iterations
        return 50


class AgentConfig(BaseModel):
    """Configuration for a single agent in multi-agent mode."""

    name: str
    prompt: Optional[str] = Field(
        default=None,
        description="Inline prompt text.",
    )
    prompt_file: Optional[str] = Field(
        default=None,
        description="Path to a file containing the prompt.",
    )
    model: Optional[str] = Field(
        default=None,
        description="Claude model to use for this agent.",
    )
    weight: float = Field(
        default=1.0,
        description="Relative probability weight for agent selection.",
    )
    sandbox: Optional[SandboxSettings] = Field(
        default=None,
        description="Per-agent sandbox settings. Falls back to analysis or defaults.",
    )
    prompt_hash: Optional[str] = Field(
        default=None,
        description="SHA-256 prefix of the prompt at the time sandbox was last analyzed.",
    )

    def resolved_prompt(self) -> str:
        """Return the prompt text, reading from file if needed."""
        if self.prompt:
            return self.prompt
        if self.prompt_file:
            from pathlib import Path

            return Path(self.prompt_file).read_text().strip()
        raise ValueError(f"Agent '{self.name}' has neither prompt nor prompt_file")


AGENT_DONE_MARKER = "[LOOPER:DONE]"
AGENT_EXIT_MARKER = "[LOOPER:EXIT]"


class ToolUseRecord(BaseModel):
    """Audit log entry for a single tool invocation."""

    tool: str
    input_summary: str = ""
    blocked: bool = False
    block_reason: str = ""


class IterationResult(BaseModel):
    """Outcome of a single loop iteration."""

    iteration: int
    agent_name: str = ""
    result_text: str = ""
    agent_signaled_done: bool = False
    agent_signaled_exit: bool = False
    tool_uses: list[ToolUseRecord] = Field(default_factory=list)
    commit_sha: Optional[str] = None
    success_condition_met: bool = False
