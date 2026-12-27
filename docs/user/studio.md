# Using the Studio

The Studio is Airlie's web interface. It runs at `http://127.0.0.1:8090` (or whatever port you chose).

## Signing in

### First time

Create an admin invite link:

```bash
task auth:admin
```

This prints a URL. Open it in your browser to create your account with a passkey.

### Invite others

```bash
task auth:invite
```

This prints an invite link. Send it to the person you want to invite.

### Sign-in methods

- **Passkey** — Default. Works with Touch ID, Face ID, or a security key.
- **Email and password** — Optional. See [`docs/integrations/sign-in.md`](../integrations/sign-in.md).
- **OIDC (SSO)** — Optional. See [`docs/integrations/oidc-sign-in.md`](../integrations/oidc-sign-in.md).

### Session length

A sign-in lasts `auth.session_days` (30 by default) idle. Each visit past half of that renews it, so a phone you use stays signed in.

## The tabs

The Studio has six main tabs:

### Chat

Ask questions, run commands, and address agents.

#### What you can do

- **Ask a question** — Type anything and press Enter
- **Type `/` for commands** — See the command palette
- **Address an agent** — Type `@role-name` to ask that role
- **Upload files** — Attach files and ask about them
- **Pick a model** — Use the model dropdown in the composer

#### Commands

Type `/` to see available commands. Examples:

- `/review` — Review local changes or a file
- `/help` — Show help

#### Plain chat vs repository chat

- **Plain chat** — No repository. Readonly tools: `web_search`, `web_fetch`, `skill`, `todo`, `offer_repository`, `review`
- **Repository chat** — Full write access: file reads, file writes, shell, test runs

To review local changes or a file, you need a repository chat. A GitHub pull-request URL may be reviewed from a plain chat when GitHub is reachable.

#### The @ agent menu

Type `@` to see the agents you can address. These come from `chat.agents` in your config.

When you address an agent:
1. The role is added to the chat model's prompt as a roster
2. The model routes the question to that agent through the `task` tool (reachable in every chat, named agent or not)
3. The agent answers on its own prompt, sampling, and model

Example:

```
@architect Can you refactor the login function to use async/await?
```

#### The model dropdown

Pick a model for this thread. The dropdown shows every model an engine serves and that is allowed in airlie.

Allowed models are set in Admin → Models table (admins only).

#### Superpowers skills

