---

<p align="center">
  <img src="docs/readme/wordart.png" alt="airlie" width="420" />
</p>

**Airlie is an agentic workflow platform for getting development work done.** It combines chat, a board, roles, workflows, and agent coordination in one Studio. Today it runs development workflows end to end—from a card through planning, build, review, and PR.

Airlie does not host models. You point it at an OpenAI- or Anthropic-compatible HTTP endpoint (omlx, llama.cpp, or a cloud API). Airlie provides the agent and workflow layer; inference is yours.

## What you can do

- **Chat** with the Studio, type `/` for commands, or address a role with `@name`.
- **Plan work on the board** as initiatives, epics, stories, and subtasks.
- **Run a configured workflow** by approving a card with a `workflow:<name>` label. Production ships no workflow YAML files; add your own under `config/workflows/`.
- **Coordinate agents** in squads and follow progress in Workflows and Metrics.
- **Manage people, models, and engines** in Admin.

## Quick start

Prerequisites: macOS or Linux, plus `go-task`, `uv`, and `node@26`. Node 26 must be the first `node` on your `PATH`.

```bash
brew install go-task uv node@26
task setup
```

Point Airlie at your inference engine:

```bash
export AIRLIE_WORKFLOW_BASE_URL=https://inference.example.com/v1
export AIRLIE_WORKFLOW_API_KEY=...   # optional
```

Verify and start:

```bash
task doctor
task serve
```

Open `http://127.0.0.1:8090`. For the first account, run `task auth:admin` to create an invite link. Secrets and local endpoint overrides belong in `airlie.local.yaml`, never in git.

## Where to go next

| I want to... | Read |
| --- | --- |
| Get started step by step | [docs/user/getting-started.md](docs/user/getting-started.md) |
| Understand roles, workflows, topologies, and chat | [docs/user/concepts.md](docs/user/concepts.md) |
| Use the Studio tabs | [docs/user/studio.md](docs/user/studio.md) |
| Browse the full user documentation | [docs/user/README.md](docs/user/README.md) |
| Work on the codebase as an agent | [AGENTS.md](AGENTS.md) |
| See API routes, topology internals, and the full task reference | [README.agents.md](README.agents.md) |

## License

airlie is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE). Noncommercial use is allowed; commercial use needs a separate license. See [LICENSE](LICENSE) for details.
