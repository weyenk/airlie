# Shared handles and persona scope (one initiative, three parts)

**Status:** Draft — every "current state" claim below was read from the tree on 2027-01-01, not recalled.
**Author:** @Qwen, with review by @airlie-architect · January 2027

Two complaints arrived together and they are one initiative:

1. **Channel handles do not scale.** Every Telegram handle costs a container today, so a per-person
   handle economy multiplies containers, volumes and stack services.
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
  pending approvals, turn locks), single-writer — hence one volume per adapter today.
- Deployment cost per handle today: one stack service, one container, one state volume, and every
  redeploy recreates **all** services in the stack (observed 2026-12-31 on stack 16: adding
  `telegram-ashley` restarted serve, the Bubbles adapter and the companion for a few seconds).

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
owner's agents with the global ones (`src/airlie/chat/api.py:705-706` and `:1189` via
`agents.names(owner)` and `chat/mentions.py`), and Telegram exposes the same API as `/agents` and
`/agent new <name>` (`src/airlie/serve/telegram/handler.py:429`, `:574-599`).

What is **not** true today: that a companion persona is "just an agent plus memory." A companion is
defined by its persistence and its single voice across interfaces. Today the memory is keyed per
owner and shared by whatever personas that owner uses, the voice is an unnamed side effect of a role
or an agent's instructions, and interface bindings live in `identities` per owner rather than per
companion. The kind needs a name and an entity.

---

## Feature A — shared-handle adapter: one container, N handles

**Why:** N handles = N containers + N volumes + N stack services + a full-stack blip per redeploy.
The ceiling should be process resources (N in-flight long-polls are trivial), not orchestration.

**Design:**

- Config: `telegram.handles` — a list of `{name, bot_token_env | bot_token}` entries; the existing
  single-token form stays as a shorthand that expands to a one-entry list, so today's configs load
  unchanged.
- Runtime: one asyncio poll task per handle (`poll_updates` is already per-bot and already backs off
  and retries per poll); each update is dispatched as its own task today, so a dispatch error is
  contained per update. Add per-handle supervision so a handle whose polls keep failing backs off
  without touching the others, and log which handle a failure belongs to.
- State: one SQLite per adapter process, keyed by handle — credentials, chat map, locks and turn state
  gain a `handle` column (or a per-handle table). Same process stays the single writer, so the
  single-writer invariant holds; the per-adapter volume stays, one volume for all handles.
- Provisioning: the `telegram.users` map moves under each handle entry (a person is provisioned per
  handle); a top-level map stays as the fallback for configs that have not moved.
- Stop semantics unchanged: a stop abandons the poll in flight and the container ends inside its stop
  grace; unacknowledged updates come again on the next start (`polling.py` docstring).
- **Migration (Mable):** add her handle to the shared adapter, move her `telegram.sqlite` rows into
  the keyed store, retire `airlie-telegram-ashley`'s container, volume and stack service. Existing
  linked users keep their credential if the move is a row copy; a re-link is the fallback and is one
  `/link` away.

**Acceptance criteria:**

- [ ] Given two handles configured, When either handle receives a message, Then the update dispatches as
      the provisioned person and the other handle's poll task is unaffected.
- [ ] Given handle A's token revoked or its network failing, Then handle A's poll backs off and retries
      while handle B keeps polling and dispatching.
- [ ] Given two handles provisioned for the same Telegram account, Then each handle answers as the same
      airlie person with its own credential and chat map (no cross-handle state leakage).
- [ ] Given a config with the legacy single-token `telegram:` block, Then it loads as a one-handle list
      with no behaviour change.
- [ ] Given the Mable migration, Then no linked user needs to re-link, and `airlie-telegram-ashley`'s
      container, volume and stack service are gone.
- [ ] The stack defines one telegram service for all handles; a redeploy restarts each handle's poll
      tasks together and unacknowledged updates are redelivered.

**Out of scope (v1):** webhook mode per handle; per-handle rate limits; hot-adding a handle without a
restart.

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
- **Global agents:** operator CRUD in v1 — a store-backed global scope (the agents store's shape with
  `scope='global'`, admin-owned). The shipped persona entries **migrate into it and leave the config
  block** (seeded once per install; future shipped personas seed on upgrade). Merge-with-read-only-
  defaults is rejected: two homes for one concept is exactly the rot this initiative removes. Admin
  surface: API routes plus an admin section on the Agents screen; changes take effect without a
  restart.
- **Local agents:** the agents store gains a grants mechanism: a `groups` entity and a `grants` table
  (agent_id, group_id). Enumeration becomes global ∪ owned ∪ granted-to-my-groups; revocation is
  immediate and 404s for removed members exactly as it does today for strangers. The creator of a
  grantable agent administers its grants — that is what *local* means — and the operator administers
  everything through the admin surface, as with all globals.
