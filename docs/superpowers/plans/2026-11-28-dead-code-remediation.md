# Dead-code remediation plan (skylos + reachability pass)

Evidence: `skylos . -a --no-upload` (5.8.0, full repo, 2026-11-28, 4m19s) + a hand-built AST
reachability pass. Every number below was reproduced; every deletion candidate was confirmed
with `git grep -nw` before being listed.

## What the tools can and cannot see

| Capability | skylos 5.8.0 | Notes |
| --- | --- | --- |
| Unused functions/methods/classes/vars (Python) | **yes — strong** | 29 fns + 3 classes + 4 vars in `src/`, all verified real. Catches methods, which the AST pass missed. |
| Unused files (Python) | **no** | `unused_files` returns 1 finding at repo root — a vendored `.ts` example, and **not** `layer_build.py` / `line.py`, which have zero importers. Do not trust this category for Python. |
| Unused exports (TS) | yes | 31, all `web/`+`hub/`; `unused_imports` 1 (`hub/src/createApp.ts:5 bearerToken` — real) |
| Quality / complexity | yes, noisy | 1281 findings; 1090 in `src/` |
| Security flow review | advisory only | 85 `danger`; the 9 "Review SQL" are plain parameterised SQLite reads |
| Secrets | effectively clean | 2 high-entropy, both false positives |
| Dependency vulns | no value | 76 findings (6 CRITICAL) all about **transitive** pins (`certifi`, `filelock`) that `uv.lock` controls |

Two limitations that shape the whole plan:

1. **Scan from the repo root, never a subdirectory.** Scanning `src` alone reports
   `STORY_CARD_CONTRACT` (`story/epic_plan.py:559`) and `TeamRole` (`workflow/retired.py:11`) as
   dead. Both *are* used — from files outside the scan path. Root scope resolves this for free.
2. **Python file-level reachability needs the AST pass.** Keep `dead_scan.py` for orphan modules;
   skylos covers symbol level, the scan covers module level.

## Findings worth acting on

### A. Blocking the gate right now (not dead code, but it is red)

1. `task lint` runs `ruff check .`, which **fails today** on `.tmp_dump419.py:5` (`invalid-syntax:
   Expected ')'`). It is also skylos' only analysis error (1 of 856 sources) and the reason coverage
   reports `INCOMPLETE`. Untracked, mode 600, written 2026-11-28 08:50, and it reads
   `.worktrees/deployment-updates/docs/updates-plan.md` — a path absent from this worktree, so it is
   another session's leftover scratch. Not gitignored (the pending `.gitignore` edit covers
   `.qwen/tmp/**/*`; this sits at the repo root). It is untracked, so CI stays green while a local
   `task lint` is red — which is the confusing part. Deleting it needs its owner's decision, not mine.
2. `docs/integrations/line-tick.plist` is git-tracked and runs `airlie line tick`. **`airlie line`
   is no longer a registered command** (`uv run airlie --help | grep line` → nothing); the plan
   deleted `line_app`. `docs/integrations/story.md:851` still documents installing it, so a fresh
   install would load a launchd agent that fails every 15 minutes forever.
   This machine is clean (`launchctl list | grep airlie` → empty), so it is repo liability only.
   Delete the plist + its `task line:tick:install` + the doc paragraph.

### B. The retirement cluster — ~1.9k LOC, unreachable, actively misleading

2026-11-19-legacy-story-removal retired the hand-written pipeline behind stubs; the cleanup step
never ran. The hazard is not size, it's that these files **document callers that no longer exist**:
`layer_build.py`'s docstring says "the driver's `_build_once` calls them in order" and "the layer
bundle's check nodes (`config/workflows/layer.yaml`) call them one at a time". Verified: `_build_once`
is gone, `config/workflows/` holds only a README, and `node.run` dispatches through `_run_shell`
(`workflow/runner.py:529-531`) — a **shell string**, so a `run:` value can never reach a Python
function. The only surviving `open_layer`/`squash_layer` mentions are fixtures in
`web/src/test-utils/catalog.json`.

