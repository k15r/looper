"""Shared Anthropic client creation, respecting ~/.claude/settings.json proxy config."""

from __future__ import annotations

import json
import os
from pathlib import Path


def load_claude_settings_env() -> None:
    """Load env vars from ~/.claude/settings.json so the anthropic client
    picks up proxy config (ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN, etc.)."""
    settings_path = Path.home() / ".claude" / "settings.json"
    if not settings_path.exists():
        return
    try:
        data = json.loads(settings_path.read_text())
        for key, value in data.get("env", {}).items():
            os.environ.setdefault(key, value)
    except Exception:
        pass


def get_anthropic_client():
    """Create an Anthropic client configured for the proxy."""
    import anthropic

    load_claude_settings_env()
    base_url = os.environ.get("ANTHROPIC_BASE_URL")
    api_key = os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
    return anthropic.Anthropic(base_url=base_url, api_key=api_key or "not-set")
