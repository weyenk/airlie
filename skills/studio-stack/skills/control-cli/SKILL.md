---
name: control-cli
description: "Drive interactive CLIs and TUIs like a user with ConductorOne agent-tui. Use for prompt flows, keyboard UX, REPL/TUI verification, transcripts, and live proof on terminal surfaces. Web uses browse-web; simulators/native apps use control-device."
---

# Control CLI / TUI

Drive a terminal program the way a user would: spawn it on a PTY, read the rendered screen, send keys, wait for observable state, capture evidence. Read project-local verification instructions for launch, fixtures, and acceptance scenarios when they exist. Explicit user tool choices and host requirements take precedence.

Prefer a repo-native harness (package scripts, expect/PTY tests, demo recorders) when one already knows the app. Otherwise use **agent-tui** below. For ordinary websites use **browse-web**; for iOS/Android/simulators use **control-device**.

## Prerequisites

Use the **ConductorOne** `agent-tui` binary (Apache-2.0), not the unrelated npm package of the same name.

```bash
command -v agent-tui
agent-tui --version          # e.g. agent-tui 0.2.0
agent-tui skills list        # must list core, addressing, vim, …
```

If `skills list` fails or the binary lacks `spawn` / `snapshot` / `die`, you have the wrong package. Install:

```bash
curl --proto '=https' --tlsv1.2 -LsSf \
  https://github.com/ConductorOne/agent-tui/releases/latest/download/agent-tui-installer.sh | sh
# ensure ~/.cargo/bin is first on PATH (source ~/.cargo/env)
```

Read `agent-tui skills get core --full` for the canonical loop and timeouts. The CLI is an external prerequisite, not bundled with studio-stack. If unavailable, report the concrete blocker; do not claim verification passed.

## Pick a verb

| Goal | Verb |
|---|---|
| Headless CLI → stdout + exit code | `agent-tui run --stdin '…' -- <cmd>` |
| Interactive TUI / REPL | `spawn` → `wait` → `snapshot` → `press` / `type` → `die` |
| One-shot file edit | `agent-tui edit <path>` (when appropriate) |
| AI CLI question | `agent-tui ask <provider> "…"` |

Rule: **stdout-shaped work → `run`; live screen → spawn loop.**

## Start an interactive session

Use a named `--session` from the first command so parallel workers do not collide. Pass the same `--session` on every call, including teardown.

```bash
agent-tui --session studio-stack-cli-example spawn -- python3 -q
agent-tui --session studio-stack-cli-example wait --text '>>>'
agent-tui --session studio-stack-cli-example snapshot --mode text
```

For local apps, start from an isolated cwd/data dir when the claim depends on clean state. Set `--cwd` on spawn when needed.

## Drive and observe

Wait for concrete screen state — refs, text, idle, or exit — not arbitrary sleeps. Prefer durable adapter refs (`@vim.mode`, `@shell.prompt`) when present; generic `@eN` refs are frame-local (re-snapshot before reuse). Raise `--max <ms>` on `wait` / `run` / `ask` when the work legitimately needs longer than the default.

```bash
agent-tui --session studio-stack-cli-example type 'sum(range(101))'
agent-tui --session studio-stack-cli-example press '<cr>'
agent-tui --session studio-stack-cli-example wait --text '5050'
agent-tui --session studio-stack-cli-example snapshot --mode text
```

Send one meaningful action at a time for contested flows. Use real keystrokes (`press`, `type`). Do not bypass the behavior under test with internal state setters. For app-specific patterns, load the matching built-in skill (`agent-tui skills get vim`, `shell`, `tui-apps`, …).

Headless one-shot:

```bash
agent-tui --session studio-stack-cli-example run --stdin '{"a":[1,2,3]}' -- jq -r '.a | length'
```

## Evidence and cleanup

Create an artifact directory outside disposable app data. Record the command, session, actions, expected result, and observed result. Save text snapshots (and PNG via `snapshot --png` when useful). Inspect captured screens before claiming appearance or layout is correct.

```bash
mkdir -p artifacts/cli-check
agent-tui --session studio-stack-cli-example snapshot --mode text > artifacts/cli-check/screen.txt
```

Tear down panes this run started, including after failure:

```bash
agent-tui --session studio-stack-cli-example die --grace
```

Keep evidence. Report unverified paths and blockers alongside results.

Docs: `agent-tui skills get core --full`, [ConductorOne/agent-tui](https://github.com/ConductorOne/agent-tui).