| File | LOC | Verdict | Evidence |
| --- | --- | --- | --- |
| `story/layer_build.py` | 385 | **delete** | zero importers in src/tests/scripts; all 13 defs unresolved externally; every skylos "CRITICAL ai_defect" lands here |
| `story/line.py` | 536 | **delete** | zero importers; `Pipelines`, `busy_line` unresolved; calls `factory.make_pipeline` etc. that no longer exist |
| `story/workflows.py` | 529 | **delete** | 529 LOC, but 7 of its defs already unreferenced; its remaining users are `line.py` (dead) and the live board/serve wiring — **check serve/board imports before deleting, this one needs care** |
| `story/retired.py` | 58 | **keep** | deliberate inert stubs; imported by `workflows.py`, `tests/support/story.py` |
| `story/jobs.py` | 156 | **keep, exempt** | see the exemptions table — intentionally reachable from serve routes |

Do `layer_build.py` and `line.py` first; they are independent and each deletes cleanly with its
`retired.py` imports. Treat `workflows.py` as its own change — `board/api.py`, `serve/app.py`,
`serve/dispatcher.py`, `serve/workflows_api.py`, `story/local_board.py` import it.

### C. Isolated orphans (safe, one commit)

skylos-confirmed and `git grep`-verified as dead:

`story/amigos.py:1167 agreement_note` · `story/checkout.py:61 held_label` (raises `RETIRED`) ·
`story/diagnosis.py:689 diagnosis_note`, `:742 diagnosis_for` · `story/epic_plan.py:60 same_plans`,
`:174 StoryPlan.story_named` · `story/fixes.py:162 file_fix` · `story/harvest.py:76 place_tests` ·
`story/initiative.py:531 epics_feedback` · `story/jobs.py:104 make_board` ·
`story/publish.py:512 Publisher.has_open_pr` · `story/rounds.py:102 plan_verdict` ·
`story/satisfied_check.py:102 satisfied_feedback` · `story/workflows.py:511 has_node`, `:515 workflow_for` ·
`teams/worktree.py:162 diff_commits` · `workflow/prompt_files.py:23 rule_ids`, `:56 _feedback` ·
`story/lessons.py:46 LessonsStore` · `story/package_checks.py:419 PackageChecker` ·
`update/store.py:55 UpdateStoreError`

Note the overlap with the markers above: `checkout.py:61 held_label` is marked *and* listed here. The
marker only stops the gate complaining; it is still dead and should go in this commit.
`jobs.py:104 make_board` is listed here precisely because it is **not** marked.

Two need a look before deletion, not blind removal:

- **`LessonsStore` (`story/lessons.py:46`)** — `Lesson` *is* imported by `amigos.py`, `briefs.py`
  and 3 test files, and 5 hub rules render `brief-layers-lessons`. But nothing ever **constructs**
  a `LessonsStore`, so no lesson is ever recorded and that brief section is permanently empty.
  Deleting the store closes a feature that silently never worked; keeping it means re-wiring it.
  **Decide deliberately** — I'd delete and note the lost feature in the commit message.
- **`PackageChecker` (`story/package_checks.py:419`)** — a 644-line file whose checker class is dead
  while its `Survivor`/finding types are still imported. Likely a partial migration; check whether
  the package-check step moved into the workflow engine before deleting.

### D. Exemptions — reachable from outside the repo (this is the part to encode)

skylos cannot see anything that invokes Python by string. These are **live**; mark them so the gate
stays green without `--all-advice` noise.

