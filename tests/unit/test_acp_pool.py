"""Behavior of the worker-local pool of independent ACP runners."""

import asyncio

import pytest

from acpbox.acp_stdio import AcpRunnerPool, AcpStdioError


class FakeRunner:
    def __init__(self, name, *, fail_start=False):
        self.name = name
        self.fail_start = fail_start
        self.started = False
        self.stopped = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = False
        self.calls = 0

    async def start(self):
        self.started = True
        if self.fail_start:
            raise AcpStdioError("start failed")

    async def stop(self):
        self.stopped = True

    async def run_turn(self, prompt_blocks, *args, **kwargs):
        self.calls += 1
        self.entered.set()
        await self.release.wait()
        return self.name, "end_turn", []

    async def run_turn_stream(self, prompt_blocks, *args, **kwargs):
        self.calls += 1
        try:
            yield "text", self.name
            await self.release.wait()
            yield "done", "end_turn"
        finally:
            self.closed = True

    async def get_agent_models(self):
        return [self.name]

    async def get_capabilities(self):
        return {"model": self.name}


@pytest.mark.asyncio
async def test_pool_runs_two_turns_concurrently_and_reuses_runners():
    runners = [FakeRunner("first"), FakeRunner("second")]
    pool = AcpRunnerPool(runners)
    await pool.start()
    try:
        tasks = [asyncio.create_task(pool.run_turn([])) for _ in range(2)]
        await asyncio.wait_for(asyncio.gather(*(r.entered.wait() for r in runners)), 1)
        for runner in runners:
            runner.release.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks), 1)
        assert {result[0] for result in results} == {"first", "second"}
        assert (await pool.run_turn([]))[0] in {"first", "second"}
    finally:
        await pool.stop()
    assert all(r.stopped for r in runners)


@pytest.mark.asyncio
async def test_waiting_cancellation_does_not_consume_a_runner():
    runner = FakeRunner("first")
    pool = AcpRunnerPool([runner])
    await pool.start()
    try:
        active = asyncio.create_task(pool.run_turn([]))
        await asyncio.wait_for(runner.entered.wait(), 1)
        waiting = asyncio.create_task(pool.run_turn([]))
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        runner.release.set()
        await active
        assert (await asyncio.wait_for(pool.run_turn([]), 1))[0] == "first"
        assert runner.calls == 2
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_cancelling_one_active_turn_does_not_cancel_another():
    first, second = FakeRunner("first"), FakeRunner("second")
    pool = AcpRunnerPool([first, second])
    await pool.start()
    tasks = [asyncio.create_task(pool.run_turn([])) for _ in range(2)]
    try:
        await asyncio.wait_for(asyncio.gather(first.entered.wait(), second.entered.wait()), 1)
        tasks[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[0]
        assert not tasks[1].done()
        second.release.set()
        assert (await asyncio.wait_for(tasks[1], 1))[0] == "second"
        first.release.set()
        assert (await asyncio.wait_for(pool.run_turn([]), 1))[0] in {"first", "second"}
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await pool.stop()


@pytest.mark.asyncio
async def test_stream_holds_runner_until_closed_and_closes_underlying_stream():
    runner = FakeRunner("first")
    pool = AcpRunnerPool([runner])
    await pool.start()
    try:
        stream = pool.run_turn_stream([])
        assert await stream.__anext__() == ("text", "first")
        waiting = asyncio.create_task(pool.run_turn([]))
        await asyncio.sleep(0)
        assert not waiting.done()
        await stream.aclose()
        assert runner.closed
        runner.release.set()
        assert (await asyncio.wait_for(waiting, 1))[0] == "first"
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_startup_failure_stops_all_started_runners():
    runners = [FakeRunner("first"), FakeRunner("second", fail_start=True), FakeRunner("third")]
    pool = AcpRunnerPool(runners)
    with pytest.raises(AcpStdioError):
        await pool.start()
    assert runners[0].stopped
    assert runners[1].stopped
    assert not runners[2].started


@pytest.mark.asyncio
async def test_shutdown_wakes_waiting_requests():
    runner = FakeRunner("first")
    pool = AcpRunnerPool([runner])
    await pool.start()
    active = asyncio.create_task(pool.run_turn([]))
    await asyncio.wait_for(runner.entered.wait(), 1)
    waiting = asyncio.create_task(pool.run_turn([]))
    await asyncio.sleep(0)
    await pool.stop()
    with pytest.raises(AcpStdioError):
        await asyncio.wait_for(waiting, 1)
    runner.release.set()
    await active


@pytest.mark.asyncio
async def test_discovery_uses_an_available_runner():
    runner = FakeRunner("model")
    pool = AcpRunnerPool([runner])
    await pool.start()
    try:
        assert await pool.get_agent_models() == ["model"]
        assert await pool.get_capabilities() == {"model": "model"}
    finally:
        await pool.stop()