- **Companion persona:** one per person, enforced `unique (owner)`. The entity carries the single
  persona inline (voice/prompt + optional base role) — no separate agent reference, because the
  companion *is* the voice — plus **interface bindings** (web chat and Telegram handles at v1; voice
  calls and phone notifications when those channels exist). `identities` already resolves any
  interface to an owner; bindings decide which interface the companion answers on, and a bound
  interface answers as the owner's companion by default, no `@` needed.
- Memory needs no re-keying: `memory`/`knowledge` stay keyed `(owner, …)` because a person has one
  companion and its memory is the owner's — "a personal assistant that actually knows everything
  about you" is one self per person, and the companion references it.
- **Skills** (capability layer): a creator-scoped skill store as **SQLite rows on the agents
  template** — not per-owner directories, which would add filesystem permissions and cleanup for no
  gain — merged with the global directories by the `skill` tool; it applies to all three kinds.
- Enumeration surfaces to keep in sync: `chat/mentions.py` + `chat/api.py:705,1189` (composer menu and
  `@` resolution), `/v1/agents`, the Telegram `/agents` + `/agent` commands, the Agents screen (today
  it merges configured + stored, `AgentsScreen.vue:52-68`; it gains kind labels), and the skill
  tool's enumeration.

**Acceptance criteria:**

- [ ] Given Ashley creates a local agent or a companion named `payroll`, When Noah lists, `@`-completes
      or requests it, Then it is absent / 404, never visible or runnable.
- [ ] Given the operator creates a global agent `shipping` through the admin surface, When any
      person's composer opens, Then it is offered without a restart; shipped config roles stay listed
      read-only.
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
      entity's detail is unreachable for other owners by id as well as by name.

**Out of scope (v1):** sharing or linking a creator entity to another person (including team-scoped
locals); operator-private globals; voice-call and phone-notification channels; a skill registry or
remote install; renaming entities (the name is the address).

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

- **Names stay wiring.** `summarizer`, `judge`, `hypothesizer`, `aggregator`, `chief`, `supervisor`,
  `image_router`, `image_prompter*` are referenced by literal in code (`engine_for_role`,
  `cfg.roles[SEAT]`, `teams.role`, `story.specs.product_role`, `studio.review.roles`, squads, image
  workflows). They never become store entities; deleting one still breaks a topology, by design.
- **Bindings become install data.** An **install-scoped settings store** (no owner column — the CLI
  and bench paths resolve it with no owner context) holds role-name → model, seeded once from the
  config defaults on a release's first run. Lookups resolve the store first and fall back to the
  config default, so a shipped install behaves as today until someone edits. Its home is a table in
  serve's state SQLite: install-global rather than per-owner, so it follows the store split
  (operational state in SQLite, durable per-owner state in companion Postgres), and writes go
  through serve's admin API only — a Postgres home would drag a DSN into every CLI and bench path
  for no gain.
- **One GUI surface for every binding.** An admin settings section lists every machinery binding; the
  operator changes the volatile ones as the catalog moves, with effect on the next turn and no
  restart. Voice, image and video-generation models, a classifier model and the few other internal
  pins are the same mechanism — bindings nobody edits. Volatility is a property of usage, not a
  classification in the system.
- **Sampling leaves the config block.** Temperature, thinking budgets and friends become optional
  per-request parameters with defaults; the config fields stop being load-bearing and are dropped
  outright in the same migration — not kept as a one-release override (decided 2027-01-01).
- **The `chat` fork dissolves.** Its voice half becomes the owner's companion (Feature B); its
  sampling-profile half becomes request-time defaults. `chat` leaves the config block like the rest.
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
- [ ] Given the config block after migration, Then no persona entry remains and no sampling field is
      load-bearing.

**Out of scope (v1):** per-owner machinery bindings; hot-adding a binding name (names ship with
code); per-engine sampling profiles.

**Risk:** two sources of truth (config default vs store value) drift confusingly. Mitigation: config
is the seed, the store is the live value, and the admin screen shows both plus which one won.

**Sizing:** M (3–5 days): install-scoped store + seeding + lookup seam + admin surface + sampling
removal.

---

## Rollout

Suggested order: **B's naming/labels half first** (the vocabulary the rest of this doc and the UI
use), then **C** (it retires the old config concept and builds the admin surface the GUI controls
live in), then **A** (ops win, and it is what makes per-person handles cheap), then **B's companion
entity and skill store**. Mable's migration is A's last step and should land after A's acceptance
criteria pass.

## Open questions

Resolved in the designs above: local agents are grantable to groups and their creator administers the
grants; one companion per person with one persona and the owner's memory; operator CRUD for global
agents in v1 with personas migrated out of config; a bound interface answers as the owner's companion
without an `@`; skills are store rows, not directories; machinery names stay wiring while bindings
become install-scoped, GUI-editable data; sampling fields are dropped outright in the migration, not
kept as a one-release override.

Still open: none.