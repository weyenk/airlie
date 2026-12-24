"""The polling transport: outbound `getUpdates` long-polls, so the adapter needs no public URL.

A server behind a NAT or firewall cannot receive a webhook, and exposing one to make a bot work would
widen the install's risk for no reason. Polling inverts the connection: the adapter calls out to
api.telegram.org and Telegram answers, the same direction as any other client. The handler and the
state are identical to the webhook path's — only where an update comes from changes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Coroutine
from typing import Any

from airlie.serve.telegram.clients import TelegramAPI, TelegramBot

log = logging.getLogger("airlie.telegram.polling")

BACKOFF_S = (1.0, 2.0, 5.0, 10.0, 30.0)
"""Retries after a failed poll, then the last gap forever: a bot token that is wrong or a network that
is down should not spin, and should not give up either — the process is meant to run."""


async def poll_updates(
    bot: TelegramBot,
    dispatch: Any,
    *,
    timeout: int = 30,
    stop: asyncio.Event | None = None,
    on_update: Callable[[], None] | None = None,
) -> None:
    """Long-poll until stopped. `dispatch` takes one raw update dict and is awaited as its own task,
    so one slow turn does not hold the queue. `on_update` fires the moment an update arrives, before
    it is dispatched — a caller that wants exactly one update sets `stop` there. A poll that fails
    backs off and retries. A stop abandons the poll in flight, so the process ends well inside a
    container's stop grace; what that poll might have carried is unacknowledged and comes again."""
    offset: int | None = None
    attempt = 0
    running: set[asyncio.Task[None]] = set()
    while stop is None or not stop.is_set():
        try:
            results = await _until_stopped(bot.get_updates(offset=offset, timeout=timeout), stop)
        except TelegramAPI as e:
            wait = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
            attempt += 1
            log.warning("poll failed (%s); retrying in %.0fs", e, wait)
            if await _sleep(wait, stop):
                break
            continue
        attempt = 0
        if not results:
            continue
        for update in results:
            if not isinstance(update, dict):
                continue
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                offset = update_id + 1  # acknowledged before handling: a crash skips, never replays
            if on_update is not None:
                on_update()
            task = asyncio.create_task(_one(dispatch, update))
            running.add(task)
            task.add_done_callback(running.discard)
    # Let the updates already started finish, so a stop does not cut a turn mid-stream.
    await asyncio.gather(*running, return_exceptions=True)


async def _until_stopped(poll: Coroutine[Any, Any, list[Any]], stop: asyncio.Event | None) -> list[Any]:
    """The poll's updates, or none the moment a stop comes."""
    if stop is None:
        return await poll
    polling = asyncio.create_task(poll)
    stopping = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait({polling, stopping}, return_when=asyncio.FIRST_COMPLETED)
        return [] if stop.is_set() else polling.result()
    finally:
        polling.cancel()
        stopping.cancel()
        await asyncio.gather(polling, stopping, return_exceptions=True)


async def _one(dispatch: Any, update: dict[str, Any]) -> None:
    try:
        await dispatch(update)
    except Exception:
        log.exception("update failed")


async def _sleep(seconds: float, stop: asyncio.Event | None) -> bool:
    """Wait, ending early when stopped. True means the stop came."""
    if stop is None:
        await asyncio.sleep(seconds)
        return False
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    return stop.is_set()
