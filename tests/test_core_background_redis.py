"""The shared event bus and log for background runs in several processes (needs Redis)."""

import asyncio
import os
import uuid

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("LLM_KIT_TEST_REDIS"), reason="set LLM_KIT_TEST_REDIS=redis://... to run"
)


def test_the_redis_log_store_keeps_chunks_until_they_expire():
    import redis

    from llm_kit.core.background.log import EventLog, RedisLogStore

    store = RedisLogStore(redis.Redis.from_url(os.environ["LLM_KIT_TEST_REDIS"]))
    run_id = uuid.uuid4().hex
    log = EventLog(store, size=64, ttl=60)
    store.set_many({f"llm_kit:runlog:{run_id}": 2, f"llm_kit:runlog:{run_id}:0": [{"seq": 1}, {"seq": 2}]}, 60)
    assert log.head(run_id) == 2
    assert log.read(run_id, 0) == ([{"seq": 1}, {"seq": 2}], True)
    store.delete_many([f"llm_kit:runlog:{run_id}:0"])
    assert log.read(run_id, 0) == ([], False)


async def test_the_redis_bus_reaches_a_watcher_in_another_loop():
    from llm_kit.core.background.bus import RedisBus

    bus, run_id = RedisBus(os.environ["LLM_KIT_TEST_REDIS"]), uuid.uuid4().hex
    async with bus.subscribe(run_id) as queue:
        await asyncio.sleep(0.1)  # subscribed at the server
        # Published from another event loop (a run executes in its own).
        await asyncio.to_thread(asyncio.run, bus.publish(run_id, {"event": "token", "data": 1}))
        assert await asyncio.wait_for(queue.get(), 5) == {"event": "token", "data": 1}
