# Chat turn

A person sends a message in the Chat tab and gets a streamed reply; the thread is stored server-side, so a
reload or another device reads the same conversation. The turn route streams an AI SDK UI message stream;
`finish` carries the context readout.

## Sub-features

- `turn-stream` one plain-kind turn streams `start`, text deltas and `finish`, ending `[DONE]`.
- `turn-persist` the exchange is saved: the thread reads back with both messages.
- `thread-list` `GET /v1/airlie/chat/threads` lists the person's threads, newest first.
- `options` `GET /v1/airlie/chat/options` lists the models and personas the composer offers.
- `turn-refused-body` a body with no user message is refused 400.

## How to get to it (user POV)

- The Chat tab at `<url>/chat` in the Vue app (sign in sets `localStorage['airlie.key']`).
- `POST /v1/airlie/chat/turn`, `GET /v1/airlie/chat/threads[/{id}]`,
  `GET /v1/airlie/chat/options` over HTTP.

## Driving it with airlie_verify

Preconditions:

- An instance from `up`; `doctor --url <url>` reports `status=ok`.
- The throwaway config has a readable superpowers library (the turn route 503s without one) — `up` builds it.

- **Options first.** `curl -s <url>/v1/airlie/chat/options -H "Authorization: Bearer <key>"`: models include
  `base`, personas include `chat`. (A turn's pre-flight asks the engine for its model list; the fake engine
  answers it.)
- **Stream a turn.** `curl -s -N -X POST <url>/v1/airlie/chat/turn ... -d '{"id":"verify-thread","kind":
  "plain","messages":[{"role":"user","parts":[{"type":"text","text":"hello"}]}]}'`. The SSE stream carries
  `data: {"type":"start",...}`, a `text-delta` whose delta is the fake engine's reply (`ok` by default),
  `finish-step`, `finish` with `messageMetadata.usage`, and ends `data: [DONE]`.
- **Persist.** `GET <url>/v1/airlie/chat/threads/verify-thread`: the thread holds the user message and the
  saved assistant reply.
- **List.** `GET <url>/v1/airlie/chat/threads`: `verify-thread` is listed.
- **Refusal.** A turn body with no user message answers 400 — record the status and body.
- **Proof.** Save the raw stream, the thread read-back and NOTES.md under `test-results/verify/chat-turn/`.

## Gotchas

- The stream is SSE: use `curl -N`; a buffered client can hide the frame order.
- Only the newest user message is read; earlier `messages` entries are ignored (the server keeps history).
- A 503 with "chat is misconfigured" means the superpowers library is unreadable — check `serve.log`; that
  is a broken instance, not a chat bug. Re-run `up`.
- This proves plumbing and persistence only: the reply is canned. Do not report it as proof of agent
  reasoning or tool use — real-model behavior is `task test:live` / `task doctor` territory.
- A second turn on the same thread while one is running answers 409; wait for `finish` before the next.
