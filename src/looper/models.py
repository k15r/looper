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
    indefinite: bool = Field(
        default=False,
        description="If true, agent completion signal is ignored.",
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
        if self.indefinite:
            return 999_999
        return 50


AGENT_DONE_MARKER = "[LOOPER:DONE]"


class ToolUseRecord(BaseModel):
    """Audit log entry for a single tool invocation."""

    tool: str
    input_summary: str = ""
    blocked: bool = False
    block_reason: str = ""


class IterationResult(BaseModel):
    """Outcome of a single loop iteration."""

    iteration: int
    result_text: str = ""
    agent_signaled_done: bool = False
    tool_uses: list[ToolUseRecord] = Field(default_factory=list)
    commit_sha: Optional[str] = None
    success_condition_met: bool = False
