# looper

Autonomous execute/commit loop powered by the Claude Agent SDK.

Looper takes a prompt, analyzes it to suggest sandbox settings, asks for your
approval, then runs Claude in a loop -- executing, committing, and checking
termination conditions after each iteration.

## Install

```bash
uv sync
```

Requires Python 3.10+.

## Usage

### Single-agent mode

```bash
# Agent decides when it's done (default, safety cap of 50 iterations)
uv run looper run "fix all lint errors"

# Hard cap on iterations
uv run looper run "refactor all functions to use type hints" --max-iterations 5

# Stop when a command succeeds
uv run looper run "make all tests pass" --success-condition "pytest"

# Ignore the agent's exit signal, run until max iterations or Ctrl+C
uv run looper run "continuously lint and fix" --ignore-exit

# Pick a specific model
uv run looper run "add docstrings" --model claude-sonnet-4-20250514

# Interactively select a model from the API
uv run looper run "add docstrings" --select-model

# Stream the agent's conversation live
uv run looper run "fix bugs" --follow

# Read prompt from file
uv run looper run -f task.md --follow

# Preview without executing
uv run looper run "fix bugs" --dry-run
```

### Multi-agent mode

Multiple agents, each with their own prompt, model, and probability weight.
Each iteration randomly selects an agent based on weights.

All looper configuration and prompts live in the `.looper/` directory:

```
.looper/
  config.yaml          # default config (used when no --project is given)
  prompts/
  projects/            # named project configs
    pattern-docs/
      config.yaml
      prompts/
    lint-fix/
      config.yaml
      prompts/
```

```bash
# Build a config interactively (writes to .looper/config.yaml)
uv run looper configure

# Run -- auto-discovers .looper/config.yaml
uv run looper run --follow

# Or point to a specific config
uv run looper run --config .looper/config.yaml --follow
```

### Projects

Projects let you maintain multiple pre-configured setups side by side. Each
project lives in `.looper/projects/<name>/` with its own `config.yaml` and
`prompts/` directory.

```bash
# Create a new project
uv run looper configure --project pattern-docs

# Run a named project
uv run looper run --project pattern-docs --follow

# Interactively pick a project
uv run looper run --project

# List all projects
uv run looper projects

# Refine a project's prompts
uv run looper refine --project pattern-docs

# Migrate an existing config into a project
uv run looper migrate my-project
uv run looper migrate my-project --config path/to/config.yaml
uv run looper migrate my-project --remove   # delete the source config after
```

The `--project` and `--config` flags are mutually exclusive. When neither is
given, looper falls back to `.looper/config.yaml`.

Example `.looper/config.yaml`:

```yaml
loop:
  max_iterations: 20
  on_violation: ask
  follow: true

setup:
  name: prep
  prompt_file: .looper/prompts/prep.md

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

teardown:
  name: validate
  prompt_file: .looper/prompts/validate.md
```

### Setup and teardown hooks

Each iteration can optionally run a **setup** agent before the main agent and a
**teardown** agent after it. These are independent agent invocations with their
own prompts and sandbox settings -- they share no conversation context with the
main agent or each other. Coordination happens via the filesystem.

Typical uses:
- **Setup**: pull latest changes, update a queue file, mark the next work item as in-progress.
- **Teardown**: run linters/tests, revert if failing, update a tracking file.

### Prompt refinement

The `refine` command opens an interactive conversation with Claude to improve
your prompts before running them.

```bash
# Refine a single prompt
uv run looper refine "document all exported functions"

# Refine from a file
uv run looper refine -f task.md -o task-refined.md

# Refine agents in an existing config (auto-detects .looper/config.yaml)
uv run looper refine

# Refine a specific config
uv run looper refine --config .looper/config.yaml
```

In config mode, you can browse agents, refine individual prompts, add new
agents, or remove existing ones. Commands inside the session:
`/done` (finalize), `/show` (show current draft), `/quit` (exit), `/back` (return to menu).

### Fleet-wide refinement

Fleet mode lets the LLM see all agents (setup, main agents, teardown) at once
and reason holistically about the entire pipeline. It can rewrite prompts, add
or remove agents, and adjust metadata (names, weights, models).

```bash
# Jump straight into fleet mode
uv run looper refine --fleet

# Fleet mode for a specific project
uv run looper refine --project pattern-docs --fleet
```

You can also enter fleet mode from the config menu by pressing `f`.

The LLM is not responsible for security/sandbox settings, but it can leave
advisory hints as YAML frontmatter at the top of each prompt file:

