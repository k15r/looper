"""Sandbox enforcement via PreToolUse hooks."""

from __future__ import annotations

import fnmatch
import logging
import shlex
from typing import Any

from rich.console import Console
from rich.prompt import Prompt

from looper.models import SandboxSettings, ToolUseRecord, ViolationMode

logger = logging.getLogger(__name__)
console = Console()

FILE_TOOLS = {"Read", "Write", "Edit"}
NETWORK_TOOLS = {"WebSearch", "WebFetch"}


class SandboxEnforcer:
    """Builds PreToolUse hooks that enforce a SandboxSettings policy.

    Tracks an audit log of all tool uses and supports live sandbox updates
    when on_violation is 'ask'.
    """

    def __init__(
        self,
        settings: SandboxSettings,
        on_violation: ViolationMode,
        cwd: str | None = None,
    ):
        self.settings = settings
        self.on_violation = on_violation
        self.audit_log: list[ToolUseRecord] = []
        self.cwd = cwd.rstrip("/") + "/" if cwd else None

    def _relativize(self, path: str) -> str:
        """Strip the working directory prefix to get a relative path."""
        if self.cwd and path.startswith(self.cwd):
            return path[len(self.cwd):]
        return path

    @staticmethod
    def _glob_match(path: str, pattern: str) -> bool:
        """Match a path against a pattern with proper ** support.

        fnmatch's ** doesn't match zero directory levels, so we expand
        patterns like 'docs/**/*' into multiple checks:
        'docs/*', 'docs/**/*' (the original).
        """
        if fnmatch.fnmatch(path, pattern):
            return True
        # expand **/ to also match zero levels
        if "**" in pattern:
            collapsed = pattern.replace("**/", "")
            if fnmatch.fnmatch(path, collapsed):
                return True
        return False

    def _matches_file_patterns(self, path: str, patterns: list[str]) -> bool:
        rel = self._relativize(path)
        for pat in patterns:
            if self._glob_match(path, pat) or self._glob_match(rel, pat):
                return True
        return False

    def _command_allowed(self, command: str) -> bool:
        if not self.settings.bash_allow_list:
            return False
        cmd_stripped = command.strip()
        try:
            first_token = shlex.split(cmd_stripped)[0]
        except ValueError:
            first_token = cmd_stripped.split()[0] if cmd_stripped else ""
        for allowed in self.settings.bash_allow_list:
            if cmd_stripped.startswith(allowed) or first_token == allowed:
                return True
        return False

    async def _handle_violation(
        self, tool: str, detail: str, kind: str
    ) -> dict[str, Any]:
        record = ToolUseRecord(
            tool=tool, input_summary=detail, blocked=True, block_reason=f"{kind} not allowed"
        )

        if self.on_violation == ViolationMode.ASK:
            console.print()
            console.print(f"[bold yellow]Sandbox violation:[/] {tool} -> {detail}")
            choice = Prompt.ask(
                r"\[a]llow once / \[u]pdate sandbox / \[d]eny",
                choices=["a", "u", "d"],
                default="d",
            )
            if choice == "a":
                record.blocked = False
                record.block_reason = "allowed once by user"
                self.audit_log.append(record)
                return {}
            if choice == "u":
                self._update_sandbox(tool, detail, kind)
                record.blocked = False
                record.block_reason = "sandbox updated by user"
                self.audit_log.append(record)
                return {}

        self.audit_log.append(record)
        return {"decision": "block", "reason": record.block_reason}

    def _update_sandbox(self, tool: str, detail: str, kind: str) -> None:
        if kind == "file_read":
            self.settings.file_patterns_read.append(detail)
            console.print(f"  [green]Added '{detail}' to read patterns[/]")
        elif kind == "file_write":
            self.settings.file_patterns_write.append(detail)
            console.print(f"  [green]Added '{detail}' to write patterns[/]")
        elif kind == "bash":
            cmd = detail.strip().split()[0] if detail.strip() else detail
            self.settings.bash_allow_list.append(cmd)
            console.print(f"  [green]Added '{cmd}' to bash allow list[/]")
        elif kind == "network":
            self.settings.network = True
            if tool not in self.settings.tools:
                self.settings.tools.append(tool)
            console.print(f"  [green]Enabled network access ({tool})[/]")

    def _is_denied(self, path: str) -> bool:
        """Check if a path matches any deny pattern (exact match or glob)."""
        from looper import LOOPER_DIR

        rel = self._relativize(path)

        # always block access to the .looper directory
        for p in (path, rel):
            if f"/{LOOPER_DIR}/" in p or p.endswith(f"/{LOOPER_DIR}"):
                return True
            normalized = p.lstrip("/")
            if normalized.startswith(f"{LOOPER_DIR}/") or normalized == LOOPER_DIR:
                return True

        for pat in self.settings.file_patterns_deny:
            if path == pat or rel == pat:
                return True
            if fnmatch.fnmatch(path, pat) or fnmatch.fnmatch(rel, pat):
                return True
        return False

    async def enforce_file_access(
        self, input_data: dict[str, Any], tool_use_id: str, context: Any
    ) -> dict[str, Any]:
        tool_input = input_data.get("tool_input", {})
        file_path = tool_input.get("file_path", "") or tool_input.get("path", "")
        tool_name = input_data.get("tool_name", "")

        if self._is_denied(file_path):
            record = ToolUseRecord(
                tool=tool_name, input_summary=file_path,
                blocked=True, block_reason="file is on deny list",
            )
            self.audit_log.append(record)
            return {"decision": "block", "reason": record.block_reason}

        if tool_name in ("Write", "Edit"):
            if not self._matches_file_patterns(file_path, self.settings.file_patterns_write):
                return await self._handle_violation(tool_name, file_path, "file_write")
        elif tool_name == "Read":
            if not self._matches_file_patterns(file_path, self.settings.file_patterns_read):
                return await self._handle_violation(tool_name, file_path, "file_read")

        self.audit_log.append(ToolUseRecord(tool=tool_name, input_summary=file_path))
        return {}

    async def enforce_bash(
        self, input_data: dict[str, Any], tool_use_id: str, context: Any
    ) -> dict[str, Any]:
        command = input_data.get("tool_input", {}).get("command", "")
        if not self._command_allowed(command):
            return await self._handle_violation("Bash", command, "bash")
        self.audit_log.append(ToolUseRecord(tool="Bash", input_summary=command[:120]))
        return {}

    async def enforce_network(
        self, input_data: dict[str, Any], tool_use_id: str, context: Any
    ) -> dict[str, Any]:
        tool_name = input_data.get("tool_name", "")
        url = input_data.get("tool_input", {}).get("url", "(no url)")
        if not self.settings.network:
            return await self._handle_violation(tool_name, url, "network")
        self.audit_log.append(ToolUseRecord(tool=tool_name, input_summary=url[:120]))
        return {}

    async def log_tool_use(
        self, input_data: dict[str, Any], tool_use_id: str, context: Any
    ) -> dict[str, Any]:
        """Catch-all PostToolUse logger for tools without specific enforcement."""
        tool_name = input_data.get("tool_name", "")
        if tool_name not in FILE_TOOLS | NETWORK_TOOLS | {"Bash"}:
            summary = str(input_data.get("tool_input", {}))[:120]
            self.audit_log.append(ToolUseRecord(tool=tool_name, input_summary=summary))
        return {}

    async def can_use_tool(
        self, tool_name: str, tool_input: dict[str, Any], context: Any,
    ) -> dict[str, Any]:
        """Primary permission gate -- called by the SDK before every tool use.

        Returns {"behavior": "allow"} or {"behavior": "deny", "message": ..., "interrupt": False}.
        """
        if tool_name not in self.settings.tools:
            msg = f"Tool '{tool_name}' is not in the allowed tools list"
            self.audit_log.append(ToolUseRecord(
                tool=tool_name, input_summary="", blocked=True, block_reason=msg,
            ))
            return {"behavior": "deny", "message": msg, "interrupt": False}

        file_path = tool_input.get("file_path", "") or tool_input.get("path", "")

        if tool_name in FILE_TOOLS and file_path:
            if self._is_denied(file_path):
                msg = f"Access denied: {file_path} is on the deny list"
                self.audit_log.append(ToolUseRecord(
                    tool=tool_name, input_summary=file_path, blocked=True, block_reason=msg,
                ))
                return {"behavior": "deny", "message": msg, "interrupt": False}

            if tool_name in ("Write", "Edit"):
                if not self._matches_file_patterns(file_path, self.settings.file_patterns_write):
                    msg = f"Write access denied: {file_path} doesn't match write patterns"
                    self.audit_log.append(ToolUseRecord(
                        tool=tool_name, input_summary=file_path, blocked=True, block_reason=msg,
                    ))
                    return {"behavior": "deny", "message": msg, "interrupt": False}
            elif tool_name == "Read":
                if not self._matches_file_patterns(file_path, self.settings.file_patterns_read):
                    msg = f"Read access denied: {file_path} doesn't match read patterns"
                    self.audit_log.append(ToolUseRecord(
                        tool=tool_name, input_summary=file_path, blocked=True, block_reason=msg,
                    ))
                    return {"behavior": "deny", "message": msg, "interrupt": False}

        if tool_name == "Bash":
            command = tool_input.get("command", "")
            if not self._command_allowed(command):
                msg = f"Bash command not allowed: {command[:80]}"
                self.audit_log.append(ToolUseRecord(
                    tool=tool_name, input_summary=command[:120], blocked=True, block_reason=msg,
                ))
                return {"behavior": "deny", "message": msg, "interrupt": False}

        if tool_name in NETWORK_TOOLS and not self.settings.network:
            msg = f"Network access denied for {tool_name}"
            self.audit_log.append(ToolUseRecord(
                tool=tool_name, input_summary="", blocked=True, block_reason=msg,
            ))
            return {"behavior": "deny", "message": msg, "interrupt": False}

        self.audit_log.append(ToolUseRecord(tool=tool_name, input_summary=file_path or ""))
        return {"behavior": "allow", "updated_input": None, "updated_permissions": None}

    def build_hooks(self) -> dict[str, list]:
        """Return hooks dict suitable for ClaudeAgentOptions."""
        from claude_agent_sdk import HookMatcher

        pre_hooks = [
            HookMatcher(matcher="Read|Write|Edit", hooks=[self.enforce_file_access]),
            HookMatcher(matcher="Bash", hooks=[self.enforce_bash]),
            HookMatcher(matcher="WebSearch|WebFetch", hooks=[self.enforce_network]),
        ]
        post_hooks = [
            HookMatcher(matcher=".*", hooks=[self.log_tool_use]),
        ]
        return {
            "PreToolUse": pre_hooks,
            "PostToolUse": post_hooks,
        }
