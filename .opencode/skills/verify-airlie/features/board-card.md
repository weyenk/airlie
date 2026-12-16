# Board card lifecycle

A person creates a card on the board, moves it through statuses, and the run dispatcher picks up an Approved
card that names a workflow — refusing at approval time when the workflow does not exist, or blocking with
the run's error when it fails. The card's status and comments are the observable state.

## Sub-features

- `card-create` a story card appears with its key, level and labels.
- `card-move` a status move is reflected in reads immediately.
- `approve-precheck` approving a **story** card whose workflow is not in the config answers 422
  `no workflow named '<name>'` and the card stays put.
- `dispatcher-block` an Approved card whose workflow name does not resolve at run time is moved to Blocked
  by the dispatcher, commented with the error.
- `card-comment` a comment lands on the card and reads back.

## How to get to it (user POV)

- The Board tab at `<url>/board` in the Vue app.
- `POST /v1/board/items`, `GET /v1/board/items[/<key>]`, `POST /v1/board/items/<key>/move`,
  `POST /v1/board/items/<key>/comments` over HTTP.

## Driving it with airlie_verify

Preconditions:

- An instance from `up`; `doctor --url <url>` reports `status=ok`.
- The board is empty (`GET /v1/board/items` returns `{"items": []}`).

- **Create.** `curl -s -X POST <url>/v1/board/items -H "Authorization: Bearer <key>" -H
  "Content-Type: application/json" -d '{"level":"story","title":"verify: lifecycle","labels":["repo:x/y"]}'`.
  Body carries `key` (AIR-1 on an empty board), `status: "todo"`, the title and labels back.
- **Read back.** `GET <url>/v1/board/items/<key>`: the same card, still `todo`, no comments.
- **Move.** `POST <url>/v1/board/items/<key>/move` with `{"status":"doing"}`, then read back: `status` is
  `doing`. (A move with no workflow label does not dispatch.)
- **Approve precheck.** Create a second card labeled `workflow:story` at level `story`, then move it to
  `approved`: the API answers **422** with detail `no workflow named 'story'` (the throwaway config ships no
  workflows) and the card stays `todo`. This proves the approval-time guard.
- **Dispatcher block.** The 422 guard only fires on level `story`; to see the dispatcher's own pump, approve
  a card at another level (e.g. `epic`) with the same label: the move succeeds, and within a couple of
  seconds the dispatcher moves it to `blocked` with a comment from author `dispatcher` (its text is the
  run's error — on this config, the workflow name). Poll up to ~6 s before calling it failed.
- **Comment.** `POST <url>/v1/board/items/<key>/comments` with a body; read the card back and the comment
  is listed.
- **Proof.** Save each request, its response, and the final read-backs under `test-results/verify/board-card/`
  with a `NOTES.md` naming which sub-features held.

## Gotchas

- The move endpoint is `POST /v1/board/items/<key>/move` with `{"status": ...}` — not a PATCH on the item.
- The 422 workflow precheck applies **only** to level `story` cards; other levels reach the dispatcher,
  which blocks them at run time instead. Both paths are proofs — of different guards. Do not report the 422
  as "the dispatcher blocked it".
- Comments read back under `text`, not `body`; the dispatcher's comments carry author `dispatcher`.
- Reads right after a move can race the dispatcher's pump; poll for `blocked` before declaring failure.
- `GET /v1/board` (no `/items`) is 404 — the collection route is `/v1/board/items`.
