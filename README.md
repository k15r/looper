# looper

Autonomous execute/commit loop powered by the Claude Agent SDK.

Looper takes a prompt, analyzes it to suggest sandbox settings, asks for your
approval, then runs Claude in a loop -- executing, committing, and checking
termination conditions after each iteration.

## Install

```bash
uv sync
```

## Usage

```bash
# Agent decides when it's done (default, safety cap of 50 iterations)
uv run looper "fix all lint errors"

# Hard cap on iterations
uv run looper "refactor all functions to use type hints" --max-iterations 5

# Stop when a command succeeds
uv run looper "make all tests pass" --success-condition "pytest"

# Run indefinitely (agent completion signal ignored)
uv run looper "continuously lint and fix" --indefinite

# Pick a specific model
uv run looper "add docstrings" --model claude-sonnet-4-20250514

# Interactively select a model from the API
uv run looper "add docstrings" --select-model

# Load config from YAML
uv run looper --config looper.yaml
```

## Options

| Flag | Short | Description |
|------|-------|-------------|
| `PROMPT` | | The task prompt (positional) |
| `--model` | `-m` | Claude model to use |
| `--select-model` | | Interactively pick from available models |
| `--max-iterations` | `-n` | Hard cap on iterations |
| `--success-condition` | `-s` | Shell command; stop when exit code 0 |
| `--indefinite` | | Ignore agent done signal, run until max or Ctrl+C |
| `--on-violation` | | `deny` (default) or `ask` when sandbox is violated |
| `--config` | | YAML config file |
| `--skip-analysis` | | Skip prompt analysis, use defaults or config |
| `--cwd` | | Working directory (defaults to `.`) |
| `--dry-run` | | Show what would happen without executing |

## How It Works

1. **Analyze** -- the prompt is sent to Claude (read-only) to suggest sandbox
   settings: allowed tools, file patterns, bash commands, network access.
2. **Approve** -- settings are displayed for review. Approve, edit, or reject.
3. **Loop** -- Claude executes the task with the approved sandbox. After each
   iteration, changes are committed and termination conditions are checked.
4. **Summary** -- iteration count, termination reason, git log, and audit trail.
