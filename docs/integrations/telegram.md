# Telegram over airlie

A Telegram account talks to **one airlie person's** chat, agents and squads. The adapter is its own
process (`task telegram`) beside `task serve`; it never hosts a model and never holds the shared admin
key.

```
Telegram app ──► api.telegram.org ──getUpdates──► task telegram ──Bearer (per person)──► task serve
                                                        │
                                                        └── SQLite state (0600)
```

## Why it polls instead of taking a webhook

The adapter makes the connection **outbound**. Telegram answers `getUpdates`; nothing listens on this
machine, so a server behind a NAT or a firewall needs no public URL, no tunnel and no inbound rule.
Exposing airlie to make a bot work would widen the install's risk for no benefit, so the webhook is
opt-in and only for a deployment that already has a public HTTPS origin.

| | Polling (default) | Webhook (opt-in) |
| --- | --- | --- |
| Trigger | `telegram.public_url` **unset** | `telegram.public_url` set |
| Connection | Adapter → api.telegram.org | Telegram → your HTTPS origin |
| Listener | None | `POST /v1/telegram/webhook` on `telegram.host:port` |
| Public surface | None | Your origin, plus `telegram.webhook_secret` |
| Restart | Resumes from the last acknowledged update | Telegram retries as usual |

## Setup

### 1. Secrets

Both live in `~/.config/airlie/telegram.env` (`chmod 600`), the same shape as the Job Bus bridge's
`bridge.env`. The process environment wins over the file.

```sh
install -m 600 /dev/null ~/.config/airlie/telegram.env
cat >> ~/.config/airlie/telegram.env <<'EOF'
AIRLIE_TELEGRAM_BOT_TOKEN=123456:ABC...
AIRLIE_TELEGRAM_WEBHOOK_SECRET=<only for the webhook transport>
EOF
chmod 600 ~/.config/airlie/telegram.env
```

