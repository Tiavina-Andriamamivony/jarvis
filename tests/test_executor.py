"""Subprocess supervision, exercised against real short-lived processes.

Uses ``sys.executable`` rather than shell utilities so the tests behave the same
on any platform that can run the package.
"""

from __future__ import annotations

import asyncio
import sys

import pytest

from jarvis.core.executor import Executor, ProcessExited


def py(script: str) -> list[str]:
    return [sys.executable, "-u", "-c", script]


async def test_reads_stdout_lines() -> None:
    async with Executor(py("print('a'); print('b'); print('c')")) as ex:
        assert [line async for line in ex.lines()] == ["a", "b", "c"]


async def test_lines_stop_when_the_process_exits() -> None:
    """The iterator must terminate, not hang waiting for more output."""
    async with Executor(py("print('only')")) as ex:
        lines = await asyncio.wait_for(_collect(ex), timeout=5)
    assert lines == ["only"]


async def test_round_trip_through_stdin() -> None:
    script = "import sys\nfor line in sys.stdin:\n    print('echo:' + line.strip(), flush=True)"
    async with Executor(py(script)) as ex:
        await ex.write_line("hello")
        agen = ex.lines()
        assert await asyncio.wait_for(anext(agen), timeout=5) == "echo:hello"
        await ex.write_line("again")
        assert await asyncio.wait_for(anext(agen), timeout=5) == "echo:again"


async def test_stdin_stays_open_across_turns() -> None:
    """Claude Code's model: one process serves the whole session."""
    script = (
        "import sys\n"
        "for i, line in enumerate(sys.stdin):\n"
        "    print(f'{i}:{line.strip()}', flush=True)"
    )
    async with Executor(py(script)) as ex:
        agen = ex.lines()
        for turn, word in enumerate(["one", "two", "three"]):
            await ex.write_line(word)
            assert await asyncio.wait_for(anext(agen), timeout=5) == f"{turn}:{word}"


async def test_close_stdin_lets_the_process_finish() -> None:
    script = "import sys\ndata = sys.stdin.read()\nprint(f'got {len(data)} bytes')"
    async with Executor(py(script)) as ex:
        await ex.write_line("abc")
        ex.close_stdin()
        assert [line async for line in ex.lines()] == ["got 4 bytes"]


async def test_writing_to_a_dead_process_raises() -> None:
    ex = Executor(py("pass"))
    await ex.start()
    await ex.wait()
    with pytest.raises(ProcessExited):
        await ex.write_line("nobody home")
    await ex.stop()


async def test_start_failure_reports_the_reason() -> None:
    ex = Executor(["/definitely/not/a/binary"])
    with pytest.raises(ProcessExited) as info:
        await ex.start()
    assert "not/a/binary" in str(info.value) or "No such file" in str(info.value)


async def test_stderr_is_captured_for_diagnostics() -> None:
    script = "import sys\nsys.stderr.write('boom\\n')\nsys.stderr.flush()"
    async with Executor(py(script)) as ex:
        await ex.wait()
        await asyncio.sleep(0.05)
        assert "boom" in ex.stderr_tail()


async def test_stderr_never_deadlocks_a_chatty_process() -> None:
    """An undrained stderr pipe fills and blocks the child forever."""
    script = (
        "import sys\n"
        "for i in range(4000):\n"
        "    sys.stderr.write('noise ' * 20 + '\\n')\n"
        "print('finished', flush=True)"
    )
    async with Executor(py(script)) as ex:
        lines = await asyncio.wait_for(_collect(ex), timeout=20)
    assert lines == ["finished"]


async def test_stop_terminates_a_long_running_process() -> None:
    async with Executor(py("import time; time.sleep(300)")) as ex:
        assert ex.is_running()
        pid = ex.pid
    assert pid is not None
    assert not ex.is_running()


async def test_stop_kills_a_process_that_ignores_sigterm() -> None:
    script = (
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print('armed', flush=True)\n"
        "time.sleep(300)"
    )
    ex = Executor(py(script))
    await ex.start()
    agen = ex.lines()
    assert await asyncio.wait_for(anext(agen), timeout=30) == "armed"

    # Escalation must finish shortly after the grace period, not hang.
    await asyncio.wait_for(ex.stop(), timeout=15)
    assert not ex.is_running()


async def test_stop_is_idempotent() -> None:
    ex = Executor(py("import time; time.sleep(60)"))
    await ex.start()
    await ex.stop()
    await asyncio.wait_for(ex.stop(), timeout=5)


async def test_stop_before_start_is_safe() -> None:
    await Executor(py("pass")).stop()


async def test_start_is_idempotent() -> None:
    async with Executor(py("import time; time.sleep(30)")) as ex:
        first = ex.pid
        await ex.start()
        assert ex.pid == first


async def test_interrupt_reaches_the_child() -> None:
    """SIGINT is how a turn gets cancelled, so delivery must be reliable.

    Timeouts are generous on purpose: a cold interpreter start can take seconds,
    and a tight bound made this fail on first run only, which reads as a signal
    bug rather than the startup cost it actually was.
    """
    script = (
        "import signal, sys, time\n"
        "def bye(*_):\n"
        "    print('interrupted', flush=True)\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGINT, bye)\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)"
    )
    async with Executor(py(script)) as ex:
        agen = ex.lines()
        assert await asyncio.wait_for(anext(agen), timeout=30) == "ready"
        ex.interrupt()
        assert await asyncio.wait_for(anext(agen), timeout=30) == "interrupted"


async def test_runs_in_the_requested_directory(tmp_path) -> None:  # type: ignore[no-untyped-def]
    async with Executor(py("import os; print(os.getcwd())"), cwd=tmp_path) as ex:
        lines = [line async for line in ex.lines()]
    assert lines[0].endswith(tmp_path.name)


async def test_env_is_merged_not_replaced() -> None:
    script = (
        "import os\n"
        "print(os.environ.get('JARVIS_TEST', '-'), bool(os.environ.get('PATH')))"
    )
    async with Executor(py(script), env={"JARVIS_TEST": "yes"}) as ex:
        lines = [line async for line in ex.lines()]
    assert lines[0] == "yes True"


async def test_long_lines_survive() -> None:
    """A tool result can be a whole file; 64 KiB is not a protocol error."""
    async with Executor(py("print('x' * 200_000)")) as ex:
        lines = [line async for line in ex.lines()]
    assert len(lines[0]) == 200_000


async def test_invalid_utf8_is_replaced_not_fatal() -> None:
    script = "import sys; sys.stdout.buffer.write(b'ok\\xff\\n'); sys.stdout.flush()"
    async with Executor(py(script)) as ex:
        lines = [line async for line in ex.lines()]
    assert lines[0].startswith("ok")


async def test_blank_lines_are_skipped() -> None:
    async with Executor(py("print('a'); print(); print('b')")) as ex:
        assert [line async for line in ex.lines()] == ["a", "b"]


async def _collect(ex: Executor) -> list[str]:
    return [line async for line in ex.lines()]
