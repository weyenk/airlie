# Airlie User Documentation

Welcome to the official user documentation for Airlie.

## What is Airlie?

Airlie is an agentic workflow platform that orchestrates AI agents to complete development work end-to-end. It provides a web-based Studio for chat, board management, workflow execution, and agent coordination — all running on top of your own inference engine (OpenAI or Anthropic-compatible HTTP endpoints).

Airlie does not host models. You bring the inference; Airlie provides the agent and workflow layer.

## What this covers

These docs are for **users** — people who want to understand, install, and use Airlie. They cover:

- [Installation and setup](#installation-and-setup)
- [Core concepts](#core-concepts)
- [Using the Studio](#using-the-studio)
- [Running workflows](#running-workflows)
- [Configuration](#configuration)
- [Integrations](#integrations)
- [Troubleshooting](#troubleshooting)

For **agent-facing** documentation (how AI agents should interact with the codebase), see [`AGENTS.md`](../../AGENTS.md) at the repository root.

For the **deep technical reference** (API routes, topology internals, full task table), see [`README.dev.md`](../../README.dev.md) (when available).

## Installation and setup

### Prerequisites

- macOS or Linux
- Three tools: `go-task`, `uv`, and `node@26`

```bash
brew install go-task uv node@26
```

### One-time setup

```bash
task setup
```

This installs the pinned Python and all dependencies into a project-local environment managed by uv, and builds the web app.

### Configure your inference engine

Airlie runs no model. Every catalog model is served by a remote HTTP endpoint. Point it at yours:

```bash
export AIRLIE_WORKFLOW_BASE_URL=https://inference.example.com/v1
export AIRLIE_WORKFLOW_API_KEY=...   # optional
```

Or add these to `airlie.local.yaml` (never committed).

### Verify your setup

```bash
task doctor
```

This validates configuration, checks dependencies, and confirms your engine's `/v1/models` endpoint answers.

### Start the Studio

```bash
task serve
```

The Studio runs at `http://127.0.0.1:8090`.

## Core concepts

### Roles

Roles are named prompts that define what an agent does. Examples: `chief` (generalist), `coder`, `reviewer`, `ux`. Each role has its own model, sampling settings, and tools.

### Board

The board is a Kanban-style task tracker: initiative → epic → story → subtask. Cards move through columns (To do, Approved, Doing, Review, Blocked, Done). Approving a card with a `workflow:<name>` label starts that workflow.

### Workflows

Workflows are directed graphs of steps. Airlie ships with the `story` workflow for development work, but you can define your own under `config/workflows/`.

### Topologies

Topologies control how agents are orchestrated. The default `studio` topology uses a chief agent to plan, routes subtasks to specialist roles, and reviews code. Experimental topologies (`single`, `teams`, `fork`) remain for research.

### Chat

Chat is a conversational interface where you can ask questions, type `/` for commands, and address agents by typing `@name`. Plain chat has readonly tools; repository chat has full write access.

## Using the Studio

### Signing in

The first admin creates an invite link:

```bash
task auth:admin
```

Then invite people:

```bash
task auth:invite
```

See [`docs/integrations/sign-in.md`](../integrations/sign-in.md) for passkeys, Tailscale, and OIDC setup.

### The tabs

- **Chat** — Ask questions, run commands, address agents
- **Board** — Manage work items and run workflows
- **Workflows** — See what's running and drill into details
- **Agents** — Squads: leaders and the agents they hand work to
- **Metrics** — Generation speed, stories in flight, fix rounds
- **Admin** — People, roles, engines, model allowlist

## Running workflows

### From the board

1. Create a card (initiative, epic, story, or subtask)
2. Add a `workflow:<name>` label (e.g., `workflow:story`)
3. Move the card to **Approved**
4. Airlie starts the workflow automatically

At most `runs.max_concurrent` (default 2) board runs go at once. Extra Approved cards wait in order.

### From the CLI

```bash
task run -- --repo /path/to/repo
```

This runs the default `story` workflow. Specify a different workflow:

```bash
task run -- my-workflow --repo /path/to/repo
```

### From the API

```bash
curl -X POST http://127.0.0.1:8090/v1/airlie/runs \
  -H "Content-Type: application/json" \
  -d '{"goal": "Fix the login bug", "repo": "/path/to/repo", "k": 3}'
```

## Configuration

### Main config files

- `airlie.yaml` — Root configuration (committed)
- `airlie.local.yaml` — Your overrides (gitignored, never committed)
- `config/models.yaml` — Model catalog
- `config/roles.yaml` — Role definitions
- `config/workflows/*.yaml` — Workflow definitions (optional)

### Merge order

Configuration merges in this order:

1. `includes` (if present)
2. Root keys in `airlie.yaml`
3. `airlie.local.yaml` overrides
4. Topology profile (if selected)

Paths resolve against the root file's directory.

### Key settings

- `runs.max_concurrent` — Max simultaneous board runs (default 2)
- `chat.max_steps` — Max tool rounds in a chat turn
- `chat.agents` — Roles you can address with `@name`
- `auth.session_days` — How long a sign-in lasts (default 30)

See [`airlie.local.example.yaml`](../../airlie.local.example.yaml) for a complete example.

## Integrations

### VS Code

Use the Chat-Language-Models extension with Airlie's OpenAI-compatible endpoint.

### Cursor

Run `task tunnel` to expose `task serve` to the internet, then use Cursor's chat with the tunnel URL and API key.

### OpenCode, Claude Code, Qwen Code

These terminal agents call the engine directly. See [`docs/integrations/local-agents.md`](../integrations/local-agents.md).

### Job Bus hub

Airlie's `hub/` directory provides a Job Bus API (Vercel). The Mac bridge (`task bridge`) claims work for `task serve`. See [`src/airlie/serve/bridge/README.md`](../../src/airlie/serve/bridge/README.md).

## Troubleshooting

### `task doctor` fails

- **Engine not reachable**: Check `AIRLIE_WORKFLOW_BASE_URL` and that your inference server is running
- **Node version wrong**: The first `node` on your `PATH` must be node 26 (check with `node --version`)
- **Missing dependencies**: Run `task setup` again

### Studio won't start

- Check the log: `~/.local/state/airlie/serve.log`
- Ensure port 8090 is free: `lsof -i :8090`
- Try a different port: `task serve -- --port 8091`

### Workflow fails immediately

- Check the board card's comments for the error
- Look at the run log: `~/.local/state/airlie/runs/<run_id>/`
- Verify the workflow exists: `ls config/workflows/`

### Can't sign in

- Run `task auth:admin` to create a fresh invite link
- Check that you're using the right URL (passkeys are per-origin)
- See [`docs/integrations/sign-in.md`](../integrations/sign-in.md)

## Getting help

- **Read the deep reference**: [`README.dev.md`](../../README.dev.md) (when available)
- **Check agent-facing docs**: [`AGENTS.md`](../../AGENTS.md)
- **Look at existing docs**: [`docs/integrations/`](../integrations/), [`docs/wiki/`](../wiki/)
- **Search the codebase**: The source is well-commented and organized

---

**Note**: These docs are a living document. As Airlie evolves, these pages will be updated to reflect new features and best practices.