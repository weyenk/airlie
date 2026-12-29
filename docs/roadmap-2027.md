# Airlie 2027 Roadmap

**Status:** Draft — every feature below has been vetted against the current code (read from the tree, not recalled).
**Author:** @airlie-product · December 2026

## How to read this

Each feature is a spec a planner can work from: why it matters, what the user does, and what "done" means —
acceptance criteria that name the exact message, field, value or output the change produces. Features are
grouped into three phases by dependency and risk, not by calendar. A phase ships when its features pass the
test gate; phases may overlap if they touch different code.

---

## Phase 1 — Core experience (ship first)

### 1.1 Proactive Chat Compression

**Current state (verified):** `src/airlie/chat/turn.py` has reactive compression — it catches a context-overflow
`EngineError`, calls `_compact_messages(messages, keep=COMPACT_KEEP=20)`, drops the oldest whole exchanges, inserts
a `context-compacted` steering note, and retries once. The note is `prompts/steering/context-compacted.md`.
There is no proactive summarization, no user-visible compaction state, and no way to inspect or undo what was dropped.

**Why:** A long conversation that hits overflow loses its early context silently. The user never sees what was
dropped, can't ask for it back, and the model's `context-compacted` note is the only signal — it's invisible in
the UI. Qwen Code's compression (V0.0.11) is proactive; airlie's is a last-resort retry.

**User flow:**
1. The user has a long chat thread (20+ exchanges).
2. Before the next turn, the thread's token count exceeds a configurable threshold (default: 80% of the model's
   `max_context`).
3. The system proactively summarizes the oldest exchanges into a structured summary block (key decisions, facts,
   open threads) and replaces them with that summary.
4. The UI shows a collapsible "N earlier exchanges summarized" banner at the top of the thread.
5. The user can expand the banner to read the summary, or click "Show original" to see the dropped exchanges
   (read-only, from the stored thread — the model still sees the summary).
6. The user can toggle "Don't compress this thread" to disable proactive compression for it.

**Acceptance criteria:**
- [ ] Given a thread whose history exceeds `chat.compression.threshold_pct` (default 80) of the model's
  `max_context`, When the user sends a new message, Then the oldest exchanges are replaced by a summary block
  *before* the engine call, and the engine receives the summary + the kept tail (never the full dropped history).
- [ ] Given a compressed thread, When the user scrolls to the top, Then a banner reads "N earlier exchanges
  summarized — expand to read" where N is the count of dropped exchanges.
- [ ] Given the banner, When the user clicks expand, Then the summary block is visible (key facts, decisions,
  open questions — not raw text).
- [ ] Given the banner, When the user clicks "Show original", Then the stored (uncompressed) exchanges are
  shown read-only in a modal; the model still sees only the summary on the next turn.
- [ ] Given `chat.compression.enabled: false` in config or a per-thread `compress: false` flag, Then no
  proactive compression fires; the reactive overflow retry still works as today.
- [ ] Given a thread with fewer exchanges than the threshold, Then no compression fires and the banner is absent.
- [ ] The summary block is stored on the thread (sqlite) so a reload shows the same state.

**Out of scope:** Lossy semantic compression that changes meaning; cross-thread summarization; user-editable
summaries (v1 is read-only).

**Risk:** The summary model may hallucinate facts. Mitigate by keeping the summary factual (extract key-value
pairs, not prose) and always keeping the original stored.

**Sizing:** S (2–4 days). The reactive path already exists; this adds a threshold check, a summarization call,
and a UI banner.

---

### 1.2 User-Controlled Personal Memory

**Current state (verified):** `SharedMemoryBank` is team/run-scoped (LTS path). There is no personal memory —
no per-user fact store, no edit/delete controls, no provenance. The Qwen audit's competitive scan (OpenClaw
`MEMORY.md`/`USER.md`, Open WebUI scoped memory, AnythingLLM Observer/Reflector) shows this is the #1 pattern
in personal-agent products.

**Why:** A personal assistant that forgets everything between sessions is not a personal assistant. The user
wants airlie to remember their preferences, project context, and recurring facts — and to let them inspect and
correct what it remembered.

**User flow:**
1. During any chat, the user says "Remember that my staging URL is https://staging.example.com".
2. The model (or a background extraction pass) stores this as a typed memory entry with provenance: source
  thread, timestamp, the exact user message it came from.
3. The user opens the Memory panel (new tab or a slide-out from the chat composer) and sees all entries,
  grouped by type (fact, preference, project, reference).
