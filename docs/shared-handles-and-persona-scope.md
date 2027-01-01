# Shared handles and persona scope (one initiative, three parts)

**Status:** Draft — every "current state" claim below was read from the tree on 2027-01-01, not recalled.
**Review round 2027-01-01 (PR #384):** the decisions this review left open are decided in place; the
index is at the end, under *Decisions from review*.
**Author:** @Qwen, with review by @airlie-architect · January 2027

Two complaints arrived together and they are one initiative:

1. **Channel handles do not scale.** Every Telegram handle costs a container today, so a per-person
   handle economy multiplies containers, state files and stack services.
2. **Identity scope is implicit.** Roles, agents, companion memory and skills each carry a different
   notion of "mine" vs "everyone's", and nothing states the rule. Creator-restricted companion
   personas are the motivating case.
3. **The roles config is an old concept doing two jobs.** Personas (install data) and machinery
   (product-wiring names plus model bindings) share one `roles:` block, and both halves freeze
   install data in a file with restart-to-change.

The three connect: scoped personas make a per-person handle worth having, shared handles make it
cheap, and retiring the roles config is what lets all the kinds live in one place.

---

## Current state (verified)

### Channels: one process, one token, one poll loop

- The adapter builds one bot client from one token at startup (`src/airlie/serve/telegram/session.py`
  → `bot_token()`, env `AIRLIE_TELEGRAM_BOT_TOKEN` or `telegram.bot_token` in config) and runs one
  long-poll against it (`src/airlie/serve/telegram/polling.py` → `poll_updates`,
  `clients.py` → `get_updates`).
- Telegram's actual rule is **one listener per token**, not one token per process: a second poller on
  the same token gets a 409 and splits updates (`deploy/homenet/docker-compose.yml` states this).
  Nothing stops one process from running N poll loops, one per token.
- Per-adapter state is one SQLite file (`telegram.sqlite`: per-user credentials, chat→thread map,
  pending approvals, turn locks), single-writer. It is a separate *file* inside the stack's one shared
  `airlie-state` volume, not a volume of its own — the file separation is what lets serve and the
  adapter share the volume (`deploy/homenet/docker-compose.yml` mounts `airlie-state` for both).
- Deployment cost per handle today: one stack service, one container, one state file inside the shared
  volume, and every redeploy recreates **all** services in the stack (observed 2026-12-31 on live
  stack 16: adding `airlie-telegram-ashley` restarted serve, the Bubbles adapter and the companion
  for a few seconds — a live-stack observation, not a tree fact).

### Identity: three kinds exist in pieces, none named

The product speaks of three kinds of addressable entity; the tree carries pieces of each under
different names:

| Kind | Use case | What exists today | Gap to first-class |
| --- | --- | --- | --- |
| **Global agent** | a shipping agent every employee uses | a **role** (`config/roles.yaml` + the `chat.agents` list, `config/schema.py:389`); the Agents screen shows them read-only with a "configured" badge (`web/src/screens/AgentsScreen.vue:52-68`) | creation is a config-file edit plus a restart — no operator CRUD; the kind is unnamed |
| **Local agent** | a payroll agent one person built | the **agents store** (`src/airlie/agents/store.py`): owner-keyed, `unique (owner, name)`; another person's agent is a 404, not a refusal (`src/airlie/agents/api.py`); Telegram `/agent new`; editable rows on the Agents screen | nothing, if local means creator-private; team/group sharing does not exist |
| **Companion persona** | one voice with persistent memory, reachable from many interfaces | pieces only: companion memory is per-owner (`src/airlie/companion/store.py`: `memory` keyed `(owner, key)`, `knowledge` per owner) and `identities` already maps **any interface's** `(channel, external_id)` to one owner — the multi-interface substrate exists | no companion entity binds a voice to the owner's memory and to interface bindings; the voice today is a side effect of a role (global) or an agent's instructions (per-user), never named "the companion" |

Skills sit under all three as a capability layer, and are global-only today: directories the `skill`
tool globs, **no per-user loader exists**.

The per-person agent path is wired end to end today: the composer menu and `@` resolution merge the
owner's agents with the global ones (`src/airlie/chat/api.py:717-718` and `:1203` via
`agents.names(thread.owner)` and `chat/mentions.py`), and Telegram exposes the same API as `/agents`
and `/agent new <name>` (`src/airlie/serve/telegram/handler.py:580`).

