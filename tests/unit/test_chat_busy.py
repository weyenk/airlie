"""The chat route's record of turns in flight: one per thread, and none that outlives a shutdown."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

import pytest
from starlette.requests import ClientDisconnect

from airlie.chat.api import Busy, TurnStream
from airlie.chat.turn import TurnHandle


async def collect(stream: AsyncIterator[str]) -> list[str]:
    return [c async for c in stream]


def test_a_thread_takes_one_turn_at_a_time() -> None:
    busy = Busy()
    first = busy.take("t1")

    assert first is not None and "t1" in busy
    assert busy.take("t1") is None
    busy.release("t1")
    assert busy.take("t1") is not None


async def test_whoever_reads_a_turn_along_is_let_go_when_the_thread_is_freed() -> None:
    """However the thread was taken: a turn, or a delete, which says nothing at all."""
    busy = Busy()
    taken = busy.take("t1")
    assert taken is not None
    reading = asyncio.create_task(collect(taken.replay.follow()))
    await asyncio.sleep(0)

    busy.release("t1")

    assert await asyncio.wait_for(reading, 5) == []


def test_stop_all_stops_the_turns_in_flight() -> None:
    busy = Busy()
    a, b = busy.take("t1"), busy.take("t2")
    assert a is not None and b is not None

    busy.stop_all()

    assert a.handle.stopped and b.handle.stopped


def test_a_turn_taken_after_stop_all_is_already_stopped() -> None:
    """One accepted in the gap while the server shuts down must not run to its end."""
    busy = Busy()
    busy.stop_all()

    late = busy.take("t1")

    assert late is not None and late.handle.stopped


@pytest.mark.parametrize("sends", range(4))
async def test_a_turn_runs_to_its_end_wherever_its_client_drops(sends: int) -> None:
    """The connection fails on the headers (the body never began) or on any chunk: the turn's body still comes
    to its own end, and the thread is freed after that, never before."""
    handle, started, order = TurnHandle(), [False], list[str]()

    async def body() -> AsyncGenerator[str, None]:
        started[0] = True
        try:
            for n in range(3):
                yield str(n)
        finally:
            await asyncio.sleep(0)  # a turn that goes on without its reader
            order.append("ended")

    async def cleanup() -> None:
        order.append("freed")

    sent: list[Any] = []

    async def send(message: Any) -> None:
        if len(sent) == sends:
            raise OSError("the client is gone")
        sent.append(message)

    scope = {"type": "http", "asgi": {"spec_version": "2.4"}}
    response = TurnStream(body(), cleanup, started, handle)
    with pytest.raises(ClientDisconnect):
        await response(scope, None, send)

    assert order == ["ended", "freed"]
    assert handle.unread is (sends == 0)