The session prompt carries the [superpowers](https://github.com/obra/superpowers) bootstrap. Type `skill` to load any of its skills on demand.

Examples: `brainstorming`, `writing-plans`, `debugging`.

Superpowers are vendored at 7.0.0 in `vendor/superpowers/`.

#### Threads

Threads live on the server (sqlite, per signed-in person). A reload or another device reads the same conversation.

- **New thread** — Click the + button
- **Switch threads** — Click a thread in the sidebar
- **Delete a thread** — Hover over a thread and click the trash icon
- **Stop a running turn** — Click the stop button (saves the partial reply as `interrupted`)

### Board

The board is a Kanban-style task tracker: initiative → epic → story → subtask.

#### Columns

Cards move through:

- **To do** — Not started
- **Approved** — Ready to run, waiting for a slot
- **Doing** — In flight
- **Review** — Success, waiting for human review
- **Blocked** — Failed or missing a workflow label
- **Done** — Complete

#### Creating a card

1. Click **Create**
2. Pick a type: initiative, epic, story, or subtask
3. Fill in the title and description
4. Click **Create**

#### Running a workflow from the board

1. Create a card
2. Add a `workflow:<name>` label for a configured workflow
3. Move the card to **Approved**
4. Airlie starts the workflow automatically

At most `runs.max_concurrent` (default 2) board runs go at once. Extra Approved cards wait in order.

#### Card details

Click a card to see:

- **Acceptance criteria** — What "done" looks like
- **Workflow status** — Which layer ran, what happened
- **Comments** — Agent comments and human notes

#### The hierarchy

- **Initiative** — A big goal or project
- **Epic** — A chunk of work within an initiative
- **Story** — A user-facing feature or fix
- **Subtask** — A piece of a story

You can create sub-stories under a story, and subtasks under a substory.

### Workflows

See what the line is building right now.

#### What you see

- **Running progress** — Stories in flight, their stages
- **Stories by stage** — How many stories are in each stage
- **One workflow** — The pipeline from intake through the layers

#### Drilling into a workflow

Click a workflow to see:

- **Pipeline stages** — What stages it went through
- **The architect's build input and output** — What was given and what was produced
- **Routing decisions** — Which roles were assigned to which subtasks

### Agents

Squads: a leader and the agents it hands work to.

#### What is a squad?

A squad is per person, like a chat, and lives in `squads.sqlite`.

- **Leader** — The agent that coordinates the work
- **Members** — The agents the leader hands work to
- **Task list** — The work items the squad works on

#### How a squad run works

A run is **per turn**:

1. Every member takes the next task that is unowned, unblocked, and pending
2. Works it, marks it done
3. Leaves its report in the others' queues
4. A member with nothing claimable and nothing waiting is finished

There is no resident agent and no daemon. A member is started for the work it has and returns, the way the `task` tool does.

#### Creating a squad

```bash
# From the API
curl -X POST http://127.0.0.1:8090/v1/squads \
  -H "Content-Type: application/json" \
  -d '{"name": "my-squad", "leader": "chief", "description": "What this squad does"}'

# Add a member
curl -X POST http://127.0.0.1:8090/v1/squads/my-squad/members \
  -d '{"role": "architect"}'

# Add a task
curl -X POST http://127.0.0.1:8090/v1/squads/my-squad/tasks \
  -d '{"subject": "Fix the login bug", "description": "Details here"}'

# Run the squad for one turn
curl -X POST http://127.0.0.1:8090/v1/squads/my-squad/run
```

#### Squad routes

| Route | What it does |
| --- | --- |
| `GET /v1/squads` | The person's squads, each with its members and task list |
| `POST /v1/squads` | Makes one; `{name, leader, description}` |
| `GET` / `DELETE /v1/squads/{name}` | Reads or removes one |
| `POST /v1/squads/{name}/members` | Puts a role on the squad |
| `POST /v1/squads/{name}/tasks` | Adds a task; `{subject, description, active_form}` |
| `PATCH /v1/squads/{name}/tasks/{id}` | Changes a task: `status`, `assignee`, `blocked_by` |
| `POST /v1/squads/{name}/run` | Works it for one turn and reports what each member did |

### Metrics

Where to look when something feels off.

#### What you see

- **Generation speed** — tok/s for each role
- **Prefill speed** — How fast the engine processes prompts
- **Stories in flight** — How many workflows are running
- **Fix rounds per layer** — How often code needs fixing

#### Why it matters

If something is slow or failing:
- Check the metrics to see if a role is bottlenecking
- Look at fix rounds to see if review is catching issues
- Compare generation speeds across roles

### Admin

Who can sign in, their role, passkeys and Tailscale login, and an Engines table.

#### People

- **List people** — See who has accounts
- **Invite people** — Create invite links
- **Revoke access** — Remove someone's account

#### Roles

- **Admin** — Full access to everything
- **User** — Normal access

#### Engines

Each engine's state:
- `stopped` — Not running
- `downloading` — Pulling the model
- `starting` — Booting up
- `ready` — Serving requests
- `waiting` — Queued for a slot
- `stopping` — Shutting down
- `failed` — Error

You can see who holds it and why a caller is waiting.

#### Models

The Models table has an **Allowed in airlie** toggle per upstream id (sqlite, on by default; admins only).

A model that is allowed shows up in Chat, in the workflow model pickers, and in the `task serve` model catalog. One that is not is hidden from all three and refused with a 400 even if the upstream still serves it.

## Keyboard shortcuts

- **`/`** — Show command palette (in chat)
- **`@`** — Show agent menu (in chat)
- **`Enter`** — Send message (in chat)
- **`Shift+Enter`** — New line (in chat)

## The phone app

Airlie is an installable web app (PWA).

### Installing on iPhone

1. Open the Studio's tailnet URL in Safari
2. Tap Share
3. Tap **Add to Home Screen**
4. It opens full-screen with the dark status bar

### Installing on Android

1. Open the Studio in Chrome
2. Tap the menu (three dots)
3. Tap **Add to Home screen**

### Offline mode

With the Studio unreachable, the app opens its cached shell, or says it can't reach the Studio. The API and live feed are never cached.

### Updates

When a new version is ready, the app offers a Reload.

## Notifications

Notifications (Web Push) need a contact for the push services.

### Setup

Add to `airlie.local.yaml`:

```yaml
notifications:
  contact: "mailto:you@example.com"   # or https://your.host
```

Restart `task serve`. `task doctor` reports `notifications` as `push on` once it is set.

### Enabling on your phone

1. Open the installed app
2. Open the account menu
3. Choose **Notifications**
4. Tap **Turn on notifications** and allow the prompt

iOS asks only in the installed app.

### What you get notified about

Today the Studio sends a push when:
- A story, epic, or initiative is blocked
- A story is published for review
- Mockups are ready to pick
- You send a test

Coming soon:
- Chat reply
- Model or VM ready
- Something needing your OK

### Notification kinds

Tick the kinds you want. `notifications.default_kinds` sets what is on until you choose.

---

**Next**: Learn about [core concepts](concepts.md) or explore [integrations](README.md#integrations).