What is **not** true today: that a companion persona is "just an agent plus memory." A companion is
defined by its persistence and its single voice across interfaces. Today the memory is keyed per
owner and shared by whatever personas that owner uses, the voice is an unnamed side effect of a role
or an agent's instructions, and interface bindings live in `identities` per owner rather than per
companion. The kind needs a name and an entity.

---

## Feature A — shared-handle adapter: one container, N handles

**Why:** N handles = N containers + N state files + N stack services + a full-stack blip per redeploy.
The ceiling should be process resources (N in-flight long-polls are trivial), not orchestration.

**Design:**

- Config: `telegram.handles` — a list of `{name, bot_token_env | bot_token}` entries; the existing
  single-token form stays as a shorthand that expands to a one-entry list, so today's configs load
  unchanged.
- Runtime: one asyncio poll task per handle (`poll_updates` is already per-bot and already backs off
  and retries per poll); each update is dispatched as its own task today, so a dispatch error is
  contained per update. Add per-handle supervision so a handle whose polls keep failing backs off
  without touching the others, and log which handle a failure belongs to.
- State: one SQLite per adapter process, keyed by handle. All **eleven** tables in
  `serve/telegram/store.py` take the handle, not just credentials/chats/turns: `accounts`, `chats`,
  `approvals`, `confirmations`, `turns`, `topic_chats`, `bot2bot_seen`, `bot2bot_rate`,
  `bot2bot_depth`, `managed_bots`, `business_connections`. Every table carrying `telegram_user_id`
  gains a `handle` column (default `main`, so a legacy single-handle config loads with no row rewrite),
  the composite keys take it (`accounts` PK `(handle, telegram_user_id)`, `chats` unique
  `(handle, telegram_user_id, chat_id)`, `topic_chats` likewise with the topic, `managed_bots` PK'd on
  the pair), bot2bot's `sender_key` becomes `bot:<handle>:<user>`, and `drop_account`'s cascade
  deletes within one handle only. Same process stays the single writer, so the single-writer
  invariant holds; the shared state volume stays, one state file for all handles.
- Provisioning: the `telegram.users` map moves under each handle entry (a person is provisioned per
  handle); a top-level map stays as the fallback for configs that have not moved. The `provisioned`
  map the app builds from it (`serve/telegram/app.py:228,311` — `{telegram_user_id: airlie_user_id}`,
  which collapses duplicates) becomes per-handle — `{(handle, telegram_user_id): airlie_user_id}` —
  so the same Telegram account provisioned on two handles resolves to two credentials, and the
  handler's link gate (`handler.py:481-483`) checks the pair.
- Transports: v1 shared handles are **polling-only**. Webhook mode (`telegram.public_url`: one HTTPS
  origin, one `webhook_secret`, constant-time compare at `app.py:275-278`) and the Mini App backend
  (mounted on the webhook app only, `app.py:254-257`) stay single-handle: a config that sets
  `public_url` keeps the legacy single-token block. Per-handle webhook secrets are out of scope —
  homenet runs no public URL at all today.
