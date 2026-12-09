"""Windows ACP process trees must be owned and stopped independently."""

import asyncio
import ctypes
import sys
from ctypes import wintypes
from pathlib import Path

import pytest

from acpbox.acp_stdio import AcpRunner, AcpStdioError, get_agent_models
from tests.unit.test_acp_stdio import _FAKE_AGENT

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(sys.platform != "win32", reason="Windows process ownership")]


def _open_process(pid: int) -> int:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x00100001, False, pid)  # SYNCHRONIZE | PROCESS_TERMINATE
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def _alive(handle: int) -> bool:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    return kernel.WaitForSingleObject(handle, 0) == 0x102


def _close_owned(handle: int) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    if _alive(handle):
        kernel.TerminateProcess(handle, 1)
    kernel.CloseHandle(handle)


async def _wait_for_file(path: Path) -> None:
    async with asyncio.timeout(10):
        while not path.exists() or not path.read_text(encoding="utf-8").strip():
            await asyncio.sleep(0.02)


def _make_tree_runner(tmp_path: Path, scenario: str = "normal") -> tuple[AcpRunner, list[Path]]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    child_file = tmp_path / "child.pid"
    grandchild_file = tmp_path / "grandchild.pid"
    child_script = tmp_path / "child.py"
    child_script.write_text(
        "import os, subprocess, sys, time\n"
        "from pathlib import Path\n"
        "Path(sys.argv[1]).write_text(str(os.getpid()), encoding='utf-8')\n"
        "subprocess.Popen([sys.executable, '-c', \"import os,sys,time; "
        "open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)\", sys.argv[2]], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    agent_script = tmp_path / "fake_agent.py"
    agent_script.write_text(
        _FAKE_AGENT.replace(
            "for line in sys.stdin:",
            "import subprocess\n"
            f"subprocess.Popen([sys.executable, {str(child_script)!r}, {str(child_file)!r}, "
            f"{str(grandchild_file)!r}], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, "
            "stderr=subprocess.DEVNULL)\n"
            "for line in sys.stdin:",
        ),
        encoding="utf-8",
    )
    runner = AcpRunner(
        [sys.executable, str(agent_script), scenario],
        {"FAKE_ACP_TRACE": str(tmp_path / "trace.jsonl")}, str(tmp_path),
    )
    return runner, [child_file, grandchild_file]


async def _open_tree(paths: list[Path]) -> list[int]:
    await asyncio.gather(*(_wait_for_file(path) for path in paths))
    return [_open_process(int(path.read_text(encoding="utf-8"))) for path in paths]


async def _assert_terminated(handles: list[int]) -> None:
    async with asyncio.timeout(5):
        while any(_alive(handle) for handle in handles):
            await asyncio.sleep(0.05)


async def test_stopping_runner_terminates_its_child_and_grandchild_only(tmp_path: Path):
    runner, paths = _make_tree_runner(tmp_path)
    unrelated = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(60)")
    handles = []
    try:
        await runner.start()
        handles = await _open_tree(paths)
        assert all(_alive(handle) for handle in handles)
        await runner.stop()
        await _assert_terminated(handles)
        assert unrelated.returncode is None
    finally:
        await runner.stop()
        if not handles:
            for path in paths:
                if path.exists() and path.read_text(encoding="utf-8").strip():
                    try:
                        handles.append(_open_process(int(path.read_text(encoding="utf-8"))))
                    except OSError:
                        pass
        for handle in handles:
            _close_owned(handle)
        if unrelated.returncode is None:
            unrelated.terminate()
            await unrelated.wait()


async def test_cancelled_turn_stops_only_its_own_runner_tree(tmp_path: Path):
    first, first_paths = _make_tree_runner(tmp_path / "first")
    second, second_paths = _make_tree_runner(tmp_path / "second")
    first_handles, second_handles = [], []
    pending = None
    try:
        await first.start()
        await second.start()
        first_handles = await _open_tree(first_paths)
        second_handles = await _open_tree(second_paths)
        pending = asyncio.create_task(first.run_turn([{"type": "text", "text": "slow"}]))
        trace = tmp_path / "first" / "trace.jsonl"
        async with asyncio.timeout(5):
            while not trace.exists() or '"session/prompt"' not in trace.read_text(encoding="utf-8"):
                await asyncio.sleep(0.02)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await _assert_terminated(first_handles)
        assert all(_alive(handle) for handle in second_handles)
        assert (await second.run_turn([{"type": "text", "text": "hello"}]))[0] == "reply session-1"
        assert (await first.run_turn([{"type": "text", "text": "again"}]))[0] == "reply session-1"
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        await first.stop()
        await second.stop()
        for handle in first_handles + second_handles:
            _close_owned(handle)


async def test_failed_initialization_stops_the_agent_tree(tmp_path: Path):
    runner, paths = _make_tree_runner(tmp_path, "startup_fail")
    # Delay the error until both fake descendants have started so their handles can be observed.
    original = runner._do_initialize

    async def initialize_after_children():
        nonlocal handles
        handles = await _open_tree(paths)
        await original()

    handles = []
    runner._do_initialize = initialize_after_children
    try:
        with pytest.raises(AcpStdioError):
            await runner.start()
        await _assert_terminated(handles)
    finally:
        await runner.stop()
        for handle in handles:
            _close_owned(handle)


async def test_cancelled_one_shot_discovery_stops_the_agent_tree(tmp_path: Path):
    runner, paths = _make_tree_runner(tmp_path, "startup_delay")
    pending = asyncio.create_task(get_agent_models(runner._command, runner._env, str(tmp_path)))
    handles = []
    try:
        handles = await _open_tree(paths)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await _assert_terminated(handles)
    finally:
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        for handle in handles:
            _close_owned(handle)


@pytest.mark.parametrize("failure", ["timeout", "stream_close", "agent_exit"])
async def test_interrupted_turn_stops_descendants(tmp_path: Path, failure: str):
    runner, paths = _make_tree_runner(tmp_path, "stream_delay" if failure == "stream_close" else "normal")
    handles = []
    try:
        await runner.start()
        handles = await _open_tree(paths)
        if failure == "stream_close":
            stream = runner.run_turn_stream([{"type": "text", "text": "hello"}])
            assert (await stream.__anext__())[0] == "text"
            await stream.aclose()
        elif failure == "timeout":
            with pytest.raises(AcpStdioError) as error:
                await runner.run_turn([{"type": "text", "text": "slow"}], request_timeout=0.2)
            assert error.value.code == "acp_timeout"
        else:
            with pytest.raises(AcpStdioError):
                await runner.run_turn([{"type": "text", "text": "exit"}])
        await _assert_terminated(handles)
    finally:
        await runner.stop()
        for handle in handles:
            _close_owned(handle)


async def test_gateway_process_exit_closes_its_job(tmp_path: Path):
    runner, paths = _make_tree_runner(tmp_path)
    probe = (
        "import asyncio,sys\n"
        "from acpbox.acp_stdio import AcpRunner\n"
        "async def main():\n"
        "    runner = AcpRunner(sys.argv[2:], {}, sys.argv[1])\n"
        "    await runner.start()\n"
        "    print('READY', flush=True)\n"
        "    await asyncio.Event().wait()\n"
        "asyncio.run(main())\n"
    )
    gateway = await asyncio.create_subprocess_exec(
        sys.executable, "-c", probe, str(tmp_path), *runner._command,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    handles = []
    try:
        assert (await asyncio.wait_for(gateway.stdout.readline(), 10)).strip() == b"READY"
        handles = await _open_tree(paths)
        gateway.kill()
        await gateway.wait()
        await _assert_terminated(handles)
    finally:
        if gateway.returncode is None:
            gateway.kill()
            await gateway.wait()
        for handle in handles:
            _close_owned(handle)


async def test_job_assignment_failure_does_not_launch_agent(monkeypatch, tmp_path: Path):
    runner, paths = _make_tree_runner(tmp_path)

    class MissingJob:
        name = "acpbox-test-missing-job"
        closed = False

        def close(self):
            self.closed = True

    job = MissingJob()
    monkeypatch.setattr("acpbox.acp_stdio._WindowsJob", lambda: job)
    with pytest.raises(AcpStdioError) as error:
        await runner.start()
    assert error.value.code == "acp_launch_error"
    assert job.closed
    assert not any(path.exists() for path in paths)


async def test_missing_agent_reports_a_sanitized_launch_error(tmp_path: Path):
    runner = AcpRunner([str(tmp_path / "missing-agent.exe"), "private-argument"], {}, str(tmp_path))
    with pytest.raises(AcpStdioError) as error:
        await runner.start()
    assert error.value.code == "acp_launch_error"
    assert "missing-agent.exe" in str(error.value)
    assert "private-argument" not in str(error.value)
    assert str(tmp_path) not in str(error.value)