```markdown
---
writes_to:
  - docs/**/*.md
tools_hint: [Read, Write, Edit, Glob, Grep]
bash_commands: [ruff]
needs_network: false
notes: "Only touches documentation files"
---

Your actual prompt starts here...
```

Recognized frontmatter keys: `writes_to`, `tools_hint`, `bash_commands`,
`needs_network`, `notes`. These are hints for the security analyzer, not
direct sandbox configuration.

## Commands

### `looper run`

| Flag | Short | Description |
|------|-------|-------------|
| `PROMPT` | | The task prompt (single-agent mode) |
| `--model` | `-m` | Claude model to use; overrides all agents in multi-agent mode |
| `--select-model` | | Interactively pick from available models |
| `--max-iterations` | `-n` | Hard cap on iterations (default safety cap: 50) |
| `--success-condition` | `-s` | Shell command; stop when exit code 0 |
| `--ignore-exit` | | Ignore agent exit signal, run until max iterations or Ctrl+C |
| `--on-violation` | | `deny` (default) or `ask` when sandbox is violated |
| `--config` | | YAML config file (enables multi-agent if it has `agents`) |
| `--project` | `-p` | Run a named project from `.looper/projects/`; interactive picker if no value |
| `--prompt-file` | `-f` | Read prompt from a file |
| `--follow` | | Stream the agent's conversation live |
| `--reanalyze` | | Force re-analysis of sandbox settings even if cached |
| `--cwd` | | Working directory (defaults to git root) |
| `--dry-run` | | Show what would happen without executing |
| `--verbose` | `-v` | Enable debug logging |

### `looper configure`

Interactively build a `.looper/config.yaml`. Supports auto-splitting a single
prompt into multiple sub-agents via Claude, or manual agent-by-agent setup.

| Flag | Short | Description |
|------|-------|-------------|
| `--output` | `-o` | Output file path (default: `.looper/config.yaml`) |
| `--project` | `-p` | Create or reconfigure a named project in `.looper/projects/` |

### `looper refine`

| Flag | Short | Description |
|------|-------|-------------|
| `PROMPT` | | Initial prompt text to refine (standalone mode) |
| `--prompt-file` | `-f` | Read the initial prompt from a file |
| `--output` | `-o` | Write the refined prompt to a file |
| `--config` | `-c` | Load a config and refine its agents in-place |
| `--project` | `-p` | Select a named project to refine |
| `--model` | `-m` | Model to use for the refinement conversation |
| `--fleet` | | Refine all agents holistically in one conversation |

### `looper projects`

List all available projects in `.looper/projects/` with their agent names.

### `looper migrate`

Move a standalone config into a named project, copying prompt files.

| Flag | Short | Description |
|------|-------|-------------|
| `PROJECT_NAME` | | Name for the new project (required) |
| `--config` | `-c` | Source config file (default: `.looper/config.yaml`) |
| `--remove` | | Delete the source config after migration |

## How it works

1. **Analyze** -- each agent's prompt is sent to Claude (read-only) to suggest
   sandbox settings: allowed tools, file patterns, bash commands, network access.
   Approved settings and a prompt hash are persisted to the config file. On
   subsequent runs, analysis is skipped when the prompt is unchanged. Pass
   `--reanalyze` to force a fresh analysis.
2. **Approve** -- settings are displayed for review. Approve, edit, or reject.
   Approved settings are persisted back to the config file.
3. **Loop** -- each iteration runs: setup (optional) → main agent (weighted
   random selection in multi-agent mode) → teardown (optional) → auto-commit.
   Agents have no memory across iterations; all coordination happens via the
   filesystem.
4. **Terminate** -- the loop stops when the agent signals `[LOOPER:EXIT]`, the
   success condition command exits 0, max iterations are reached, or Ctrl+C.
5. **Summary** -- iteration count, termination reason, per-agent breakdown, and
   audit trail.

## Sandbox

Every agent runs inside a sandbox that controls:

- **Tools** -- which SDK tools the agent may use (Read, Write, Edit, Bash, Glob, Grep, WebSearch, WebFetch).
- **File patterns** -- glob patterns for read, write, and deny access.
- **Bash allow list** -- prefix-matched shell commands the agent may run.
- **Network** -- whether WebSearch/WebFetch are permitted.

The `.looper/` directory is always denied from agent access to prevent agents
from reading their own orchestration config.

When `--on-violation ask` is set, sandbox violations prompt you to allow once,
update the sandbox permanently, or deny.
