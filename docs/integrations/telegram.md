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

An account that is not listed is told it is not provisioned and goes no further.

### 3. Link the account to its person

The operator mints a one-time code; the person spends it in Telegram. The code is single-use and
expires in 24 hours.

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
| `/chat` | Back to plain chat |
| a photo, voice note or document | Rides along as an attachment |

A destructive action (unlink, squad delete) waits for a second tap. A tool that needs approval asks
with **Approve** / **Deny** buttons; answering resumes the turn with the person's own credential.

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

Every draft carries a **Stop** button. Pressing it reaches the adapter as a `stopped_message_generation`
update, which becomes `POST /v1/airlie/chat/threads/<id>/stop` sent as that person: generation is
cancelled, the partial reply is stored as *interrupted*, and what the model had written by then is sent as
a message ending in `(stopped)` — the preview itself disappears, so that message is the copy kept. Text
that arrives after the press is dropped. `allowed_updates` is an allowlist, so
`stopped_message_generation` has to be requested by name; a type left out is silently never delivered.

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