The bot token comes from [@BotFather](https://t.me/BotFather). The webhook secret is only read when
`telegram.public_url` is set; polling needs no secret beyond the token.

### 2. Provision the people who may use it

One row per Telegram account, mapping it to the airlie person it may act as. Find a Telegram user id
by having them message the bot and reading `getUpdates`, or from any client that shows it.

```yaml
# airlie.local.yaml
telegram:
  enabled: true
  serve_url: "http://127.0.0.1:8090"
  state_file: "~/.local/state/airlie/telegram.sqlite"
  users:
    - telegram_user_id: "123456789"
      airlie_user_id: "<the person's id from `airlie auth users`>"
```

An account that is not listed is told it is not provisioned and goes no further. The map gates the
**first** link only: when `companion.enabled: true`, a successful `/link` records the identity in
the companion store (`identities`, `channel="telegram"`), and from then on the store answers who
the account acts as — so the row can be removed from `telegram.users` without breaking re-links.
The 0600 SQLite file still holds the per-user credential, turns, approvals and chat rows; only
identity (and memory) lives in Postgres. `/unlink` removes the identity row too.

The same store carries the memory surface: a linked person's plain-chat turns — Telegram DMs
included, they run through serve's chat — are digested into their durable knowledge after each
turn, and the chat's `recall`/`remember` tools read and write it. See
[`companion-memory.md`](companion-memory.md).

### 3. Link the account to its person

A signed-in person mints their own one-time code in Settings, under Integrations (Link Telegram), or an operator
mints one. The person spends it in Telegram. The code is single-use and expires in 24 hours.

```sh
airlie auth users                                  # find the person's id
curl -sX POST http://127.0.0.1:8090/v1/auth/telegram/links \
  -H "Authorization: Bearer $AIRLIE_SERVE_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"user_id":"<the person''s id>"}'             # {"code":"...","expires_in_hours":24,...}
```

Then, in the Telegram chat with your bot:

```
/link <code>
```

The adapter exchanges the code for a **per-user bearer credential** and keeps it in its own SQLite
file. The auth database keeps only its SHA-256 digest; the raw credential exists in exactly one place,
the adapter's `0600` state file. Every later call carries that credential, so the person's agents,
squads and chats are their own — never the admin's.

### 4. Run it

```sh
task telegram            # polls; no listener
```

Stop with Ctrl-C. A restart resumes from the last acknowledged update, so nothing is replayed.

### 5. AI-agent features

Each feature is its own switch; the block below shows the defaults. BotFather-side modes (guest mode,
`/setinline`, secretary mode, topic mode, bot management) are prerequisites for the ones that need them:
the adapter only answers what Telegram actually delivers.

```yaml
telegram:
  topics:
    enabled: true            # one airlie thread per forum topic of a shared chat
  rich:
    enabled: true            # the final copy as a rich message, plain fallback on refusal
  guest:
    enabled: true            # answer guest messages
  inline:
    enabled: true            # answer inline queries
  bot2bot:
    enabled: true            # act on messages from other bots…
    allowed_bots: []         # …only these usernames; empty means no bot sender is ever acted on
    max_replies_per_hour: 60
    max_depth: 4
    depth_idle_s: 600.0      # a chain left quiet this long starts over
  managed:
    enabled: true            # managed-bot lifecycle, and the managed bot answering its owner
  business:
    enabled: false           # business connections and rights-enforced messaging
    auto_reply: false        # false: the owner approves each drafted reply
    mutation_actions: []     # e.g. ["delete"]; empty allows no mutation at all
  miniapp:
    enabled: false           # serves the Mini App page on the webhook transport
    url: ""                  # its HTTPS origin
```

## What the bot answers

| Message | Does |
| --- | --- |
| `/help`, `/start` | The command list |
| `/me` | Who this account acts as |
| `/link <code>` | Bind to an airlie person |
| `/unlink` | Revoke this account's credential (asks first) |
| `/agents`, `/agent <name>` | List agents; chat with one as `@name` |
| `/agent new <name>` | Create an agent |
| `/squads`, `/squad <name>` | List squads; run one with your next message |
| `/squad new <name> <leader>` | Create a squad |
| `/squad members <name>` | Its members and tasks |
| `/squad run <name> <brief>` | One run now |
| `/squad delete <name>` | Delete it (asks first) |
| `/topic` | This chat's forum topics; `new <name>` / `rename <id> <name>` manage them |
| `/managedbot` | The bot this adapter manages for you: list, `rotate`, `access on\|off`, `send … yes` |
| `/business rights` | The business connections and rights this bot was granted |
| `/miniapp menu` | Point the chat menu button at the configured Mini App |
| `/chat` | Back to plain chat |
| `/model [name]` | The models this chat can use; `name` sets one — checked against the offered models and stored at its exact id, so a case-misspelled name cannot pin the chat to a refusal |
| `/repos`, `/repo <owner/name>` | List repositories; choose one — the name is checked as `owner/name` before it is stored, so a bare name cannot pin the chat to a refusal |
| `/where`, `/where <name>` | List places a repository chat may run; choose one |
| a photo, voice note or document | Rides along as an attachment |

A destructive action (unlink, squad delete) waits for a second tap. A tool that needs approval asks
with **Approve** / **Deny** buttons and names the tool, the exact command, the repository and the
machine; answering resumes the turn with the person's own credential. If the resumed turn asks
again, the bot asks again. A push or a pull request from a Mac is different: Telegram sends the
link to the approval page, and a tap cannot stand in for the passkey. If that page cannot be
opened, the push waits at the Mac.

A repository task reports that it started, paused, needs approval, or finished. Telegram does not
receive the command output or the file contents. The same chat is the one the web app lists. A
pick serve refuses with a 4xx (a repository it cannot open, a squad that no longer exists) is said
to the person and cleared: the chat goes back to plain chat rather than meeting the same refusal on
every message. A 5xx keeps the pick, since that refusal is serve's to retry.

A person links, chooses a repository and answers approvals only in a private chat with the bot. In a
group those commands and buttons are refused, and a tool that needs approval there says so without
naming the command. A repository task has no streamed preview, because a preview would show its output.
Choosing another repository or place, or `/chat`, leaves the repository chat; the next message starts
a new one.

## What a group hears

A group is a room where people talk to each other, so a group message is answered only when it is aimed
at the bot: an **@mention** of its username, or a **reply to one of its own messages**. The mention is
taken out of the text before the turn runs, so `@airlie_bot what's for dinner` asks about dinner.
Everything else is dropped **in silence** — a refusal would itself be a reply into the conversation.
`group_address` in `handler.py` is the whole rule.

These still get through with no address, because a route of their own already decides for each: a
**command** (`/help`, `/agents`, …), a **callback tap**, a forum **topic service message**, and a
message from an **allowed peer bot** (bot-to-bot links itself where it speaks). Guest and inline
answers are separate paths and are untouched by this. A message that only names the bot, carrying no
words and no photo, voice note or document, is not a question and gets no answer.

This is the adapter's own rule, applied to whatever Telegram delivers. BotFather's privacy mode is a
separate filter applied before delivery, so the two compose rather than compete: with it on, Telegram
withholds most group messages and the adapter's rule rarely matters; with it off — or with the bot an
admin of the group — the adapter's rule is the only thing keeping it out of the conversation. A group
whose `getMe` username cannot be read is answered with nothing at all, since no message can then be
told as addressed to the bot; the warning is in the adapter log.

**The adapter keeps no archive of what it hears.** `telegram.sqlite` holds accounts, the chat→thread
mapping, pending approvals and confirmations, in-flight turn locks, topic rows and the bot-to-bot
guards; the only per-message row is `bot2bot_seen`, which stores a chat id, a message id and a
timestamp and no text. A message the gate drops is written down nowhere, and a message it answers
enters only the airlie thread that answered it. There is therefore no way for the bot to search a
group's older messages, and the gate does not change that — the text was never stored. One thing the
gate does not touch: a human message still breaks any bot-to-bot chain running in the chat, addressed
or not, because the chain is about the room and not the reply.

## Streaming replies

A turn shows up while it is being written. The adapter opens a **draft** (`sendMessageDraft`) as the turn
starts — an empty draft is Telegram's "Thinking…" — and refreshes it with everything the model has written
so far, at most once every 2 seconds (`DRAFT_MIN_INTERVAL_S` in `handler.py`). When the turn finishes the
answer is sent as an ordinary message, because that is what persists: a draft is a preview, gone after
about 30 seconds or as soon as the bot sends anything.

Two consequences of that:

- **Previews are plain text.** Half a MarkdownV2 message — an unclosed code fence, a stray `_` — is refused
  whole, and a preview is not worth losing an answer over. The finished message carries the formatting.
- **Previews are private-chat only.** Wherever Telegram refuses a draft, the adapter logs it, keeps the
  typing indicator, and answers in one message at the end — how every reply looked before drafts existed.

A turn serve refuses before it streams — a model pick it does not allow, a refusal of its own — is sent as
an ordinary message naming the refusal. That send is what drops the empty "Thinking…" preview, so the person
never stares at a draft that was never going to fill.

Every draft carries a **Stop** button. Pressing it reaches the adapter as a `stopped_message_generation`
update, which becomes `POST /v1/airlie/chat/threads/<id>/stop` sent as that person: generation is
cancelled, the partial reply is stored as *interrupted*, and what the model had written by then is sent as
a message ending in `(stopped)` — the preview itself disappears, so that message is the copy kept. Text
that arrives after the press is dropped. `allowed_updates` is an allowlist, so
`stopped_message_generation` has to be requested by name; a type left out is silently never delivered.

## Topics in private chats

Turn topic mode on in BotFather (or `setMySettings`) — `has_topics_enabled`,
`allows_users_to_create_topics`, `has_topic_sidebar` — and a shared chat can run one airlie thread
per topic. With `telegram.topics.enabled` on, the adapter maps each topic to its own thread
(`topic_chats` in the state file) and every send — final message, preview, approval buttons, topic
replies — carries `message_thread_id`, so the answer lands where the question was asked. Topic service
messages (`forum_topic_created`, `forum_topic_edited`) name and rename the row; `/topic` lists,
`/topic new <name>` creates, `/topic rename <id> <name>` renames. With the switch off, service
messages are ignored, `/topic` is refused, and replies stay in General with no thread id. Agent and
squad selection stays a chat-level act: picking an agent in one topic does not silently change the
others.

## Rich messages

With `telegram.rich.enabled` (the default), the finished copy goes out as `sendRichMessage` carrying the
model's Markdown as written, and Telegram parses it (headings, emphasis, links, lists, tables, fenced
code). If Telegram refuses it, or the text is over 32768 characters, the plain send is used **in the same
topic**. Previews stay plain text either way.

