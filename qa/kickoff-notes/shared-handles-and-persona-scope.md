# QA kickoff notes — shared-handles-and-persona-scope

_Date: 2027-01-01 · Base: `main` @ `4e3e95a1` · Branch: `qa/shared-handles-kickoff-notes` · Story source: `docs/shared-handles-and-persona-scope.md` on `main` (merged via PR #384), "Acceptance criteria" sections of Features A, B and C — quoted verbatim below._

**No implementation branch exists yet** — the initiative is docs-only so far. These notes are planned from
the story and the repo alone, per the skill's rule; they are refined as each feature's code lands. The
story's own rollout order is **B1 → C → A → B2**, so the `create-*-tests` runs will work a PR subset of
this plan at a time.

## Linked materials

- **Project context**: `docs/shared-handles-and-persona-scope.md` (the story: three features, verified
  current-state claims read from the tree on 2027-01-01, decisions-from-review index). Standards are the
  `docs/wiki/qa/` guidelines cited in the table below, not fetched from anywhere else.
- **Acceptance criteria** (verbatim, from the story's three *Acceptance criteria* sections):

  **Feature A — shared-handle adapter: one container, N handles**

  - **A-1**: "Given two handles configured, When either handle receives a message, Then the update
    dispatches as the provisioned person and the other handle's poll task is unaffected."
  - **A-2**: "Given handle A's token revoked or its network failing, Then handle A's poll backs off and
    retries while handle B keeps polling and dispatching."
  - **A-3**: "Given two handles provisioned for the same Telegram account, Then each handle answers as the
    same airlie person with its own credential and chat map: state, provisioning and identity are keyed
    `(handle, telegram_user_id)` everywhere — including the companion binding's handle-qualified Telegram
    external id — so no cross-handle state leaks."
  - **A-4**: "Given a config with the legacy single-token `telegram:` block, Then it loads as a one-handle
    list with no behaviour change."
  - **A-5**: "Given the Ashley migration, Then no linked user needs to re-link, and
    `airlie-telegram-ashley`'s container and stack service are gone (its state file's rows moved under the
    shared adapter's handle key; the shared volume stays)."
  - **A-6**: "The stack defines one telegram service for all handles; a redeploy restarts each handle's poll
    tasks together, and updates whose offset never advanced are redelivered on restart — updates already
    acknowledged are not (the offset-advance rule above)."

  **Feature B — the three kinds as first-class: global agent, local agent, companion persona**

  - **B-1**: "Given Ashley creates a local agent or a companion named `payroll`, When Noah lists,
    `@`-completes or requests it, Then it is absent / 404, never visible or runnable."
  - **B-2**: "Given the operator creates a global agent `shipping` through the admin surface, When any
    person's composer opens, Then it is offered without a restart. Shipped config personas stay listed
    read-only only **until C's migration runs** — a transitional state with a defined end: after it, the
    migrated global agents are listed and editable."
  - **B-3**: "Given Ashley grants `payroll` to the accounting group, When an accounting member lists
    agents, Then it is present; When a non-member lists, Then it is 404; When the grant is revoked, Then it
    disappears immediately."
  - **B-4**: "Given Ashley already has a companion, When she creates a second, Then it is refused (409)
    with a pointer to edit the existing one."
  - **B-5**: "Given a companion with a bound Telegram handle, When a message arrives on that handle, Then
    the companion answers — without an `@` — with its voice and its owner's memory; When the same person
    chats on the web, Then the same companion answers with the same memory."
  - **B-6**: "Given a creator skill, When its creator runs a chat, Then the `skill` tool can load it; When
    another person runs a chat, Then it is not listed and cannot be loaded by name."
  - **B-7**: "The Agents screen labels every row with its kind (global / local / companion), and a creator
    entity is unreachable for other owners by name — the API's only address (`/v1/agents/{name}`);
    id-addressed detail is out of scope, so none is designed."

  **Feature C — the roles config retires: names are wiring, bindings are install data**

  - **C-1**: "Given a shipped install with an empty store, Then every binding resolves from its config
    default and nothing behaves differently from today."
  - **C-2**: "Given the operator changes `aggregator`'s model in the admin settings, When the next turn
    runs, Then it uses the new model with no restart."
  - **C-3**: "Given the CLI or a bench path with no owner context, When it resolves a machinery binding,
    Then it reads the install-scoped store (seeded defaults) and works."
  - **C-4**: "Given a missing binding name, Then the failure names the missing binding instead of raising
    KeyError (`cli.py`'s hardcoded `coder` is today's example of the silent class)."
  - **C-5**: "Given judge's binding after migration, Then judge runs at temperature 0.0 as today —
    per-role sampling defaults seeded, no behaviour change."
  - **C-6**: "Given the config block after migration, Then no persona entry remains, no sampling field is
    load-bearing, and `RoleSpec`'s non-sampling fields still validate."

- **Designs**: the story is the design. UI surfaces to cover in automation: the Agents screen (kind labels,
  global-agent admin section), the admin settings section (role bindings + dotted-key pins), the composer
  `@` menu. The story's kind table (global / local / companion) is the reference; the *Decisions from
  review* index is the settled-decisions list — plan against it, not against open questions.
- **Repo / existing tests** (no code delta — this is the pre-implementation baseline; every claim re-read
  from the tree on 2027-01-01):
  - Telegram adapter: `tests/functional/test_telegram_adapter.py` — pairing routes, resolver, adapter
    store, secrets, webhook app, clients, polling, per-kind dispatch, forum topics, model command, bot2bot
    (all single-handle today); `tests/unit/test_telegram_foundation.py` — update parsing, `get_updates`
    kinds, and the token-bearing logger pin (`test_the_polling_logging_pins_the_token_bearing_loggers`);
    plus `test_telegram_companion.py`, `test_telegram_bot2bot_managed.py`,
    `test_telegram_business_miniapp.py`, `test_telegram_topics_rich.py`, `test_telegram_audio.py`,
    `test_telegram_summon.py`.
  - Agents: `tests/unit/test_agents_store.py` — owner scoping, `unique (owner, name)`, CRUD, case rules;
    `tests/functional/test_agents_api.py` — CRUD through `/v1/agents`, 404/409/422, sign-in required;
    `tests/e2e/test_agents.py` — Agents screen lists configured roles read-only vs stored agents
    editable, composer `@` menu offers both; `web/src/screens/AgentsScreen.test.ts` exists.
  - Companion: `tests/unit/test_companion_store.py` (owner-keyed memory/knowledge/identities),
    `tests/integration/test_companion_store.py` (real Postgres collaborator),
    `tests/functional/test_companion_api.py`, `tests/unit/test_telegram_companion.py`.
  - Config / roles: `tests/unit/test_config.py`, `tests/unit/test_config_load.py` (config loading);
    `tests/contract/test_http_engine.py` + `test_http_engine_wire.py` pin the `RoleSpec` wire shape
    including sampling fields. No test asserts the shipped `roles.yaml` persona inventory.
  - Enumeration: `tests/unit/test_chat_mentions.py` — "the offered agents are the configured ones";
    no direct test of `chat_options` / `stored_names` merge.
  - Verified spot-checks of the story's load-bearing claims: eleven `CREATE TABLE` statements in
    `src/airlie/serve/telegram/store.py` (matches the story's eleven-table inventory); `cfg.roles["coder"]`
    hardcoded at `src/airlie/cli.py:1099` with `coder` absent from `config/roles.yaml` (the KeyError
    counter-example is real); `config/roles.yaml` carries per-role `sampling:` temperatures incl. 0.0 /
    0.7 / 1.0.

## Testing context

- **Done criteria**: the AGENTS.md gate, in order from the repo root — `uv sync --frozen` ·
  `uv run ruff check .` · `uv run ruff format --check .` · `uv run mypy` ·
  `AIRLIE_TEST_BUDGET_MS=1000 uv run pytest -q -n auto --maxprocesses 8` · `task web:gate`;
  plus `task test:quarantine` if any test is quarantined. Layer stages this story needs per feature PR:
  `task test:unit`, `task test:functional`, `task test:contract`, `task test:integration` (the one
  companion-Postgres extension only), `task test:e2e` (the one global-agent journey), `task web:gate`
  (kind labels + admin surfaces). The default pytest run excludes `live`/`e2e`.
- **Layers**: unit (`tests/unit/`), functional (`tests/functional/` — the primary layer), contract
  (`tests/contract/`, narrow: the adapter↔serve-API boundary), integration (`tests/integration/`, one
  extension only), e2e (`tests/e2e/`, one journey), component (`web/src/**/*.test.ts`), mutation (process,
  `task mutate:changed`), accessibility (inside component/e2e), security (placed per `security-09`).
  Tier philosophy for this repo (operator-confirmed 2027-01-01): favour mocked dependencies at
  functional; cross boundaries via contract; integration only for a real collaborator — SQLite files are a
  module's own data layer and never justify integration.
- **Mocking**: functional — everything inside the module boundary real, Telegram Bot API and serve API as
  controlled doubles (`functional-01`, `functional-02`, `functional-03`); unit — fakes at architectural
  seams, real SQLite in `tmp_path` where the store is the unit under test (`unit-06`); contract — the
  repo's hand-built `httpx.MockTransport` pins (no Pact toolchain in the tree today); component — msw at
  the network boundary (`component-04`); e2e — no in-stack mocking (`e2e-02`), which is exactly why the
  Telegram journeys stay at functional: there is no Telegram sandbox to point at.

## Guidelines & skills (by test type)

| Test type | airlie guideline | Skill (this repo) |
|-----------|------------------|-------------------|
| Unit | `docs/wiki/qa/unit.md` | **create-unit-tests** |
| Functional | `docs/wiki/qa/functional.md` | **create-functional-tests** |
| Contract | `docs/wiki/qa/contract.md` | **create-contract-tests** |
| Integration | `docs/wiki/qa/integration.md` | **create-integration-tests** |
| E2E | `docs/wiki/qa/e2e.md` | **create-e2e-tests** |
| Component | `docs/wiki/qa/component.md` | **create-component-tests** |
| Mutation | `docs/wiki/qa/mutation.md` | **create-mutation-tests** |
| Accessibility | `docs/wiki/qa/accessibility.md` | **create-accessibility-tests** |
| Security | `docs/wiki/qa/security.md` | **create-security-tests** |
| Pre-push alignment | `docs/wiki/qa/basic-kickoff-check.md` | **basic-kickoff-check** |

Not recommended for this story (rows removed, with the reason in *Out of scope*): visual-regression (no
dedicated runner — e2e evidence only), ai-skill (no prompt/skill text changes), performance (no latency
budget in any AC).

Cite a keyed rule (e.g. `functional-04`, `security-02`) wherever a specific rule drives a recommendation —
done below.

## Test cases (Gherkin)

    Feature: Shared-handle adapter (Feature A)
      @A-1
      Scenario: Two handles, one process
        Given two handles configured in one adapter
        When a message arrives on either handle
        Then it dispatches as the provisioned person for that handle, and the other handle's poll task keeps running

      @A-2
      Scenario: One handle fails, the other lives
        Given handle A's token is revoked or its network fails
        When handle A's poll backs off and retries
        Then handle B keeps polling and dispatching unaffected

      @A-3
      Scenario: Same account on two handles
        Given one Telegram account provisioned on both handles
        When it messages each handle
        Then each handle answers as the same airlie person with its own credential and chat map, keyed (handle, telegram_user_id) everywhere, and no state crosses handles

      @A-4
      Scenario: Legacy single-token config
        Given a config with the legacy single-token telegram: block
        When the config loads
        Then it becomes a one-handle list and behaviour is unchanged

      @A-6
      Scenario: Acknowledged updates are not replayed
        Given updates whose offsets advanced before dispatch and updates abandoned mid-poll at stop
        When the process restarts
        Then only the never-advanced updates are redelivered

    Feature: The three kinds (Feature B)
      @B-1
      Scenario: A creator entity is invisible to strangers
        Given Ashley creates a local agent or companion named payroll
        When Noah lists, @-completes or requests it
        Then it is absent / 404, never visible or runnable

      @B-2
      Scenario: A global agent appears without a restart
        Given the operator creates a global agent shipping through the admin surface
        When any person's composer opens
        Then shipping is offered, and (during the transition) shipped config personas stay read-only until C's migration

      @B-3
      Scenario: Group grants appear, revoke immediately
        Given Ashley grants payroll to the accounting group
        When a member lists agents / a non-member lists / the grant is revoked
        Then it is present / 404 / gone immediately

      @B-4
      Scenario: One companion per person
        Given Ashley already has a companion
        When she creates a second
        Then it is refused 409 with a pointer to edit the existing one

      @B-5
      Scenario: A bound companion answers everywhere
        Given a companion with a bound Telegram handle
        When a message arrives on that handle / the owner chats on the web
        Then the companion answers without @ with its voice and owner's memory, on both interfaces

      @B-6
      Scenario: Creator skills are creator-only
        Given a creator skill
        When its creator runs a chat / another person runs a chat
        Then the skill tool can load it for the creator / it is not listed and cannot be loaded by name

      @B-7
      Scenario: Kinds are labelled and scoped
        Given agents of all three kinds exist
        When the Agents screen renders / another owner requests the entity by name
        Then every row carries its kind label / the creator entity is 404

    Feature: Roles config retires (Feature C)
      @C-1
      Scenario: Empty store behaves as today
        Given a shipped install with an empty settings store
        When any binding resolves
        Then it resolves from its config default with no behaviour change

      @C-2
      Scenario: A binding edit lands next turn
        Given the operator changes aggregator's model in the admin settings
        When the next turn runs
        Then it uses the new model with no restart

      @C-3
      Scenario: CLI resolves with no owner
        Given the CLI or a bench path with no owner context
        When it resolves a machinery binding
        Then it reads the install-scoped seeded store and works

      @C-4
      Scenario: A missing binding is named
        Given a missing binding name (today's example: cli.py's hardcoded coder)
        When resolution fails
        Then the failure names the missing binding instead of raising KeyError

      @C-5
      Scenario: judge keeps temperature 0.0
        Given judge's binding after migration
        When judge runs
        Then it runs at temperature 0.0 from the seeded per-role default

      @C-6
      Scenario: The config block after migration
        Given the config block post-migration
        When it loads
        Then no persona entry remains, no sampling field is load-bearing, and RoleSpec's non-sampling fields still validate

- **Maps to test layers**: A-1/A-2/A-6 → functional (`tests/functional/test_telegram_shared_handles.py`,
  new, matching `test_telegram_adapter.py` naming) + unit (store keying,
  `tests/unit/test_telegram_handle_store.py`); A-3 → unit + functional + security + the one integration
  extension; A-4 → unit (`tests/unit/test_config.py` extension) with the existing suite as the regression;
  A-5 → manual (below) + unit for the row-copy migration; B-1/B-3/B-4/B-6 → functional
  (`tests/functional/test_agents_api.py` extension or a new `tests/functional/test_agent_kinds.py`) +
  unit; B-2 → functional (admin routes) + component + e2e; B-5 → functional + contract + integration;
  B-7 → component (`web/src/screens/AgentsScreen.test.ts`) + e2e (`tests/e2e/test_agents.py`) +
  accessibility; C-1/C-3/C-4/C-5/C-6 → unit (`tests/unit/test_settings_store.py`, new) + functional;
  C-2 → functional + component (settings screen).

## Test plan

### Unit — applies
- Guideline / skill: `docs/wiki/qa/unit.md` / **create-unit-tests**
- Required cases:
  - Handle keying across all **eleven** telegram tables: `handle` column default `main`, composite keys
    (`accounts` PK, `chats`/`topic_chats` unique, `managed_bots`), `bot2bot` `sender_key`
    `bot:<handle>:<user>`, `drop_account` cascade within one handle only, legacy rows reading as `main`
    (`unit-07` — boundary: the default value; error: cascade must not touch the other handle).
  - Per-handle provisioning map: the same Telegram account on two handles yields two credentials — the
    current `{telegram_user_id: airlie_user_id}` shape collapses duplicates and must not (`unit-01`).
  - Legacy single-token config expands to a one-entry handle list (`unit-03`, named for the scenario).
  - Resolver seam (B + C): store-global first, then config fallback; stored wins over configured; a local
    shadows a same-name global for its owner; missing binding names the binding (`unit-02` — every test
    asserts a result or a named error).
  - Settings store seeding: insert-if-missing never overwrites; `seed_version` marker; a shipped model
    rename arrives as a new row beside the stale one (`unit-07` edge cases).
  - Sampling resolution: the resolver returns a spec whose sampling comes from the store — judge 0.0,
    hypothesizer 0.7, chief 1.0 seeded unchanged (`unit-01`: call sites keep reading `spec.sampling`).
  - Companions: `unique (owner)` — a second companion raises; grants table enumeration union
    (global ∪ owned ∪ granted); skills rows `(owner, skill, path, content)` keep the `file` parameter
    working with sibling-file rows.
- File locations: `tests/unit/test_telegram_handle_store.py` (new), `tests/unit/test_settings_store.py`
  (new), extensions of `tests/unit/test_agents_store.py` and `tests/unit/test_config.py`.
- Existing coverage: `test_agents_store.py` covers owner scoping and name uniqueness for local agents
  only; `test_config.py`/`test_config_load.py` cover config loading, not the resolver; nothing covers
  handle keying, seeding, grants, companions or skills rows.
- Gaps: everything new above; the store tests must prove the cascade and the composite keys, not just the
  happy path.
- Rules: `unit-01`, `unit-02`, `unit-03`, `unit-06` (fakes at seams; real SQLite in tmp is the store's own
  data layer, not a mocked dependency), `unit-07`, `unit-08` (near-100% branch for the resolver and the
  handle keying — critical logic).

### Functional — applies (primary layer)
- Guideline / skill: `docs/wiki/qa/functional.md` / **create-functional-tests**
- Required cases:
  - Two-handle dispatch through the real handler/polling entry point with the Bot API doubled
    (`functional-01`, `functional-02`): A-1, A-2 (back-off isolation, failure logged with its handle),
    A-6 (acknowledged vs abandoned offset rule — the offset advances before dispatch, so the tests must
    assert per-update, not per-poll).
  - Same-account-two-handles end to end through the adapter: A-3 — provisioning pair resolution, link
    gate checks the pair, no cross-handle chat/credential/state leak.
  - Legacy config: A-4 — loads as one handle; the existing single-handle suite is the no-behaviour-change
    regression and must stay green unchanged (`functional-12`).
  - Agents scoping through `/v1/agents`: B-1 (stranger 404 for local agent and companion), B-3
    (grant → member sees it, non-member 404, revoke is immediate), B-4 (409 on second companion), global
    agent CRUD incl. 409 duplicate name and admin-only edit/delete (B-2 routes); auth 401 on every route
    (`functional-04` — happy/validation/auth/not-found/conflict per endpoint), assert bodies not just
    status (`functional-05`).
  - B-5 through the real surfaces: bound-handle message answers as the companion without `@`, web chat
    answers as the same companion with the same memory; the built-in default persona path (one code path,
    never two); explicit `agent:`/`squad:` selection beats the default.
  - B-6 through the `skill` tool: creator can load, stranger cannot list or load by name.
  - Enumeration surfaces stay in sync: mentions, `chat_options`, `/v1/agents`, Telegram `/agents`, skill
    enumeration — the stored-wins-over-configured rule; `chat_options`' first-occurrence merge fixed to
    match (`functional-04` edge: duplicate name across kinds).
  - C: empty store → config defaults (C-1); admin settings change → next turn uses it, no restart (C-2);
    CLI/bench resolution with no owner context (C-3 — CliRunner over on-disk dirs is functional, not
    integration, per the repo's tier rule); missing binding names the binding (C-4); judge at 0.0 (C-5).
- File locations: `tests/functional/test_telegram_shared_handles.py` (new, A), extensions of
  `tests/functional/test_agents_api.py` (B scoping/routes) or a new `tests/functional/test_agent_kinds.py`
  if it outgrows the existing file, new `tests/functional/test_settings_api.py` (C admin routes),
  extensions of `tests/functional/test_companion_api.py` (B-5 companion surface).
- Existing coverage: `test_telegram_adapter.py` covers the whole single-handle flow (pairing, polling,
  dispatch, topics, secrets) — the doubles and rig patterns to reuse; `test_agents_api.py` covers local
  agent CRUD + 404/409; nothing covers handles, globals, grants, companions entity, skills scoping,
  settings.
- Gaps: everything listed above; the functional rig must grow a second handle and a second provisioned
  account as fixtures (`functional-06` — reset fakes per test).
- Rules: `functional-01`–`functional-07`, `functional-10` (suite stays fast — no real I/O),
  `functional-12` (never delete a functional test; leave endpoints better covered).

### Contract — applies (narrow)
- Guideline / skill: `docs/wiki/qa/contract.md` / **create-contract-tests**
- Required cases: pin the serve-API surface the Telegram adapter consumes for the companion entity and
  the handle-qualified identity (B: "reached by the Telegram adapter through the serve API it already
  calls") — consumer-driven, only the fields the adapter actually uses (`contract-01`), one interaction
  per documented status code incl. 404/409 (`contract-05`), volatile ids via matchers (`contract-03`).
  The repo's mechanism today is hand-built `httpx.MockTransport` pins beside
  `tests/contract/test_http_engine.py` / `test_http_engine_wire.py` — no Pact toolchain exists in the
  tree; adopting one is a separate project.
- File locations: `tests/contract/test_companion_entity_wire.py` (new).
- Existing coverage: the engine wire pins; nothing pins the adapter↔serve companion boundary.
- Gaps: the whole boundary.
- Rules: `contract-01`, `contract-03`, `contract-05`; keeps the functional doubles honest (`functional-07`).

### Integration — applies to one extension only
- Guideline / skill: `docs/wiki/qa/integration.md` / **create-integration-tests**
- Required cases: handle-qualified companion identities against real Postgres — legacy `(telegram,
  <user id>)` rows reading as handle `main`, new handle-qualified external ids coexisting
  (extend `tests/integration/test_companion_store.py`, which already runs the real Postgres
  collaborator, `integration-02`). Everything else stays out: SQLite files are a module's own data layer
  (functional/unit), and the Ashley migration is a one-time live-stack procedure (manual, below).
- File locations: `tests/integration/test_companion_store.py` (extension).
- Existing coverage: owner-keyed identities in real Postgres already.
- Gaps: the handle qualifier on the external id.
- Rules: `integration-01` (confirmed functional + contract cannot cover a real-Postgres read path),
  `integration-02`, `integration-05` (legacy-row shape is the error/edge path here).

### E2E — applies (one journey)
- Guideline / skill: `docs/wiki/qa/e2e.md` / **create-e2e-tests**
- Required cases: one journey, justified by `e2e-01` — the operator creates a global agent through the
  admin surface and another person's composer `@` menu offers it without a restart (B-2's user-visible
  outcome across the API+UI boundary; not reliably verifiable at a lower layer because it spans both).
  Extend `tests/e2e/test_agents.py`, which already drives the screen and the composer menu. No Telegram
  e2e exists: there is no Telegram sandbox (`e2e-02`), so those journeys live at functional. Idempotent
  setup/cleanup (`e2e-03`), no fixed waits (`e2e-04`), evidence recording as the suite already does
  (`e2e-07`).
- File locations: `tests/e2e/test_agents.py` (extension).
- Existing coverage: screen listing, configured-vs-stored editability, composer menu — the rig to extend.
- Gaps: the global-agent-created-through-UI journey; kind labels visible in the journey.
- Rules: `e2e-01`, `e2e-02`, `e2e-03`, `e2e-04`, `e2e-07`.

### Component — applies
- Guideline / skill: `docs/wiki/qa/component.md` / **create-component-tests**
- Required cases:
  - `AgentsScreen.vue`: every row labelled with its kind (global / local / companion) — B-7; the kind is
    real text reachable by role/name, not colour alone (`component-01`, `component-02`,
    `accessibility-04`); the global-agent admin section (create/edit/delete, 409 duplicate surfaced as a
    user-visible error) (`component-06` — loading/error/empty states).
  - Admin settings section: machinery bindings list, operator edit takes effect next turn (C-2 surface),
    the four dotted pins (`telegram.audio`, `companion.embeddings`, `tools.image_gen`, `bridge.llm`) get
    rows, the screen shows config seed vs store value and which won (the story's drift mitigation).
  - Composer `@` menu: global ∪ owned ∪ granted ordering with the stored-wins rule (web-side of B-2/B-3).
- File locations: `web/src/screens/AgentsScreen.test.ts` (extension), new component tests colocated with
  the new admin/settings components (`web/src/**/*.test.ts`, matching the colocated convention).
- Existing coverage: `AgentsScreen.test.ts` covers today's configured+stored merge.
- Gaps: kind labels, admin surfaces, settings section.
- Rules: `component-01`, `component-02`, `component-04` (msw at the network boundary, reset in
  `afterEach`), `component-05` (no sleeps), `component-06`, `component-07` (axe on the new key surfaces).

### Mutation — applies (process)
- Guideline / skill: `docs/wiki/qa/mutation.md` / **create-mutation-tests**
- Required cases: enrol each feature PR's changed files via `task mutate:changed` (scope explicit per
  `mutation-02`). The critical logic — the resolver seam, the owner/handle scope rules, the seeding
  insert-if-missing, the offset-advance rule — is authz-adjacent critical logic: treat it at the
  `mutation-04` bar, triage every Critical/High survivor before merge (`mutation-06`), strengthen tests
  first, product-code changes to kill mutants need explicit approval (`mutation-08`).
- File locations: enrolment, not new files — the unit/functional tests above are the kill surface.
- Existing coverage: the weekly mutation run (`mutation-weekly.yml`) covers the tree; feature-branch
  runs are the gap this plan fills.
- Gaps: no mutant-catching test exists yet for any of the new logic — by construction.
- Rules: `mutation-01`, `mutation-02`, `mutation-04`, `mutation-06`, `mutation-08`.

### Accessibility — applies (inside component/e2e)
- Guideline / skill: `docs/wiki/qa/accessibility.md` / **create-accessibility-tests**
- Required cases: axe scans on the new admin surfaces and the Agents screen (`accessibility-08`,
  `component-07`); kind labels and status conveyed as text, not colour (`accessibility-04`,
  `accessibility-12` — query by role/label so semantics are asserted implicitly); every admin form input
  with an accessible name, errors programmatically associated (`accessibility-05`); keyboard-operable
  dialogs with focus trapped and restored (`accessibility-03`, `accessibility-09`); status changes
  (save success/error on bindings) announced (`accessibility-06`).
- File locations: the component tests above (component layer first, page layer second per the
  guideline's own split).
- Existing coverage: whatever axe assertions the current screens carry — extend, do not duplicate.
- Gaps: all new surfaces.
- Rules: `accessibility-03`–`accessibility-06`, `accessibility-08`, `accessibility-12`.

### Security — applies
- Guideline / skill: `docs/wiki/qa/security.md` / **create-security-tests**
- Threat model first (`security-04`): assets — N bot tokens, per-owner agent data, companion memory
  bindings, group membership; entry points — Telegram updates on N tokens, `/v1/agents` + new admin
  routes, the Telegram handler's link gate; trust boundaries — owner scope, handle scope,
  creator-vs-operator-vs-admin authority.
- Required cases (placed per `security-09` — authz at functional, secrets at unit, no abuse journey this
  story needs at e2e):
  - Object-level authz (`security-02`): cross-owner access to local agents/companions/skills is 404 by
    name (B-1, B-6, B-7); cross-handle state leak is impossible (A-3 — the identifier-swap attack on
    `(handle, telegram_user_id)`); a non-admin cannot create/edit/delete a global agent or a group;
    grant revocation is immediate, not cached.
  - Sentinel-owner privilege (`security-02`): a person must not be able to name their agent `global` or
    write a row with the sentinel owner through the local path.
  - Companion binding impersonation: a bound interface answers as its **owner's** companion — a message
    from one account on a bound handle must not resolve to another owner's companion.
  - Secrets (`security-05`): N-handle config never logs or exposes tokens — extend the existing
    token-bearing-logger pin (`test_telegram_foundation.py`) to every handle; `bot_token_env` stays the
    committed form, real tokens stay in env/`airlie.local.yaml` per AGENTS.md.
  - Test that error paths name the missing binding without echoing config values (C-4).
- File locations: the functional files above (authz cases beside their feature),
  `tests/unit/test_telegram_foundation.py` (logger pin extension).
- Existing coverage: the single-handle logger pin; `test_agents_api.py`'s sign-in-required test.
- Gaps: everything above — the initiative's whole point is scope rules, and scope rules are authz.
- Rules: `security-02`, `security-04`, `security-05`, `security-09`.

## Test coverage matrix

| AC # | Existing coverage | Needed (new or update) | Test type & location |
|------|-------------------|------------------------|----------------------|
| A-1 | `test_telegram_adapter.py` — single-handle polling/dispatch only | two-handle dispatch, other handle unaffected | functional — `tests/functional/test_telegram_shared_handles.py` |
| A-2 | `TestPolling` — single-token back-off | per-handle back-off isolation, failure logs its handle | functional — same file |
| A-3 | `TestPairingRoutes`/`TestAdapterStore` — single key space | `(handle, telegram_user_id)` keying, pair provisioning, no leak | unit + functional + security — `tests/unit/test_telegram_handle_store.py`, shared-handles file |
| A-4 | every existing test loads the legacy block (implicit) | explicit one-entry-list expansion, no behaviour change | unit — `tests/unit/test_config.py` + existing suite as regression |
| A-5 | None (one-time live procedure) | row-copy migration code + the live procedure | unit (migration fn) + manual (below) |
| A-6 | offset-advance rule untested per-update | acknowledged-not-replayed vs abandoned-redelivered | functional — shared-handles file |
| B-1 | `test_agents_store.py`/`test_agents_api.py` — local agents only | stranger 404 for local agent **and companion** | functional — `test_agents_api.py` ext / `test_agent_kinds.py`; unit for enumeration |
| B-2 | `tests/e2e/test_agents.py` — configured roles listed | global CRUD admin routes; create→composer journey; transitional read-only | functional + component + e2e — `test_global_agents_api.py` (new), `AgentsScreen.test.ts`, `tests/e2e/test_agents.py` |
| B-3 | None (no groups/grants exist) | grant → member sees / non-member 404 / revoke immediate | functional + unit + security — grants tests in the kinds file; `test_agents_store.py` ext |
| B-4 | None | `unique (owner)` 409 with edit pointer | functional + unit — kinds file; companion store tests |
| B-5 | `test_telegram_companion.py`, `test_companion_api.py` — memory keyed per owner | bound-interface answers without `@`, same memory web+Telegram, default persona one code path | functional + contract + integration — companion api tests, `tests/contract/test_companion_entity_wire.py`, `tests/integration/test_companion_store.py` ext |
| B-6 | None (skills global-only) | creator skill loadable by creator, invisible to others | functional + security — skill-tool tests in the kinds file |
| B-7 | `AgentsScreen.test.ts`, `tests/e2e/test_agents.py` — no kind labels | kind labels on every row; name-addressed 404 | component + e2e + accessibility — `AgentsScreen.test.ts`, `tests/e2e/test_agents.py` |
| C-1 | config defaults resolve today (implicit) | empty store → config default, nothing differs | unit + functional — `tests/unit/test_settings_store.py` (new) |
| C-2 | None | admin edit → next turn new model, no restart | functional + component — `tests/functional/test_settings_api.py` (new), settings screen test |
| C-3 | CLI paths resolve config today | CLI/bench read the seeded install-scoped store | functional — CLI test in `test_settings_api.py` or `tests/unit/test_settings_store.py` |
| C-4 | `cli.py:1099` KeyErrors today (the counter-example, untested) | failure names the missing binding | unit + functional — settings store tests; `coder` regression test |
| C-5 | `config/roles.yaml` judge 0.0 read at call sites | seeded per-role sampling, judge still 0.0 | unit — settings store tests; `test_http_engine_wire.py` stays green |
| C-6 | `test_config.py` validates today's block | no persona entries, no load-bearing sampling, non-sampling fields validate | unit — `tests/unit/test_config.py` ext |

- **CI done when**: every matrix row green in the gate above at its feature PR (B1 → C → A → B2), with
  `AIRLIE_TEST_BUDGET_MS=1000` on the pytest run; the Ashley manual test executed once, after A's
  automated criteria pass; `task mutate:changed` run per feature PR with Critical/High survivors triaged.

## Automated testing

- **Test types**: unit (`docs/wiki/qa/unit.md` / **create-unit-tests**), functional (primary;
  `docs/wiki/qa/functional.md` / **create-functional-tests**), contract (narrow adapter↔serve pin;
  `docs/wiki/qa/contract.md` / **create-contract-tests**), integration (one companion-Postgres extension;
  `docs/wiki/qa/integration.md` / **create-integration-tests**), e2e (one global-agent journey;
  `docs/wiki/qa/e2e.md` / **create-e2e-tests**), component (`docs/wiki/qa/component.md` /
  **create-component-tests**), mutation (process; `docs/wiki/qa/mutation.md` /
  **create-mutation-tests**), accessibility (inside component/e2e; `docs/wiki/qa/accessibility.md` /
  **create-accessibility-tests**), security (placed per `security-09`; `docs/wiki/qa/security.md` /
  **create-security-tests**).
- **New / updated files**: `qa/kickoff-notes/shared-handles-and-persona-scope.md` (this file); then per
  feature PR — `tests/functional/test_telegram_shared_handles.py`, `tests/unit/test_telegram_handle_store.py`,
  `tests/functional/test_global_agents_api.py` (or `test_agent_kinds.py`), `tests/functional/test_settings_api.py`,
  `tests/contract/test_companion_entity_wire.py`, extensions of `tests/functional/test_agents_api.py`,
  `tests/functional/test_companion_api.py`, `tests/unit/test_agents_store.py`, `tests/unit/test_config.py`,
  `tests/unit/test_telegram_foundation.py`, `tests/integration/test_companion_store.py`,
  `tests/e2e/test_agents.py`, `web/src/screens/AgentsScreen.test.ts` + new colocated component tests.
- **Pipeline**: the full gate per AGENTS.md plus, per feature PR: `task test:unit`,
  `task test:functional`, `task test:contract`, `task test:integration` (B2 only), `task test:e2e` (B1/B2),
  `task web:gate` (B1/B2), `task mutate:changed`.
- **Unit budget**: new unit tests under the 1000 ms CI budget, or quarantined in `tests/unit/quarantine.toml`
  with a `slow:` / `flaky:` / `clock:` reason — never silently slow. The handle-store and settings-store
  tests are pure SQLite-in-tmp and resolver logic; they should stay far under budget.
- **Out of scope**: visual-regression (no dedicated runner in this repo — e2e evidence only); ai-skill
  (no prompt or skill markdown text changes; slash-command skills stay global and seeded unchanged —
  revisit only if the studio router's skill folding changes); performance (no AC states a latency or
  throughput budget; "N polls are trivial" is a design claim, not a testable acceptance criterion);
  per-handle webhook secrets, hot-add, per-handle rate limits (story's own v1 out-of-scope); Telegram
  e2e (no sandbox exists — `e2e-02`).

## Manual tests (exceptions only)

### Ashley migration dry-run and execution (A-5)
- **Preconditions**: A's automated acceptance criteria pass; the pre-flight check of homenet stack 16 is
  done first — the story is explicit that this step rests on live-stack facts the tree cannot show (the
  source container's state-file path, its token env name, and whether Ashley's handle is the same
  Telegram account as the main handle).
- **Steps**: 1. Back up the `airlie-telegram-ashley` state file's `telegram.sqlite` (a copy, never an
  overwrite of the shared volume's files — see the credential-overwrite lesson). 2. Add Ashley's handle to
  the shared adapter config. 3. Run the row-copy migration into the keyed store under her handle key.
  4. Start the shared adapter; message Ashley's handle as a previously linked user. 5. Verify her
  credential and chat map answered from the copied rows. 6. Retire the `airlie-telegram-ashley` stack
  service; redeploy the stack; confirm one telegram service remains and serve/adapter/companion come back.
- **Expected result**: no linked user re-links; the ashley container and stack service are gone; the
  shared volume stays; an update whose offset never advanced during the restart is redelivered and an
  acknowledged one is not (A-6's live half). Fallback if a credential does not survive the copy: one
  `/link` per affected user.

## Pitfalls / risks

- **Eleven tables, not two.** The story keys every table in `serve/telegram/store.py` by handle —
  verified eleven `CREATE TABLE` statements. A table missed in the migration is a cross-handle state
  leak (A-3 fails silently). The unit tests must enumerate the table list, not spot-check `accounts`.
- **The offset advances before dispatch** (`polling.py` — "acknowledged before handling: a crash skips,
  never replays"). Redelivery semantics are per update, not per poll: a test that stops "the poll" and
  asserts replay will encode the wrong rule. Assert per-update, and distinguish abandoned-mid-flight from
  failed-poll.
- **The provisioning map collapses today.** `{telegram_user_id: airlie_user_id}` (`serve/telegram/app.py`)
  cannot represent one account on two handles; the per-handle `{(handle, telegram_user_id): …}` fix is the
  AC, and the duplicate-collapse is the exact bug a test must pin.
- **`coder` KeyErrors at runtime today** (`cli.py:1099`, verified) — C-4's resolver fix must turn that
  class of failure into a named-binding error; write the `coder` counter-example as a regression test
  first, per the story's own framing.
- **Enumeration surfaces must move together.** `chat/mentions.py`, `chat/api.py` (`stored_names` +
  `chat_options` first-occurrence merge), `/v1/agents`, Telegram `/agents`, the Agents screen and the
  skill tool all enumerate; the stored-wins-over-configured rule and the local-shadows-global rule apply
  across all of them. Fixing one and leaving another is the drift the story names.
- **Rollout order is a test dependency.** B1 lands before C (C's persona removal needs B1's store), A
  before B2's companion bindings need A's handle-qualified ids, and Ashley's migration is last and gated
  on the live-stack pre-flight. A PR that lands out of order needs this plan's tiers re-cut, not copied.
- **Tokens are secrets in a config that now holds N of them.** `bot_token_env` is the committed form;
  the logger-pin test (currently single-handle) must cover every handle, and no test may embed a real
  token shape that could be mistaken for one (AGENTS.md: real endpoints/keys never go in git).