| Surface | Names | Why it looks dead |
| --- | --- | --- |
| Typer CLI | every `@app.command` / `*_app.command` in `cli.py` | dispatched by command string; Taskfile, CI, launchd, MCP and humans are the callers |
| `launchctl`/launchd | `docs/integrations/*.plist` → `airlie serve`, `airlie bridge` | invoked by launchd, not by any Python import |
| Job Bus hub → Mac bridge | `serve/bridge/*` claimed over HTTPS by the Mac bridge, which runs `task serve` locally | the hub is TS; nothing in Python imports the bridge handlers |
| MCP tools (7) | `answer cancel initiative plan run status story` | `@server.tool(name=...)`, invoked by the agent over MCP |
| Workflow `run:` nodes | shell strings in `config/workflows/*.yaml` (+ `tests/fixtures/workflows/`) | `runner.py:529` `await _run_shell(node.run, ctx)` — reaches CLIs and `scripts/*.py` by shell text |
| `scripts/*.py` | `block_fixture`, `calibrate_diagnosis`, `gate_bench`, `gate_cache`, `gate_decisions`, `gate_media`, `gate_pong`, `record_fixtures` | run by hand, referenced in no Taskfile/CI/doc |
| `scripts/searxng_vm.py` | `ops/searxng/*` | `task searxng:up` |
| `pyproject.toml` entry point | `airlie = "airlie.cli:main"` | the console script *is* the root |

Also exempt as **intentional re-exports / framework surface** (all verified live, all *correctly*
not flagged by skylos thanks to decorators — keep them out of any future rule expansion):
FastAPI routes in `auth/api.py`, `board/api.py`, `chat/api.py`, `notify/api.py`, `models/api.py`,
`serve/app.py`; pydantic `*Spec` classes in `config/schema.py` (used as `Field(default_factory=…)`
inside the same file); `lts/controller/__init__.py` re-exports `AlwaysAdmit`/`NeverAdmit` (built by
`build_controller` on `spec.kind`).

## Suppression syntax (verified — do not guess this again)

Skylos' marker is **`# skylos: ignore[RULE]`, trailing on the reported line — and nothing else works**:

| Placement | Suppresses? |
| --- | --- |
| trailing on the def / assignment line | **yes** |
| on the line *above* the def | no — silently |
| inside the docstring | no — silently |
| bare `# SKY-U001` | no — silently |
| `# skylos-ignore-file unused-function` / `# skylos-ignore-next-line …` | no — invented here; not the syntax |

Every wrong placement fails **silently**, which is what makes this worth writing down: a mistyped
marker reads as an exemption and the finding stays. When a marker pushes a line past 110 chars, pair
it — `# noqa: E501  # skylos: ignore[SKY-U001]`. The pairing is **load-bearing**: `jobs.py:139/143/147`
go 117/112/111 chars and fail `ruff check` without it, and `story/tester_lint.py:251` states that a
`# noqa: E501` must never be wrapped. Do **not** trust `ruff check --select RUF100` in isolation to
call that noqa unused — with only RUF100 selected ruff cannot see that E501 is being suppressed, and
reports a false "unused noqa". 14 `# noqa: E501` already exist in `src/`, so the pairing is house
style; RUF100 is not in the repo's `select` list regardless.

Applied — 7 markers, each keeping an intentionally-kept retired-route stub readable rather than
hiding a defect: `story/jobs.py:37 _saved_initiative`, `:117 describe_board`, `:139 body_one`,
`:143 describe_one`, `:147 restack_one`; `story/checkout.py:61 held_label`; `workflow/retired.py:11
TeamRole`.

`jobs.py:104 make_board` is deliberately **not** marked. `serve/dispatcher.py` exists and takes an
injected `BoardStore`, and nothing constructs a board through `make_board`. The plan that would have
used it (`2026-11-21-board-run-dispatcher.md`) is 36 unchecked / 0 checked, so it never ran and its
`make_board` is a same-named fixture, not a caller. That makes it cluster C, not an exemption.

## Wiring: what to actually run in CI

**`--strict` is what gates.** Measured on this tree: `--gate` exits **0 with 37 findings**; `--strict`
exits 2. `--gate` alone prints findings and green-lights CI. `task lint:dead` therefore uses
`--strict`, with the five `SKY-U` rules as a **CLI flag** — `select` under `[tool.skylos]` in
`skylos.toml` is silently ignored (verified on a toy project).