## Guest bots and inline mode

Enable guest mode and `/setinline` in BotFather. The caller must be provisioned and linked like any other
sender; anyone else gets a polite refusal article instead of a turn.

A `guest_message` (someone summoning the bot in a chat it is not a member of) runs a turn. The bot's own
@mention is removed, and the message being replied to is quoted into the prompt as untrusted content;
Telegram gives a guest bot no other history. A turn that outlasts the 3 s answer window sends a
"Working on it…" placeholder and edits the reply into it. The private chat is used only when Telegram
returns no `inline_message_id`.

An `inline_query` arrives on every pause in typing, so it runs **no** turn. It gets one uncached,
`is_personal` card carrying the question and a **Get answer** button. The turn runs once, for the asker
only, when the card is sent (`chosen_inline_result`, which needs `/setinlinefeedback` in BotFather) or
when the asker taps the button, and the question and reply are edited into the message.

## Business bots

Enable secretary mode in BotFather (`can_connect_to_business`) and `telegram.business.enabled`. A
connection is stored only when its owner is linked; a revocation is always recorded. A customer's
`business_message` runs a turn as the **connection's owner**, never the customer. The owner's own
messages and edited messages get no reply.

By default the reply is a draft: the owner receives it privately with **Send** and **Discard** buttons,
valid for 24 hours, and the rights are checked again on send. With `telegram.business.auto_reply: true`
it goes straight to the customer on the connection. Either way `can_reply` is required. The message is
marked read when `can_read_messages` was granted. Deletion (`/business delete <connection> <ids…> yes`)
requires the caller to be the owner, the delete right, and `delete` in
`telegram.business.mutation_actions`. `/business rights` lists what was granted. Account-mutating methods
(name, bio, photo, gifts, stars, stories) are not part of this adapter.

