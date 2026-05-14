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

### Single-agent mode

```bash
# Agent decides when it's done (default, safety cap of 50 iterations)
uv run looper run "fix all lint errors"

# Hard cap on iterations
uv run looper run "refactor all functions to use type hints" --max-iterations 5

# Stop when a command succeeds
uv run looper run "make all tests pass" --success-condition "pytest"

# Run indefinitely (agent completion signal ignored)
uv run looper run "continuously lint and fix" --indefinite

# Pick a specific model
uv run looper run "add docstrings" --model claude-sonnet-4-20250514

# Interactively select a model from the API
uv run looper run "add docstrings" --select-model

# Stream the agent's conversation live
uv run looper run "fix bugs" --follow

# Read prompt from file
uv run looper run -f task.md --follow
```

### Multi-agent mode

Multiple agents, each with their own prompt, model, and probability weight.
Each iteration randomly selects an agent based on weights.

All looper configuration and prompts live in the `.looper/` directory:

```
.looper/
  config.yaml          # main config file
  prompts/             # auto-generated sub-agent prompts
    _source_task.md    # original combined prompt (moved here for isolation)
    documenter.md
    linter.md
    test-writer.md
```

```bash
# Build a config interactively (writes to .looper/config.yaml)
uv run looper configure

# Run -- auto-discovers .looper/config.yaml
uv run looper run --follow

# Or point to a specific config
uv run looper run --config .looper/config.yaml --follow
```

Example `.looper/config.yaml`:

```yaml
loop:
  max_iterations: 20
  on_violation: ask
  follow: true

deny_prompt_files:
  - .looper/prompts/_source_task.md
  - .looper/prompts/documenter.md
  - .looper/prompts/linter.md

agents:
  - name: documenter
    prompt_file: .looper/prompts/documenter.md
    model: anthropic--claude-4.5-haiku
    weight: 40
    sandbox:
      tools: [Read, Write, Edit, Glob, Grep]
      file_patterns_write: ["docs/**/*.md"]

  - name: linter
    prompt: "Find and fix lint issues"
    model: anthropic--claude-4.5-sonnet
    weight: 35
    sandbox:
      tools: [Read, Edit, Bash, Glob, Grep]
      bash_allow_list: [ruff, black]

  - name: test-writer
    prompt: "Add missing unit tests"
    model: anthropic--claude-4.5-haiku
    weight: 25
```

## Options (run)

| Flag | Short | Description |
|------|-------|-------------|
| `PROMPT` | | The task prompt (single-agent mode) |
| `--model` | `-m` | Claude model to use (single-agent) |
| `--select-model` | | Interactively pick from available models |
| `--max-iterations` | `-n` | Hard cap on iterations |
| `--success-condition` | `-s` | Shell command; stop when exit code 0 |
| `--indefinite` | | Ignore agent done signal, run until max or Ctrl+C |
| `--on-violation` | | `deny` (default) or `ask` when sandbox is violated |
| `--config` | | YAML config file (enables multi-agent if it has `agents`) |
| `--prompt-file` | `-f` | Read prompt from a file |
| `--follow` | | Stream the agent's conversation live |
| `--skip-analysis` | | Skip prompt analysis, use defaults or config |
| `--cwd` | | Working directory (defaults to current directory) |
| `--dry-run` | | Show what would happen without executing |

## How It Works

1. **Analyze** -- each agent's prompt is sent to Claude (read-only) to suggest
   sandbox settings: allowed tools, file patterns, bash commands, network access.
2. **Approve** -- settings are displayed for review. Approve, edit, or reject.
3. **Loop** -- each iteration picks an agent (weighted random in multi-agent mode),
   executes the task with the approved sandbox, and commits changes.
4. **Summary** -- iteration count, termination reason, per-agent breakdown, and
   audit trail.