4. The user can edit an entry's text, delete it, or change its type.
5. On the next turn, relevant memories are injected into the system prompt under `[User Memory]`, ranked by
  relevance to the current message.
6. Memories are per-user, not per-thread. A user on two devices sees the same memories.

**Acceptance criteria:**
- [ ] Given a user says "Remember X" in chat, When the turn finishes, Then a memory entry exists with
  `text: X`, `type: fact` (or inferred type), `source_thread: <thread id>`, `source_message: <message id>`,
  `created_at: <timestamp>`.
- [ ] Given the Memory panel, When the user opens it, Then all their entries are listed with text, type, and
  source (clickable link to the source thread).
- [ ] Given an entry, When the user edits its text, Then the edit is saved and the next turn's prompt uses the
  edited text, not the original.
- [ ] Given an entry, When the user deletes it, Then it is gone from the panel and from future prompts.
- [ ] Given a new turn, When memories are injected, Then the system prompt includes a `[User Memory]` section
  with entries ranked by relevance (BM25 or embedding similarity against the user's message).
- [ ] Given `chat.memory.enabled: false`, Then no memories are injected and the Memory panel shows a
  "memory is disabled" message.
- [ ] Memory entries survive server restart (sqlite).

**Out of scope:** Automatic background extraction without user trigger (v2); cross-user memory sharing;
embedding-based search (v1 uses BM25).

**Risk:** Prompt injection — a malicious message could try to plant a false memory. Mitigate by requiring an
explicit user trigger ("Remember ...") for v1, and showing provenance so the user can catch bad entries.

**Sizing:** M (5–8 days). New sqlite table, new panel, memory injection in the turn, edit/delete UI.

---

### 1.3 User-Enabled MCP Client

**Current state (verified):** `MCPServerSpec` exists at `src/airlie/config/schema.py:632` with `command`,
`args`, `env`, `enabled` fields. The root config has `mcp: dict[str, MCPServerSpec]` at line 1456. But there
is no runtime consumer — `src/airlie/serve/mcp_server.py` exposes airlie *to* MCP clients (OpenCode, Claude
Code), it does not connect airlie *to* external MCP servers. The config is dead code today.

**Why:** MCP is the protocol that lets an agent use tools from any server. Airlie already speaks it as a
server; speaking it as a client is what makes airlie extensible without writing airlie code. Every competitor
(OpenClaw, Open WebUI, LibreChat, LobeHub) supports user-configurable MCP.

**User flow:**
1. The user goes to Admin → MCP Servers (or a new "Integrations" tab).
2. They add a server: name, command, args, env vars. The server is disabled by default.
3. They enable it. Airlie starts the process, performs the MCP handshake, and lists the tools it offers.
4. In a chat, the user (or the model) can invoke those tools alongside airlie's builtins.
5. Tools from MCP servers are shown with their server name as a prefix (e.g., `github:create_issue`).
6. The user can disable a server from the same panel; its tools disappear from the next turn.

**Acceptance criteria:**
- [ ] Given an enabled MCP server in config, When a chat turn runs, Then the server's tools are available to
  the model alongside airlie's builtins, prefixed with the server name.
- [ ] Given a disabled MCP server, When a chat turn runs, Then its tools are not in the model's tool list.
- [ ] Given an MCP server that fails to start (command not found, crash), Then the turn proceeds without its
  tools and a warning is logged (the turn does not fail).
- [ ] Given the Admin MCP panel, When the user adds a server with `command: "npx"`, `args: ["-y", "@modelcontextprotocol/server-github"]`, Then the server appears in the list with its tools.
- [ ] Given env vars with secrets, Then they are stored in `airlie.local.yaml` or the environment, never in
  committed config (same rule as engine API keys).
- [ ] Given `mcp.enabled: false` globally, Then no MCP servers are started and the panel shows "MCP is
  disabled."

**Out of scope:** Per-chat tool grants (v2); tool approval prompts for MCP tools (v2 — reuse the existing
`ask_first` / `NeedsApproval` path); streaming tool results from MCP servers (v1 waits for completion).

**Risk:** A malicious MCP server could exfiltrate data or produce harmful tool outputs. Mitigate by running
servers as subprocesses (same trust boundary as any CLI tool), requiring explicit enable, and logging all
tool calls.

**Sizing:** M (5–8 days). MCP client runtime (stdio transport), tool registration in the turn, Admin panel.

---

## Phase 2 — Extensibility and knowledge

### 2.1 Proper Extension System

**Current state (verified):** `src/airlie/skills/library.py` loads Markdown skills with `summary:` frontmatter.
`SkillTool` (`src/airlie/chat/tools.py:69`) reads skill text and sibling files. `SuperpowersLibrary`
(`src/airlie/chat/superpowers.py`) loads the vendored superpowers tree with manifest verification. There is
no install/enable/disable lifecycle, no versioning, no dynamic loading, no scoped permissions.

**Why:** Qwen Code's extension system (V0.8.0) lets users install plugins with slash commands, manage them,
and scope their permissions. Airlie's skills are powerful but static — you edit Markdown files and restart.
A lifecycle turns "skills" into a platform.

**Design decision:** The extension system should share the permission/approval model with MCP (1.3). An
extension is a bundle that can contain: skills (Markdown), MCP servers (subprocess configs), and prompt
overrides (rules/steering). One install command, one enable/disable toggle, one permission prompt.

**User flow:**
1. The user runs `task extensions:install <url-or-path>` or uses the Admin → Extensions panel.
2. The extension is fetched, validated (manifest check), and stored in `~/.local/state/airlie/extensions/<name>/`.
3. It appears in the Extensions panel with: name, version, enabled toggle, what it provides (skills, MCP
  servers, prompts), and an uninstall button.
4. When enabled, its skills appear in the chat's skill list, its MCP servers start, and its prompt
  overrides are loaded.
5. When disabled, everything it provided is removed from the next turn.
6. The user can update an extension (re-fetch) or uninstall it (remove files, stop its servers).

**Acceptance criteria:**
- [ ] Given a valid extension manifest (`airlie-extension.json` with `name`, `version`, `skills`, `mcp`,
  `prompts`), When installed, Then the extension directory exists and the panel lists it as "installed,
  disabled."
- [ ] Given an installed extension, When the user enables it, Then its skills appear in `GET
  /v1/airlie/chat/options` (or the skill listing in the system prompt), its MCP servers start, and its
  prompt files are loaded.
- [ ] Given an enabled extension, When the user disables it, Then its skills, MCP servers, and prompts are
  removed from the next turn.
- [ ] Given an extension with a broken manifest (missing required field), Then the install is refused with
  an error naming the missing field.
- [ ] Given an installed extension, When the user uninstalls it, Then its directory is removed, its servers
  are stopped, and it no longer appears in the panel.
- [ ] Given `extensions.enabled: false` in config, Then the Extensions panel shows "extensions are disabled"
  and no extension loading occurs.

**Out of scope:** Auto-update from a registry (v2); signed extensions (v2); per-extension sandboxing beyond
MCP's subprocess boundary (v2).

**Risk:** An extension could override prompts in ways that contradict existing rules. Mitigate by running the
existing `test_prompt_contradictions.py` gate against loaded extension prompts.

**Sizing:** L (8–12 days). Manifest schema, install/uninstall lifecycle, enable/disable runtime, Admin panel,
integration with MCP client (1.3) and skill loader.

---

### 2.2 Code Wiki

**Current state (verified):** `docs/wiki/` exists with QA guidelines, ops docs, and a multi-agent architecture
deep dive. There is a bench case (`evals/stories/wiki_oracle.py`) that tests a "Wiki screen" — but no
`Wiki.vue` or wiki route exists in `web/src/`. The code references (`test_js_tests.py`, `story/package.py`,
`story/amigos.py`) are all test fixtures and bench plumbing, not a running feature.

**Why:** Qwen Code lists "Code Wiki" as a research feature. For airlie, a wiki is the natural home for the
knowledge it already generates: role prompts, QA guidelines, run reports, and repository documentation. It
turns `docs/wiki/` from a filesystem tree into a browsable, searchable product surface.

**User flow:**
1. The user opens the Wiki tab (or navigates to `/wiki`).
2. They see a list of pages grouped by topic (QA, Ops, Architecture, Repository docs).
3. They click a page and see rendered Markdown with a sidebar table of contents.
4. They search across all pages; results highlight matching terms.
5. Repository-scoped wikis: when a repository chat is active, the wiki shows pages generated from that
  repository's `docs/` tree, with links back to source files.
6. Pages auto-refresh when the source Markdown changes (git pull or commit).

**Acceptance criteria:**
- [ ] Given the Wiki tab, When the user opens it, Then a list of pages is shown with titles and topics,
  sourced from `docs/wiki/` (and any repository wiki if a repo chat is active).
- [ ] Given a page in the list, When the user clicks it, Then the Markdown is rendered with a table of
  contents sidebar and the page's source path is shown.
- [ ] Given the search bar, When the user types a query, Then matching pages are listed with highlighted
  terms (client-side or server-side search).
- [ ] Given a repository chat with a `docs/` tree, When the wiki is opened, Then repository pages appear
  alongside global wiki pages, grouped separately.
- [ ] Given a source Markdown file that changes on disk, When the user reloads the wiki, Then the updated
  content is shown.
- [ ] Given no wiki pages exist, Then the tab shows "No wiki pages yet" with a link to the docs directory.

**Out of scope:** User-authored wiki pages (v2 — the wiki is read-only from `docs/`); collaborative editing;
version history of wiki pages.

**Risk:** Rendering untrusted Markdown from a repository could be an XSS vector. Mitigate by sanitizing
rendered HTML (same as the chat's Markdown rendering).

**Sizing:** M (5–8 days). Vue route, Markdown renderer (reuse existing), search index, repository integration.

---

## Phase 3 — Growth features (from the competitive scan)

These are listed with enough detail to prioritize but not yet fully specced. Each needs a PM pass before
building.

### 3.1 Proactive Event-Driven Automations

**What:** User-owned cron schedules, webhooks, and standing intents ("every Monday, check the board and
summarize blocked stories"). Airlie already has event-driven board dispatch and Web Push; this adds user-owned
triggers on top.

**Why it's Phase 3:** High risk — needs approval gates, concurrency limits, quiet hours, and delivery outcomes.
The "never use a timer ticker" rule constrains the design. Needs its own spec.

### 3.2 One Messaging Channel Adapter

**What:** A Telegram or Slack/Discord adapter so the user can talk to airlie from their phone's native app.
Start with one channel, not 30.

**Why it's Phase 3:** Credential handling, account linking, and multi-user trust boundaries are the hard parts.
Needs its own spec and a security review.

### 3.3 Guided Onboarding + Security Audit

**What:** A verified setup flow (`task doctor` already checks engines; extend it to check auth, notifications,
and MCP), plus a security audit command that reports open risks (default API key, no OIDC, exposed ports).

**Why it's Phase 3:** Medium risk, high value for self-hosted installs. Can ship alongside Phase 2.

### 3.4 Document/Meeting Multimodal Assistant

**What:** Upload a document or transcript, get a summary, extracted tasks, and action items. The media
protocol and provider scaffold exist (`PROVIDER_ADAPTERS_VERIFICATION_REPORT.md` says actual HTTP calls are
not implemented — mock data only). Start with documents, not raw audio.

**Why it's Phase 3:** The provider layer is not production-ready. Needs the adapter work first.

### 3.5 Shareable Conversations + Granular Privacy

**What:** Share a thread via link with role-based access (view-only, comment). Default private, explicit
sharing, ACL before public links.

**Why it's Phase 3:** Chat threads are owner-only today. Needs auth model work and a security review.

### 3.6 Voice Mode

**What:** Optional STT/TTS adapter for spoken interaction. Treat as an enhancement after memory and automation.

**Why it's Phase 3:** The media scaffold is not a working voice product. Depends on 3.4.

### 3.7 Browser Annotation on a Live Preview (Design Mode)

**What:** Grok Build's design mode, ported to airlie. Studio shows the app the repository chat is working on in a
browser pane beside the thread, with an **Annotate** tool: the person points at what to change — an element, a
region, a run of text — and writes the note on top of it. Each note reaches the agent with the context it needs to
act on it (the element's tag and DOM slice, a cropped screenshot, the page URL and viewport), and the agent edits
the code while the person marks the next thing. Notes batch into one turn instead of one turn per note.

**Current state (verified):** Nothing renders a page inside Studio. `web/src` has no iframe or preview pane — the
preview links that do exist (`screens/chat/panel/ConnectSource.vue`, the PR link in `screens/BuilderScreen.vue`)
open in a new tab. The repository-chat VM protocol (`src/airlie/boxes/protocol.py`: `create` /
`boot(network=…)` / `exec` / `exec_bytes`) has no port forward or HTTP proxy, so a dev server started inside a box
has no address a browser can reach. Visual checking happens outside the product: `task visual`
(`scripts/visual_evidence.py`) exits 1 when a branch's UI change has no agent-browser screenshot or e2e check, and
the review tool tells the reviewer to run those CLIs (`src/airlie/review/tool.py`). So the loop is already
required — it just ends in a PNG on disk that a person has to go and read. The input side is ready:
`src/airlie/serve/uploads.py` scales a picture to `chat.attachments.max_image_px` and sends it to the model as an
image part.

**User flow (shape, not final):** a repository chat with a dev server running in its VM → the person opens Preview,
picks the port, sees the page → clicks Annotate, clicks a button, types "too small, and the label should be
Sentence case", marks one more thing two rows down → sends → one turn carries both annotations, the agent edits
both and says which edit answers which note → the pane reloads on the next save.

**Why it's Phase 3:** three things have to exist first, and none of them does.
- A **preview channel**: a proxied port on the box, scoped to that chat, under the same network-control rules as
  `boot(network=…)`. This is the long pole and is plausibly its own feature.
- **Capture in Studio**: element pick, freehand mark, and a decision about what an annotation carries (selector,
  DOM slice, screenshot crop, viewport size).
- A **trust boundary**: the rendered page is untrusted output and every annotation is untrusted input to the
  model, so notes get wrapped the way squad peer reports are (`wrap_peer_message`, `src/airlie/squads/queue.py`),
  and the pane must not reach serve's session cookie (same-origin would hand it one).

Needs its own spec and a security review before it can be planned. Unlike the rest of Phase 3 it did not come from
the competitive scan: the owner asked for it on 2026-12-24.

**Sizing:** L (8–12 days) once a preview channel exists; the channel is extra on top of that.

### 3.8 Encrypt traffic between the NAS and the inference box

**What:** today the NAS containers reach the Mac Studio's inference endpoint over plain HTTP on the LAN, so
health exports, recalled memory and every stored note's text cross that segment unencrypted. The owner's
decision on 2026-12-28 is to leave it open for now and revisit; the options then are Tailscale (WireGuard
encrypts end to end — the containers would use the Studio's tailnet address, because they cannot resolve
MagicDNS names) or TLS at the Studio with a pinned certificate. A host firewall restricting NAS→Studio to
that one port is worth adding regardless of which is chosen.

**Why it's Phase 3:** transport hardening, not a feature. The companion memory that makes it matter ships in
the 2026-12 work, and the open-LAN risk was accepted knowingly for a home network.

**Sizing:** S (1–2 days) once the choice is made.

---

## Recommended sequence

| Order | Feature | Phase | Sizing | Dependency |
|---|---|---|---|---|
| 1 | Proactive chat compression | 1 | S | None |
| 2 | User-controlled personal memory | 1 | M | None |
| 3 | User-enabled MCP client | 1 | M | None |
| 4 | Extension system | 2 | L | MCP client (3) |
| 5 | Code wiki | 2 | M | None |
| 6 | Automations | 3 | ? | Needs spec |
| 7 | Messaging channel | 3 | ? | Needs spec |
| 8 | Onboarding + security audit | 3 | ? | None |
| 9 | Document assistant | 3 | ? | Provider work |
| 10 | Sharing + privacy | 3 | ? | Auth work |
| 11 | Voice mode | 3 | ? | Depends on 9 |
| 12 | Browser annotation (design mode) | 3 | L | Preview channel (needs its own spec) |

Compression and memory can run in parallel (different code). MCP client unblocks extensions. Wiki is
independent and can start any time. Browser annotation waits on a preview channel for repository-chat VMs; if that
channel is specced and built on its own, the annotation UI can start any time after it.

---

## What this roadmap does not cover

- **In-app feedback dialog** — low value for a self-hosted product; the issue tracker is the feedback channel.
- **Chat export** — `task board:export` exists; chat export is a nice-to-have, not a roadmap driver.
- **LSP integration** — airlie's VM-isolated model makes LSP integration complex; defer until there's a clear
  user need.
- **Competitive mode / Pulse / Home Spotlight** — Qwen research features with no airlie equivalent and no
  user demand signal yet.

---

## Open questions for the owner

1. **Compression threshold:** Is 80% of `max_context` the right default, or should it be configurable per model?
2. **Memory extraction:** Should v1 require an explicit "Remember ..." trigger, or should it auto-extract from
   every message (with user review)?
3. **MCP trust model:** Should MCP servers run as the serve user (same as today) or in a restricted sandbox?
4. **Extension registry:** Is there a desired registry URL, or is it install-from-URL only?
5. **Wiki scope:** Should the wiki include generated run reports, or only hand-written `docs/wiki/` content?
6. **Phase 3 priorities:** Which of the seven Phase 3 features matters most to you? I'll spec the top one next.
7. **Preview channel for browser annotation:** should the Preview pane reach a proxied port on the repository-chat
   VM (real, live, needs the network work), or should airlie drive a headless browser in the VM and show its
   screenshots (no new network path, but annotations land on a picture rather than the running page)? The choice
   sets 3.7's cost more than the annotation UI does.