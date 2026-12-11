"""sync_stream: an async iterator driven from synchronous code, on its own loop thread (#66)."""

import asyncio
import threading

import pytest

from llm_kit.core.syncstream import sync_stream


async def _count(n):
    for i in range(n):
        yield i


def test_events_arrive_in_order():
    assert list(sync_stream(_count(3))) == [0, 1, 2]


def test_the_producers_exception_reraises_here():
    async def boom():
        yield 1
        raise ValueError("kaboom")

    seen = []
    with pytest.raises(ValueError, match="kaboom"):
        for event in sync_stream(boom()):
            seen.append(event)
    assert seen == [1]


def test_closing_stops_the_producer():
    closed = threading.Event()

    async def slow():
        try:
            yield 1
            await asyncio.sleep(60)
            yield 2
        finally:
            closed.set()

    events = sync_stream(slow())
    assert next(events) == 1
    events.close()
    assert closed.wait(5)


async def test_it_refuses_to_block_a_running_loop():
    with pytest.raises(RuntimeError, match="async for"):
        list(sync_stream(_count(1)))