Scope is a real trade-off, measured against 4 known-dead methods (`workflows.py:264 WorkflowRun.finish`,
`package_checks.py:452 PackageChecker.run`, `amigos.py:409 AmigoSet.build`, `lessons.py:113 LessonsStore.record`):

| scope | dead methods found | false positives |
| --- | --- | --- |
| `.` (what `lint:dead` uses) | **0 of 4** | **0** |
| `src tests scripts hub` | 0 of 4 | 1 (`workflow/retired.py TeamRole`) |
| bare `src` | 4 of 4 | 2 (`STORY_CARD_CONTRACT`, `TeamRole`) |

Project mode walks the TypeScript entry graph, so it drops Python class methods at any scope except
bare `src`; bare `src` in turn reports names used only by files *outside* the scan path. `lint:dead`
scans `.` and accepts those 4 misses so the gate can be trusted green — the bare-`src` pass is what
finds them, and all 4 were verified dead by hand.

Default rule set is unusable as a gate — 1281 `quality` findings in `src/` alone. Top offenders are
cultural, not defects: `SKY-L027` (300, repeated string literals — your hub-text keys always trip
it), `SKY-Q301` (280 cyclomatic), `SKY-Q306` (147 cognitive), `SKY-C304` (75 function length),
`SKY-F102` (53 "mutating route has no auth guard" — the passkey routes are public by design).

Gate on **dead code only**, which is the axis with a verified ~95% true-positive rate:

```
SKY-U001,SKY-U002,SKY-U003,SKY-U004,SKY-U005   # functions, imports, variables, classes, parameters
```

`task lint:dead` was **advisory** when this plan was written — 29 findings on `main`, so it could not join
`task static`. **As of 2026-11-29 it is promoted, half of it:** the branch (`fix/dead-code-remediation`)
measured **0 findings on skylos --strict and 0 on `dead_scan.py`**, so `lint:dead` was split — skylos' symbol
rules moved to `lint:symbols` and joined `task static` (and with it CI stage 1 and the pre-push hook), while
`lint:dead` keeps both scanners and stays manual. dead_scan is deliberately *not* in the push path: it walks
the whole import graph (~45s) for the category skylos cannot cover at all, and a push should not wait on it;
it is what `task lint:dead` is for. Its first command still exits 0 when the `skylos` binary is missing — it
is a `uv tool` install, not a repo dependency, so an absent binary must not fail Stage 1.

`skylos baseline .` is now the wrong move, not a pending one: with 0 findings there is nothing to baseline,
and a baseline file would let the next regression through quietly. It is only worth taking again if the
counters climb and the team would rather ratchet than gate.

`require_complete = false` was measured, not assumed: with it set, the tree's 1 unparseable file
(1 of 856 sources, `.tmp_dump419.py`) still leaves the exit code decided by the findings rather than
by coverage. Coverage there reads `Quality Gate: INCOMPLETE — could not decide (exit 2)`, so do not
rely on a green exit to mean "everything parsed" — check the coverage line.

