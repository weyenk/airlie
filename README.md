<p align="center">
  <img src="docs/readme/wordart.png" alt="airlie" width="420" />
</p>

# airlie

airlie is an agentic workflow platform: a board, chat, roles and a job bus wrapped around the work you want
done. Today it runs development workflows end to end — from a card through planning, build and review to a
pull request. Dynamic workflows are next: the same line, for work that isn't only software.

airlie does not host models. You point it at any OpenAI- or Anthropic-compatible HTTP endpoint — omlx,
llama.cpp, a cloud API — and airlie is the agent and workflow layer on top. Inference is yours.

| Airlie provides | You bring |
| --- | --- |
| Studio (`task serve`): chat, board, workflows, metrics, admin | An inference endpoint (`AIRLIE_WORKFLOW_BASE_URL`) |
| Roles, prompts, tools, workflow engine, test gate | Optional SearXNG for `web_search` (`task searxng:up`) |
| Job Bus `hub/` + bridge, so other products can enqueue work | Secrets and real endpoints in env / `airlie.local.yaml` (never committed) |

## What you get

- **Chat** — ask what's running or type `/` for commands such as `/story` and `/studio-mode`. Address a role with `@name` and
  the model routes the question to it. Plain chats are read-only; repository chats work on a checkout inside
  their own VM — never on your host. Studio Stack is the opt-in engineering skill pack behind `/studio-mode`.
- **Board** — an initiative → epic → story → subtask Kanban. Approve a card with a `workflow:<name>` label
  and airlie runs that workflow: Doing while in flight, Review on success, Blocked with the reason on failure.
- **Workflows** — what the line is building right now, every story's stage, and for one story the whole
  pipeline: what each role was given and what it produced.
- **Agents (squads)** — a leader and the agents it hands work to. **Run** works a squad for one turn: each
  member takes the next unowned, unblocked task, leaves its report in the others' queues, and returns. No
  resident daemons.
- **Metrics** — generation and prefill speed, stories in flight, fix rounds per layer.
- **Admin** — who can sign in, their role, passkeys and invites, and an Engines table.
- **Updates** — the running version, a newer release on your channel, and an admin-only digest pin.

## Install

Three tools, then everything else is a task:

```bash
brew install go-task uv node@26
task setup
```

`task setup` installs the pinned Python and every dependency into a project-local uv environment and builds
the web app. You never run pip or activate a venv. Then point airlie at your inference endpoint and let
`task doctor` check it:

```bash
export AIRLIE_WORKFLOW_BASE_URL=https://inference.example.com/v1
export AIRLIE_WORKFLOW_API_KEY=...   # optional: unset means none
task doctor
task serve                            # the Studio, on http://127.0.0.1:8090
```

`task serve` also speaks the OpenAI wire format: point Claude Code, Qwen Code, Cursor or `curl` at
`http://127.0.0.1:8090/v1` and pick a role as the model name. **Run it with `--api-key`** — without one,
any program on the machine can reach every route, including the ones that push branches and open PRs.

## Where to dig deeper

| Want | Read |
| --- | --- |
| Everything: full tab guide, task table, topologies, configuration, prompts, VM-backed repository chats | [`README.agents.md`](README.agents.md) |
| The story pipeline, initiatives, epics, publishing as a bot | [`docs/integrations/story.md`](docs/integrations/story.md) |
| Sign-in (passkeys, invites, OIDC) | [`docs/integrations/sign-in.md`](docs/integrations/sign-in.md), [`docs/integrations/oidc-sign-in.md`](docs/integrations/oidc-sign-in.md) |
| Other clients (VS Code, Cursor, OpenCode, Claude Code, Qwen Code) | [`docs/integrations/local-agents.md`](docs/integrations/local-agents.md) |
| Self-update, deploying | [`docs/wiki/ops/update.md`](docs/wiki/ops/update.md), [`docs/wiki/ops/deploying.md`](docs/wiki/ops/deploying.md) |
| The Job Bus (hub API + bridge) | [`src/airlie/serve/bridge/README.md`](src/airlie/serve/bridge/README.md) |
| Change the code yourself | [`AGENTS.md`](AGENTS.md) — the agent map: layout, rules, test gate |

## License

airlie is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE): free for personal
projects, hobby work, research, education, and charity or public bodies. Using it in or for a company needs
a separate commercial license — ask via [github.com/weyenk](https://github.com/weyenk).