## Mini apps

`telegram.miniapp.enabled` with `telegram.miniapp.url` serves a small self-contained page on the
**webhook** transport: a Mini App needs an HTTPS origin, and polling has no server to hang routes on.
`GET /v1/telegram/miniapp` is the page, which loads Telegram's `telegram-web-app.js`;
`POST /v1/telegram/miniapp/me` and `POST /v1/telegram/miniapp/agents` validate the client's `initData`
from the JSON body (HMAC-SHA-256 over the sorted field string, constant-time compare, `auth_date` within a
day) and answer only as the linked person. `/miniapp menu` (linked accounts only) points that chat's menu
button at the app.

## Bot-to-bot communication

Turn bot-to-bot mode on in BotFather so this bot can see other bots' messages, then list the bots you want
answered in `telegram.bot2bot.allowed_bots`. A message from anyone else, including any bot while the list
is empty, gets **silence**. An allowed bot answers as its own linked airlie person, never a shared key:
provision it in `telegram.users` and have it send `/link <code>` itself. Exchanges are bounded: each
`(chat id, message id)` is answered once, the sender has a replies-per-hour window, and the chat's chain
depth is capped. A human speaking, or `depth_idle_s` of quiet, resets the chain.

## Managed bots

Turn bot management on in BotFather. `/managedbot` (linked accounts only) offers the button that places a
bot under this adapter's management; the `managed_bot` update brings the token back, which is stored only
in the `0600` state file and never logged or echoed. A later `managed_bot` update refetches the token.
While `task telegram` runs, each managed bot answers **its owner's private text messages**, and nobody
else's, as the owner's airlie person in a thread of its own. `/managedbot` lists the row, `rotate`
replaces the token, `access on|off` sets who may use the managed bot, and
`/managedbot send --chat-id <id> --text <text> yes` speaks as it. Everything up to the next flag after
`--text` is the message.