- Stop and redelivery, precisely: a stop abandons the poll in flight and the container ends inside
  its stop grace. The acknowledgment rule is per update, not per poll: `poll_updates` advances the
  offset *before* dispatch (`polling.py:58-60` — "acknowledged before handling: a crash skips, never
  replays"). An update whose offset advanced is acknowledged and is **not** redelivered even if its
  dispatch task crashed; an update that never advanced — a poll abandoned mid-flight at stop, or a
  failed poll — comes again on the next start. Offsets live in each poll task, so one handle's stop
  never touches another's.
- **Migration (Ashley):** add her handle to the shared adapter, move her `telegram.sqlite` rows into
  the keyed store under a new handle key, retire the `airlie-telegram-ashley` stack service (its
  container and state file; the shared volume stays — serve's files live in it). Existing linked
  users keep their credential if the move is a row copy; a re-link is the fallback and is one
  `/link` away. The person is named **Ashley** throughout, matching the live service name. This step
  rests on live-stack facts the tree cannot show — the source container's state-file path, its token
  env name, and whether her handle is the same Telegram account as the main handle — so it is gated
  on a pre-flight check of homenet stack 16 before it runs; the "read from the tree" header does not
  cover it.

**Acceptance criteria:**

- [ ] Given two handles configured, When either handle receives a message, Then the update dispatches as
      the provisioned person and the other handle's poll task is unaffected.
- [ ] Given handle A's token revoked or its network failing, Then handle A's poll backs off and retries
      while handle B keeps polling and dispatching.
- [ ] Given two handles provisioned for the same Telegram account, Then each handle answers as the same
      airlie person with its own credential and chat map: state, provisioning and identity are keyed
      `(handle, telegram_user_id)` everywhere — including the companion binding's handle-qualified
      Telegram external id — so no cross-handle state leaks.
- [ ] Given a config with the legacy single-token `telegram:` block, Then it loads as a one-handle list
      with no behaviour change.
- [ ] Given the Ashley migration, Then no linked user needs to re-link, and `airlie-telegram-ashley`'s
      container and stack service are gone (its state file's rows moved under the shared adapter's
      handle key; the shared volume stays).
- [ ] The stack defines one telegram service for all handles; a redeploy restarts each handle's poll
      tasks together, and updates whose offset never advanced are redelivered on restart — updates
      already acknowledged are not (the offset-advance rule above).

**Out of scope (v1):** webhook mode per handle (webhook and Mini App stay single-handle); per-handle
rate limits; hot-adding a handle without a restart.

**Risk:** loss of per-handle process isolation — a crash in shared code takes all handles down.
Mitigation: the per-update task containment already exists; keep poll-task failures inside their own
task; the isolation lost is small relative to the orchestration saved.

**Sizing:** M (3–5 days). The poll loop, dispatch containment and store all exist per-token already.

---

## Feature B — the three kinds as first-class: global agent, local agent, companion persona

**Why:** the product speaks in three kinds — a shipping agent for everyone, a payroll agent one person
built, a companion with a voice and a memory across interfaces — and the tree speaks in four
mechanisms (roles, the agents store, the companion store, skill dirs) with none of the kinds named.
Every new feature re-derives scope by accident.

**Design:**

- Name the kinds once, in config docs, the API and the UI: **global** (everyone in the install),
  **local** (creator's, grantable to groups), **companion** (one per person, persistent memory, one
  voice, bound interfaces). The scope rule stays the one the agents store already implements: creator
  kinds are owner-keyed and another person's entity is a 404, not a refusal
  (`src/airlie/agents/api.py`).
- **Global agents:** operator CRUD in v1 — a store-backed global scope. The agents store's shape does
  **not** carry a persona (`agents/store.py` holds name, description, instructions, base role, model,
  max_conversations only), so a global row persists the full persona instead: every `RoleSpec` field
  except `sampling` (C drops it) — prompt as inline text (migrated rows copy `prompts/roles/<name>.md`
  into the row; a config path does not survive the move), tools, skills, knowledge, vision, thinking,
  thinking_budget, max_tokens, max_context, max_steps, chat_template_kwargs, summary, and the
  behavior flags. Global rows use a sentinel owner (`global`); `unique (owner, name)` still governs,
  so two admins cannot create the same name twice (409), and any admin can edit or delete any global.
  Execution resolves through one seam: every `cfg.roles[...]` read (the inventory is under Feature C)
  resolves store-global first, then config — so `chat.agents`, `chat.task.*`, `teams.role`,
  `story.build_role` and the image workflows keep naming the same names; only the backing store
  changes. The shipped persona entries **migrate into it and leave the config block**, under C's
  single seeding rule (insert-if-missing, `seed_version` marker). Merge-with-read-only-defaults is
  rejected: two homes for one concept is exactly the rot this initiative removes. Admin surface: API
  routes plus an admin section on the Agents screen; changes take effect without a restart.
- **Local agents:** the agents store gains a grants mechanism: a `groups` entity and a `grants` table
  (agent_id, group_id). Enumeration becomes global ∪ owned ∪ granted-to-my-groups; revocation is
  immediate and 404s for removed members exactly as it does today for strangers. No groups or
  membership store exists today — OIDC `allowed_groups` (`config/schema.py:1126-1137`) is a sign-in
  allowlist, not a grants source — so v1 invents exactly one: groups are store entities the
  **operator** creates and administers, membership a manual list on the admin surface, no OIDC claim
  sync in v1. The authority split is one hierarchy, not a contradiction: the creator administers the
  **grants** on their own agent (which groups it may go to — that is what *local* means), the
  operator administers **groups and membership**, and administers everything through the admin surface
  as an override.
- **Companion persona:** one per person, enforced `unique (owner)`. The entity lives in
  `agents.sqlite` — a `companions` table beside the agents table, the same owner-keyed pattern —
  reached by the Telegram adapter through the serve API it already calls; no new DSN anywhere (the
  companion Postgres keeps memory, knowledge and identities). The entity carries the single persona
  inline (voice/prompt + model + request-time defaults) — **no base role**, which would be circular
  once C dissolves the `chat` config role — plus **interface bindings** (web chat and Telegram handles
  at v1; voice calls and phone notifications when those channels exist). A person with no companion
  gets a built-in default persona, lazily created at first use and seeded from today's `chat` role
  values — one code path, never two. Explicit selection beats the default: a chat set to `agent:` or
  `squad:` runs that; a bound interface with no selection answers as the owner's companion.
  `identities` already resolves any interface to an owner; bindings decide which interface the
  companion answers on, and a bound interface answers as the owner's companion by default, no `@`
  needed. Identity note: `identities` are keyed `(channel, external_id)` with channel `telegram` and
  external_id the bare Telegram user id (`companion/store.py:39-42`, `handler.py:531-541`), so two
  handles of one account collapse there; the companion binding layer takes Feature A's
  handle-qualified external id, and legacy rows read as handle `main`.
- Memory needs no re-keying: `memory`/`knowledge` stay keyed `(owner, …)` because a person has one
  companion and its memory is the owner's — "a personal assistant that actually knows everything
  about you" is one self per person, and the companion references it.
- **Skills** (capability layer): a creator-scoped skill store as SQLite rows in a named `skills` table
  in `agents.sqlite` — not per-owner directories, which would add filesystem permissions and cleanup
  for no gain. Rows are `(owner, skill, path, content)`: `SKILL.md` plus any sibling files are rows,
  so the `skill` tool's `file` parameter keeps working — a single-blob row would break it. Injection
  is **per turn and owner-scoped**, the way agents already get (`agents.all(owner)` per turn,
  `chat/api.py:765-770`): `chat_skills` loads once at startup today (`serve/app.py:971-972`) and is
  passed per turn, and a creator's rows merge into that per-turn set for their creator only — not
  into the global library, which does no globbing per turn. It applies to all three kinds.
- Enumeration surfaces to keep in sync: `chat/mentions.py` + `chat/api.py:717-718` (`stored_names`)
  and `:1203` (`chat_options`), `/v1/agents`, the Telegram `/agents` + `/agent` commands
  (`handler.py:580`), the Agents screen (today it merges configured + stored, `AgentsScreen.vue:52-68`;
  it gains kind labels), and the skill tool's enumeration. Enumeration is not execution — the
  execution surfaces that must see the same global ∪ owned ∪ granted union: `chat/hooks.py:182`
  (`agent_section` roster), `chat/task_tool.py:153-181` (roster + `cfg.roles[agent.role]` spec
  resolution), `chat/api.py:765-770` (per-turn `agents.all(owner)`), and the passthrough's role
  resolution (`serve/app.py:987`). One duplicate-name rule across all of them: **stored wins over
  configured** — what `AgentsScreen.vue` already does; `chat_options`' first-occurrence merge
  (`chat/api.py:1203`) is fixed to match during the transition — and where a global and a local share
  one name, the owner's own local wins for that owner (closest scope). After C's migration no
  configured persona remains, so the first rule only governs the transition.

**Acceptance criteria:**

- [ ] Given Ashley creates a local agent or a companion named `payroll`, When Noah lists, `@`-completes
      or requests it, Then it is absent / 404, never visible or runnable.
- [ ] Given the operator creates a global agent `shipping` through the admin surface, When any
      person's composer opens, Then it is offered without a restart. Shipped config personas stay
      listed read-only only **until C's migration runs** — a transitional state with a defined end:
      after it, the migrated global agents are listed and editable.
- [ ] Given Ashley grants `payroll` to the accounting group, When an accounting member lists agents,
      Then it is present; When a non-member lists, Then it is 404; When the grant is revoked, Then it
      disappears immediately.
- [ ] Given Ashley already has a companion, When she creates a second, Then it is refused (409) with
      a pointer to edit the existing one.
- [ ] Given a companion with a bound Telegram handle, When a message arrives on that handle, Then the
      companion answers — without an `@` — with its voice and its owner's memory; When the same person
      chats on the web, Then the same companion answers with the same memory.
- [ ] Given a creator skill, When its creator runs a chat, Then the `skill` tool can load it; When
      another person runs a chat, Then it is not listed and cannot be loaded by name.
- [ ] The Agents screen labels every row with its kind (global / local / companion), and a creator
      entity is unreachable for other owners by name — the API's only address (`/v1/agents/{name}`);
      id-addressed detail is out of scope, so none is designed.

**Out of scope (v1):** ownership transfer or linking of a creator entity (making another person's
agent their own — group *grants* are in scope above; ownership never moves); operator-private
globals; voice-call and phone-notification channels; a skill registry or remote install; renaming
entities (the name is the address); id-addressed entity detail.

**Risk:** scope sprawl — every new entity type re-litigates the rule. Mitigation: one owner column and
one 404 rule for all creator kinds; the table above is the reference.

**Sizing:** L (5–10 days): global CRUD surface + groups/grants + companion entity + skill scoping +
UI kind labels. The naming/labels half alone is a day and can land first.

---

## Feature C — the roles config retires: names are wiring, bindings are install data

**Why:** the `roles:` block does two jobs, and both halves freeze install data in a file. The persona
entries are install data wearing a product-wiring costume; the evidence the concept is rotting is
already in the tree — `cli.py:1099` hardcodes `cfg.roles["coder"]` and `coder` is not in
`roles.yaml` anymore, so that command KeyErrors at runtime today. The machinery entries are literal-
name product wiring *plus* model bindings; the binding half ("the judge runs on the 4B, the
aggregator on the coder model") is install data too, and the workhorse bindings (chief, supervisor,
aggregator, …) swap models as the catalog moves. Airlie hosts no models, so temperature and friends
are request-time parameters the engine interprets — never config-owned install truth.

**Design:**

- **Names stay wiring — the full inventory, read from the code and the shipped configs.** Every
  `cfg.roles[...]` site and every config value naming a role, classified by one rule: a name the
  product's own workflows or machinery resolve literally is **machinery**; a name a person addresses
  or an editable config value picks as a persona is a **persona**:
  - Machinery (stays wiring, never a store entity; deleting one still breaks a topology, by design):
    `summarizer` (`lts.summarizer.role`, `airlie.yaml:116`), `distiller` (the companion digest's
    default role, `companion/digest.py:71`), `judge` (`lts.controller.judge_role`,
    `aggregator.judge_role`, `airlie.yaml:111,170`), `hypothesizer` (`fork.hypothesis_role`,
    `airlie.yaml:144`), `chief` (`router.kind: chief`; studio seats), `supervisor`, `aggregator`
    (`aggregator.role`, `airlie.yaml:169`), `lhr` (`CHAT_SKILL_TOOL_ROLES`, `serve/app.py:246`), and
    the image workflow's `image_router`, `image_prompter`, `image_prompter_uncensored`,
    `image_prompter_coding` (`config/workflows/text-to-image.yaml`).
  - Personas (leave config for the global-agent store — B): `architect`, `product`, `ux`, `design`,
    `docs`, `research`, `security`, `reviewer` — exactly the `chat.agents` list (`airlie.yaml:79`)
    plus the `chat.task.*` roster — and `chat` itself, which dissolves (below). Editable config values
    that name them (`chat.agents`, `chat.task.default_role`/`roles`, `teams.role` (`airlie.yaml:161`),
    `story.build_role` (`airlie.yaml:211`)) keep the same names; the resolver finds them in the store
    after migration. `reviewer` is the honest dual case: a persona in `chat.agents` **and** the
    literal audit seat (`SEAT = "reviewer"`, `prompts/audit.py:28`, read by `cli.py:1695-1705`) — it
    migrates like the other personas, and the literal read keeps working because every
    `cfg.roles[...]` read goes through the resolver seam. That is exactly what the seam is for: a
    literal code reference does not require the name to stay in config, only for the resolver to find
    it somewhere.
  - `coder` is the counter-example: named literally at `cli.py:1099` but in no config — a wiring name
    that KeyErrors at runtime today. The new resolver names the missing binding instead.
- **Bindings become install data.** An **install-scoped settings store** (no owner column — the CLI
  and bench paths resolve it with no owner context) holds role-name → model. Its home is a named
  file: a new `settings.sqlite` in `observability.state_dir`, beside `auth.sqlite`, `agents.sqlite`
  and `models.sqlite` — there is no single "serve state SQLite" today (state is split across many
  files: `auth.sqlite`, `board.sqlite`, `agents.sqlite`, `squads.sqlite`, `models.sqlite`,
  `chat/threads.sqlite`, `telegram.sqlite`, …), so the file is named rather than assumed. It follows
  the store split (operational state in SQLite, durable per-owner state in companion Postgres), and
  writes go through serve's admin API only — a Postgres home would drag a DSN into every CLI and bench
  path for no gain. **One seeding rule, everywhere: insert-if-missing, never overwrite.** Serve seeds
  at startup; CLI and bench paths call the same `ensure_seeded()` from the store's open, so a fresh
  operator Mac that never ran serve still gets defaults on first CLI use. A `seed_version` marker
  distinguishes shipped rows from operator edits: an upgrade inserts defaults for names that do not
  exist and never touches a row that does — an operator edit cannot be clobbered, and a shipped model
  rename arrives as a new row the admin screen shows beside the stale one. Lookups resolve the store
  first and fall back to the config default, so a shipped install behaves as today until someone
  edits.
- **One GUI surface for every binding.** An admin settings section lists every machinery binding; the
  operator changes the volatile ones as the catalog moves, with effect on the next turn and no
  restart. The non-role pins are **not** role-name bindings — `telegram.audio.model`
  (`config/schema.py:592-604`), `companion.embeddings.model` (`schema.py:729`),
  `tools.image_gen.model` (`schema.py:823`) and `bridge.llm.model` (`schema.py:803`) map a dotted
  keyspace to a model, not a role to a model — so the store holds two tables: `role_bindings`
  (role → model + per-role request defaults) and `pins` (dotted key → value). All four pins get a GUI
  row. There is no "classifier model" pin in the tree — `classifier` appears nowhere in `src/airlie`
  — so none is listed. Volatility is a property of usage, not a classification in the system.
- **Sampling leaves the config block — per-role values move with it.** Dropping sampling outright
  would erase real differentiation (`judge` 0.0, `hypothesizer` 0.7, `chief` 1.0 in
  `config/roles.yaml`, read at ~20 call sites), so the decision: per-role sampling values become
  **request-time defaults in the bindings store** — `role_bindings` carries each machinery role's
  sampling, seeded from today's config — and the resolver returns a spec whose sampling comes from
  there, so every call site keeps reading `spec.sampling` unchanged. The inventory they read at
  (verified 2027-01-01): `engine/http_engine.py:232-247`, `chat/turn.py:693,731`,
  `chat/task_tool.py:195`, `serve/app.py:1374`, `supervisor/triage.py:138`,
  `topology/diversify.py:45,101`, `topology/review.py:147`, `topology/studio.py:248`,
  `prompts/audit.py:79`, `orchestrator.py:223`, `squads/runner.py:104`, `teams/native_team.py:497`,
  `teams/autogen_team.py:159-180`, `cli.py:270,1099,1214,1230`. The config `sampling:` fields drop in
  the same migration — not kept as a one-release override (decided 2027-01-01). `RoleSpec` itself
  stays: `thinking`, `thinking_budget`, `max_tokens`, `max_context` and their config-load validation
  are not sampling, and dropping `Sampling` does not retire the role spec.
- **The `chat` fork dissolves — every field assigned.** The `chat` role carries more than voice and
  sampling: prompt (`chat/hooks.py:223`), `vision` (`chat/api.py:832`, `serve/app.py:1146`),
  slash-command skills (`serve/app.py:971-972`), the default model (`chat/api.py:501,677`,
  `serve/app.py:1160`) and thinking/budgets (`chat/api.py:900`). Assignment: voice, prompt, vision,
  model, thinking and budgets → the owner's companion persona (Feature B), seeded from today's `chat`
  values; a person with no companion answers through the built-in default persona, so there is one
  code path, never two. Slash-command skills stay **global** install data (seeded from `skills/chat`),
  loaded through the same per-turn skill seam — not per-person in v1. `CHAT_SKILL_TOOL_ROLES`
  (`serve/app.py:246`) is machinery and stays. `chat` leaves the config block like the rest.
- **Personas leave config entirely** (Feature B's migrate-and-remove), so the block keeps only what
  wiring still names.

**Acceptance criteria:**

- [ ] Given a shipped install with an empty store, Then every binding resolves from its config
      default and nothing behaves differently from today.
- [ ] Given the operator changes `aggregator`'s model in the admin settings, When the next turn
      runs, Then it uses the new model with no restart.
- [ ] Given the CLI or a bench path with no owner context, When it resolves a machinery binding,
      Then it reads the install-scoped store (seeded defaults) and works.
- [ ] Given a missing binding name, Then the failure names the missing binding instead of raising
      KeyError (`cli.py`'s hardcoded `coder` is today's example of the silent class).
- [ ] Given judge's binding after migration, Then judge runs at temperature 0.0 as today — per-role
      sampling defaults seeded, no behaviour change.
- [ ] Given the config block after migration, Then no persona entry remains, no sampling field is
      load-bearing, and `RoleSpec`'s non-sampling fields still validate.

**Out of scope (v1):** per-owner machinery bindings; hot-adding a binding name (names ship with
code); per-engine sampling profiles.

**Risk:** two sources of truth (config default vs store value) drift confusingly. Mitigation: config
is the seed, the store is the live value, and the admin screen shows both plus which one won.

**Sizing:** M (3–5 days): install-scoped store + seeding + lookup seam + admin surface + sampling
removal.

---

## Rollout

Suggested order, corrected so no step depends on a store a later step builds: **B1 first** — the
naming/labels half plus the global-agent store, the resolver seam and the persona migration (this is
the store C's persona removal needs, so it cannot come after C); then **C** — machinery bindings,
pins, per-role sampling defaults and the admin settings surface (persona removal already done by B1);
then **A** — shared handles; then **B2** — the companion entity, groups/grants and the creator skill
store. Ashley's migration is A's last step and should land after A's acceptance criteria pass.

---

## Decisions from review (2027-01-01)

The review named these decisions as open; each is decided in place above, and this log is the index:

- **A — state keying:** `(handle, telegram_user_id)` across all eleven Telegram tables, a per-handle
  provisioning map, a handle-qualified companion identity; legacy rows read as handle `main`.
- **A — transports:** shared handles are polling-only; webhook and Mini App stay single-handle.
- **A — redelivery:** the precise offset-advance rule — acknowledged updates are never replayed,
  abandoned-poll and failed-poll updates are.
- **A — migration:** the person is Ashley (matching the live `airlie-telegram-ashley` service); the
  migration's live-stack facts are enumerated and gated on a pre-flight check of stack 16.
- **B — global agents:** persist the full persona (`RoleSpec` minus sampling), sentinel owner
  `global`, 409 on a duplicate name, one resolver seam for every `cfg.roles[...]` read.
- **B — groups:** operator-created with a manual membership list, no OIDC sync in v1; grants are
  creator-controlled, membership operator-controlled; group grants are in v1 — what is out of scope
  is ownership transfer, not granting.
- **B — companion:** an `agents.sqlite` `companions` table via the serve API; a lazy default persona
  for a person with none (one code path); explicit `agent:`/`squad:` selection beats the default; no
  base role.
- **B — skills:** a named `skills` table in `agents.sqlite`, sibling files as rows, per-turn
  owner-scoped injection.
- **B — duplicate names:** stored wins over configured; a local shadows a same-name global for its
  owner.
- **B — ACs:** shipped config roles are read-only only until the migration (a defined transitional
  state); id-addressed detail is dropped (the API is name-addressed).
- **C — wiring inventory:** enumerated and classified; `distiller` and `lhr` are machinery; `reviewer`
  is the honest dual case (persona + literal audit seat); `coder` stays the counter-example the
  resolver fix names.
- **C — install store:** a new `settings.sqlite`; insert-if-missing seeding with a `seed_version`
  marker, shared by serve and the CLI/bench paths.
- **C — pins:** a separate dotted keyspace (`telegram.audio`, `companion.embeddings`,
  `tools.image_gen`, `bridge.llm`) with GUI rows; the classifier pin does not exist in the tree and
  is removed.
- **C — sampling:** per-role defaults in the bindings store (judge 0.0, hypothesizer 0.7, chief 1.0
  unchanged); the call-site inventory is recorded; `RoleSpec`'s non-sampling fields stay.
- **C — the `chat` fork:** prompt, vision, skills, model and budgets all assigned; slash commands
  stay global; the default persona covers a person with no companion.
- **Ordering:** B1 (global store + persona migration) lands before C; C no longer requires a store it
  does not have.

Still open: none.