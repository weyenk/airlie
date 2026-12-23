# Core Concepts

This page explains the key ideas behind Airlie: roles, workflows, topologies, the board, and chat.

## Roles

A **role** is a named prompt that defines what an agent does. Each role has:

- A **prompt** (its instructions)
- A **model** (which catalog model to use)
- **Sampling settings** (temperature, max tokens, etc.)
- **Tools** it can access (file reads, shell commands, web search, etc.)

### Example roles

- **`chief`** — A generalist that scopes requests into plans and routes work to specialists
- **`coder`** — Writes code, runs tests, fixes bugs
- **`reviewer`** — Reviews code and returns verdicts
- **`ux`** — Designs user interfaces
- **`research`** — Investigates APIs and feasibility

### Where roles are defined

Roles live in [`config/roles.yaml`](../../config/roles.yaml). Each role specifies:

```yaml
coder:
  model: qwen3-32b
  prompt: src/airlie/prompts/coder.md
  tools: [file_read, file_write, shell, test_run]
  sampling:
    temperature: 0.2
    max_tokens: 4096
```

### Addressing a role in chat

Type `@role-name` in a chat message to ask that role a question. The role is added to the prompt as a roster, and the `task` tool becomes reachable, so the model routes the question to that agent.

Example:

```
@coder Can you refactor the login function to use async/await?
```

The chief model will see the `@coder` mention, put the coder role in its prompt, and delegate the question.

## Workflows

A **workflow** is a directed graph of steps. Each step is a node (WORK, ROUND_ROBIN, SUPERVISOR_WORKERS, K_INDEPENDENT_TEAMS) connected by edges.

### The built-in `story` workflow

The `story` workflow is for development work. It moves a story through:

1. **Planning** — Scope the work, break it into subtasks
2. **Build** — Write code, run tests
3. **Review** — Check for issues, fix rounds
4. **Done** — Merge, publish

### Defining your own workflow

Workflows live under [`config/workflows/`](../../config/workflows/). Each workflow is a YAML file:

```yaml
name: my-workflow
description: What this workflow does
nodes:
  - id: plan
    kind: WORK
    prompt: Plan the work
  - id: build
    kind: WORK
    prompt: Build it
edges:
  - from: plan
    to: build
```

### Running a workflow

From the CLI:

```bash
task run -- my-workflow --repo /path/to/repo
```

From the board: add a `workflow:my-workflow` label to a card and move it to Approved.

From the API:

```bash
curl -X POST http://127.0.0.1:8090/v1/airlie/runs \
  -d '{"goal": "Fix bug", "repo": "/path", "workflow": "my-workflow"}'
```

## Topologies

A **topology** controls how agents are orchestrated. Think of it as the "shape" of the work.

### `studio` (default)

The studio topology is what the line and the web app run:

1. **Chief** scopes the request into a JSON plan of subtasks
2. **Router** assigns each subtask a specialist role
3. **Specialists** run as single agents on one worktree (writers one at a time, readers in parallel)
4. **Reviewer** checks code and returns a verdict
5. **Chief** synthesises the final answer

This is the most robust topology for real work.

### `single`

One agent, no shared memory. Won the 2026-10-13 topology bench on wall-clock (matched K=3 on pass rate at 45% of the time).

Use this for simple tasks or when you want the fastest possible run.

### `teams`

K independent teams from the start, sharing through the LTS memory bank. One winner picked by the aggregator.

Use this for research or when you want diverse approaches.

### `fork`

One trunk runs until it's stuck, then forks into children with different hypotheses. The first child whose tests pass continues.

Use this for hard debugging problems.

### Selecting a topology

From the CLI:

```bash
task eval -- lang_detect --topology studio
```

From the API:

```bash
curl -X POST http://127.0.0.1:8090/v1/airlie/runs \
  -d '{"goal": "Fix bug", "repo": "/path", "topology": "studio"}'
```

Profiles live in `airlie.yaml` under `topology.profiles.<kind>`. Each profile is a partial config deep-merged over the base.

## The Board

The **board** is a Kanban-style task tracker:

