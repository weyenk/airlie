---
name: formal-verify-airlie
description: Model-check airlie's per-workdir run lock (one workflow run at a time per directory) with TLC/TLA+, and re-check it after changes to worktree.py, trigger.py or the dispatcher. Use when touching src/airlie/workflow/worktree.py, start_workflow's lock handling, or the board dispatcher's run scheduling.
---

# Formal verification: airlie's run lock

## What is verified, in one sentence each

**The property.** On any one workdir, at most one workflow run is in flight at a time — no matter how
workers interleave their attempts to acquire and release the lock.

**The harm if it breaks.** Two workflow runs write the same checkout at once: interleaved edits, a corrupted
worktree, a story built on half another story's code. Tests never catch it because the race window (two
processes calling `acquire_lock` between the same two clock ticks) is rare in a single-threaded test.

## The code it models

- `src/airlie/workflow/worktree.py` — `acquire_lock` (O_EXCL create; only the first creator wins),
  `release_lock` (unlink, idempotent). The whole file is the lock; nothing else is modelled.
- `src/airlie/workflow/trigger.py:start_workflow` — the `try: run / finally: release_lock` shape: a run
  holds the lock from acquire until release, and the finally always releases.

The model is `specs/formal/RunLock.tla` (+ `.cfg`). Every action maps to a code construct, named in the
spec's header comments:

| Model | Code |
| --- | --- |
| `Acquire(w, d)`: win iff `held[d]` is FALSE | `acquire_lock`: `os.open(..., O_CREAT \| O_EXCL ...)`; `FileExistsError -> False` |
| a losing `Acquire` changes nothing | `start_workflow`'s `already_running` branch: the run does not start |
| `Release(w, d)`: only the holder releases; idempotent | `release_lock`: `unlink(missing_ok=True)` in the finally |
| `running[d]` names the holding worker, or `NoRun` | which run holds `.airlie-run.lock` |

**Scope and bounds.** Checked with 2 workers (`w1`, `w2`) on 1 dir (`d1`), all interleavings, every state.
The model abstracts away: the run body itself (what the workflow does), multiple dirs at once, crashes
mid-run (a crashed run leaves the lock held — the real system's stale-lock story is out of scope and
unverified here), and `task serve`'s dispatcher queueing (it serialises starts upstream; the lock is the
last line of defence for direct `airlie run` callers). A pass covers this model at this bound, not the
whole system.

## Run it

```sh
tlaup tlc specs/formal/RunLock.tla
```

One command, seconds. Requires `tlaup` (install: `uv tool install tlaup`, then
`tlaup tool install stable`; the pinned TLC build is recorded below). Expected output on success:

```
Result: no error found, every state checked (TLC exit code 0)
```

Three invariants are checked (`specs/formal/RunLock.cfg`): `TypeOK`, `OneRunPerDir` (the property),
`RunnerHolds` (a dir with a runner has its lock held — the finally's half of the promise).

Read every failure with the pstack `/statechart` skill: it shows an invariant violation as its shortest
path in plain words, and draws the state chart when the check passes. Do not copy its commands into this
skill or any script — they change between releases.

## Able to fail: the broken variants (proven 2026-12-06)

A check never seen failing proves nothing. These were run against the model and **were caught**:

1. **Removed O_EXCL check** (Acquire always wins): *not* caught as `OneRunPerDir` violation at 2 workers —
   because the model's `running[d]` can only name one worker by construction, so a "both win" race is
   unrepresentable in this encoding. **This is a known modelling limit, reported as a finding**: the
   invariant `OneRunPerDir` is true by construction in this encoding and would need a different state
   shape (e.g. a set of runners per dir) to catch it. Do not claim this variant is covered.
2. **Broken finally** (`Release` clears `held` but leaves the runner set): caught —
   `RunnerHolds` violated with counterexample: state where `held = FALSE, running = w2`, i.e. the lock
   file is gone while a run still believes it holds the dir. In code terms: `release_lock` ran but the
   run's bookkeeping said otherwise — exactly the class of bug where a second `acquire_lock` would now
   succeed while the first run is still going.

To re-prove variant 2 yourself: copy `specs/formal/RunLock.tla` to a scratch dir, delete the
`running' = ...` line from `Release`, and run TLC — it must fail on `RunnerHolds`.

## When to re-run, and the sync record

Re-run after any change to: `src/airlie/workflow/worktree.py`, the lock handling in
`src/airlie/workflow/trigger.py:start_workflow`, or anything that changes who may call `acquire_lock`
concurrently (the dispatcher, `airlie run`, hub jobs). If the code's shape changes (lock per workdir ->
per branch, a timeout added, staleness handling), the **model** must change with it — update
`RunLock.tla`, re-prove a broken variant, and only then move the sync commit.

- Sync commit (verification last confirmed against this code): `f95e01ff` (2026-12-06)
- Toolchain: `tlaup` with pinned TLC `v1.7.4@5a47802`, Java 26 (`tlaup tool install stable`).
- Coverage: `worktree.py` in full; `trigger.py`'s lock/finally lines only. Not covered: the runner,
  gates, dispatcher queueing, multi-dir behaviour, crash recovery.

Move this commit forward only after confirming the verification describes the code at the new commit —
not merely that TLC still passes.