Path excludes live in `skylos.toml`: `.github/skills` only (a byte-for-byte vendored copy verified by
`task superpowers:verify`; `vendor/` is already one of skylos' 21 default excludes). Do **not** add
`docs` — excluding it measurably changes which symbols the resolver surfaces (`TeamRole` is reported
only when docs is excluded). Config stays out of `pyproject.toml`, whose `[tool.mutmut]` block is
already ~200 lines of policy; `--config-file` points at `skylos.toml` instead.

Do **not** run `skylos setup` — it writes agent hooks, a GitHub PR check, and enables uploads.
Every scan here used `--no-upload`; keep it that way (`skylos cloud` uploads findings, not the repo).
`skylos suppressions` is not a subcommand (it parses as a path); `--list-default-excludes` is a flag
on the scan itself.

Cost: 34 s on `src` (cache does not help: 33.4 s cold vs 33.5 s warm), 4m19s for the full root scan,
~1m30s for `lint:dead`.

## Sequencing

Status as of 2026-11-28: **step 2 is done** (`skylos.toml`, `scripts/dead_scan.py`, `task lint:dead`,
7 markers). Steps 1, 3, 4, 5 are not started — nothing has been deleted yet, and the full AGENTS.md
gate has not been run since these edits.

**Status as of 2026-11-29, on `fix/dead-code-remediation`: steps 1–5 are done and step 6 is closed as
"do not do".** Steps 3 and 5 came out as deletions rather than repairs (Noah's ruling each time: delete
the unreachable machinery, do not mark it exempt), and one ruling this session — the 11 remaining skylos
findings — also swept the 5 modules only their own tests imported. The counters: skylos --strict 29 on
`main` → **0**; `dead_scan.py` 4 defs + 5 test-only modules + an orphan pass that could not run behind a
dirty skylos → **all three lists empty, exit 0**. `src/airlie` is 264 files, from 270 at the start of the
last batch. Step 4's "then `lint:dead` can be promoted" landed as the split described above: skylos'
symbol rules in `task static`, dead_scan left manual. The measured counters and the cascade rule
(every deletion batch needs a re-measure, because deleting a caller is what makes a callee reportable)
are in the SDD ledger at `.superpowers/sdd/2026-11-28-dead-code-remediation/progress.md`, which is
gitignored and is the detailed history; this plan is the design.

1. **Unblock the gate** — remove `.tmp_dump419.py` (untracked scratch, currently breaks
   `ruff check .`); delete `line-tick.plist` + its `task line:tick:install` + the doc paragraph.
2. ~~Encode exemptions~~ **done** — `skylos.toml` excludes + external-surface table, `task lint:dead`
   (dead-code rules, `.` scope, `--strict`, `--no-upload`), `scripts/dead_scan.py` for orphan modules,
   and the 7 markers. Advisory until step 4 lands.
3. **Delete B** — `layer_build.py`, then `line.py`. Each its own commit; run the full AGENTS.md gate.
4. **Delete C** — the isolated orphans, one commit, plus `web/`'s `ALL_KINDS` and `hub`'s
   `bearerToken` import. Then drop the `checkout.py:61` marker with its function, and `lint:dead` can
   be promoted into `task static`.
5. **Then** decide `LessonsStore` / `PackageChecker` on their own merits.
6. Only after 3–5 is the tree near-zero: `skylos baseline .` and gate on
   `--baseline --strict` (`--gate` adds nothing — it exits 0 with findings). A baseline committed
   today would enshrine the retirement cluster.

## What this pass changed in the tree

| Path | Change |
| --- | --- |
| `skylos.toml` | new — dead-code rule policy, `.github/skills` exclude, `require_complete = false`, and the measured scope matrix |
| `scripts/dead_scan.py` | new — AST orphan-module + top-level-def scan (322 LOC); skylos cannot do this for Python |
| `Taskfile.yml` | new `lint:dead` (advisory), before `static` |
| `story/jobs.py`, `story/checkout.py`, `workflow/retired.py` | 7 suppression markers (5 + 1 + 1) |

`dead_scan.py` alone reports 23 unreferenced top-level defs across 16 files; skylos adds the class
methods and imports it can't see. Both are advisory and both will be wrong in ways listed above —
neither is a substitute for the `git grep -nw` check before each deletion.

## Deferred, found on the way (separate from dead code)

- `cli.py:1833` `AutoTokenizer.from_pretrained` (+ 2 `AutoModelForCausalLM`) with no pinned
  `revision` — supply-chain risk on a host that runs these locally. Pin to a commit SHA.
- `pyproject.toml:36-37` `opencv-python>=4.10` / `opencv-python-headless>=4.10` — skylos flags these
  as non-existent versions. Harmless (pip/uv resolve `>=`), but the floors should name real releases.
- `web/src/router.ts ↔ web/src/stores/session.ts` is a real import cycle; the other 3 cycles are
  shadcn barrel self-imports and are noise.