- **Initiative** — A big goal or project
- **Epic** — A chunk of work within an initiative
- **Story** — A user-facing feature or fix
- **Subtask** — A piece of a story

### Columns

Cards move through:

- **To do** — Not started
- **Approved** — Ready to run, waiting for a slot
- **Doing** — In flight
- **Review** — Success, waiting for human review
- **Blocked** — Failed or missing a workflow label
- **Done** — Complete

### Running work from the board

1. Create a card (initiative, epic, story, or subtask)
2. Add a `workflow:<name>` label (e.g., `workflow:story`)
3. Move the card to **Approved**
4. Airlie starts the workflow automatically

At most `runs.max_concurrent` (default 2) board runs go at once. Extra Approved cards wait in order.

### Board runs vs chat turns

Chat turns can take a run slot ahead of queued board work. This means if you're in a chat and ask for something, it might jump the queue.

## Chat

**Chat** is a conversational interface where you can:

- Ask questions
- Type `/` for commands (e.g., `/story`)
- Address agents by typing `@name`
- Upload files and ask about them

### Plain chat vs repository chat

- **Plain chat** — No repository. Readonly tools: `web_search`, `web_fetch`, `skill`, `todo`, `offer_repository`, `review`
- **Repository chat** — Full write access: file reads, file writes, shell, test runs

To review local changes or a file, you need a repository chat. A GitHub pull-request URL may be reviewed from a plain chat when GitHub is reachable.

### The session prompt

The chat prompt carries the [superpowers](https://github.com/obra/superpowers) bootstrap. Type `skill` to load any of its skills on demand (e.g., `brainstorming`, `writing-plans`).

Superpowers are vendored at 7.0.0 in `vendor/superpowers/`. They're copied byte-for-byte and never edited.

### Model and agents

The composer has:

- A **model dropdown** (saved on the thread)
- An **@ agent menu** (from `chat.agents`)

A message that names nobody is unchanged. The tools always come from the chat kind.

Prompt order is: platform, kind, the chat role, the addressed agents, then the loaded skill. This keeps the platform and kind prefix cache warm for ordinary turns.

## Engines

Airlie runs no model. Every catalog model is served by a remote HTTP endpoint.

### The `workflow` engine

The committed `workflow` engine takes:

```yaml
engines:
  workflow:
    kind: http
    base_url: https://inference.example.com/v1
    api_key: optional-key
```

Or set in the environment:

```bash
export AIRLIE_WORKFLOW_BASE_URL=https://inference.example.com/v1
export AIRLIE_WORKFLOW_API_KEY=optional-key
```

### Model catalog

Catalog models are names/labels in [`config/models.yaml`](../../config/models.yaml). The models airlie can use are the live upstream `GET /v1/models` list intersected with the allowlist.

In Admin, the Models table has an **Allowed in airlie** toggle per upstream id (sqlite, on by default; admins only).

A model that is allowed shows up in Chat, in the workflow model pickers, and in the `task serve` model catalog. One that is not is hidden from all three and refused with a 400 even if the upstream still serves it.

## Configuration

### Main files

- `airlie.yaml` — Root configuration (committed)
- `airlie.local.yaml` — Your overrides (gitignored)
- `config/models.yaml` — Model catalog
- `config/roles.yaml` — Role definitions
- `config/workflows/*.yaml` — Workflow definitions

### Merge order

1. `includes` (if present)
2. Root keys in `airlie.yaml`
3. `airlie.local.yaml` overrides
4. Topology profile (if selected)

Paths resolve against the root file's directory.

### Key settings

```yaml
runs:
  max_concurrent: 2  # Max simultaneous board runs

chat:
  max_steps: 10  # Max tool rounds in a chat turn
  agents: [chief, coder, reviewer]  # Roles you can address

auth:
  session_days: 30  # How long a sign-in lasts

memory:
  wired_limit_mb: 4096  # For wired memory limit check
```

See [`airlie.local.example.yaml`](../../airlie.local.example.yaml) for a complete example.

---

**Next**: Learn how to [use the Studio](README.md#using-the-studio) or explore [integrations](README.md#integrations).