## Voice notes

A voice note is downloaded, transcribed, and sent to the model as text like any typed message. Nothing is
transcribed unless you name an engine **and** its endpoint:

```yaml
telegram:
  audio:
    provider: "openai_transcription"             # the OpenAI-compatible transcription adapter
    base_url: "http://engine:8000/v1"            # your engine; the /v1 is added when you leave it off
    model: "parakeet-tdt-0.6b-v3"                # sent only when set, so an engine's own default can stand
    api_key_env: "AIRLIE_TELEGRAM_AUDIO_API_KEY" # leave unset when the endpoint needs no key
```

`base_url` has no default on purpose. `openai_transcription` names the wire shape, not a vendor: anything
that answers `POST /v1/audio/transcriptions` works — omlx on the Mac Studio
([local-gen.md](local-gen.md)), vLLM, or OpenAI itself if you point it there deliberately. Since the
recording leaves the phone either way, nothing is guessed for you: `provider` empty means the bot says
voice notes are not configured, and `provider` set with `base_url` empty names the missing knob instead of
shipping audio to somebody else's API. The variable `api_key_env` names is read at startup from the same
places as the bot token: `~/.config/airlie/telegram.env`, or the process environment for a container.

`openai_transcription` is the only transcription adapter that is implemented. Naming another one
(`google_transcription`, `deepgram_transcription`, `assemblyai_transcription`) gets a refusal that says so.
An audio file sent to the bot takes the same path as a voice note and keeps its own name, so the engine sees
an MP3 as an MP3.

When it goes wrong the sender gets the reason rather than a silence or a stack trace: the engine's status
plus the head of its answer for a refused call (a `400`/`404` that names a model is a `model` the engine
does not serve, and omlx answers `404` with the list of what it does serve), `could not be reached` when
the endpoint is down, and `returned nothing` when it answers empty — an empty transcript is never passed to
the model as though the person had said nothing.

## Revoking access

```sh
# by Telegram account id
curl -sX DELETE http://127.0.0.1:8090/v1/auth/telegram/links/<telegram-user-id> \
  -H "Authorization: Bearer $AIRLIE_SERVE_API_KEY"
```

or the person sends `/unlink`. Either deletes the link and, through the cascade, the credential it
issued — the token stops working at once.

## The webhook transport, if you need it

Only when the machine already has a public HTTPS origin:

```yaml
telegram:
  public_url: "https://bot.example.com"   # turns the adapter into a webhook server
```

It then serves `POST /v1/telegram/webhook` on `telegram.host:telegram.port` and validates
`X-Telegram-Bot-Api-Secret-Token` in constant time; a mismatch is a 404 that says nothing about the
install. Register it once:

```sh
curl -sX POST "https://api.telegram.org/bot$AIRLIE_TELEGRAM_BOT_TOKEN/setWebhook" \
  -d "url=https://bot.example.com/v1/telegram/webhook" \
  -d "secret_token=$AIRLIE_TELEGRAM_WEBHOOK_SECRET"
```

`airlie config show` never prints a token or a secret.