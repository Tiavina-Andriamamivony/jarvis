"""Subprocess supervision.

Launches an agent, reads its streams line by line, and shuts it down without
leaking processes. Deliberately content-blind: it moves bytes and never
interprets them, so all protocol knowledge stays in the adapters.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path

logger = logging.getLogger(__name__)

# Agents can emit very long single lines (a whole file in a tool result). The
# default StreamReader limit is 64 KiB, which raises LimitOverrunError and would
# look like a protocol error rather than a buffer problem.
STREAM_LIMIT = 8 * 1024 * 1024

TERMINATE_GRACE_S = 5.0


class ProcessExited(Exception):
    """The process ended while a caller was still using it."""

    def __init__(self, returncode: int | None, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr
        detail = f" stderr: {stderr.strip()}" if stderr.strip() else ""
        super().__init__(f"process exited with code {returncode}.{detail}")


class Executor:
    """A supervised child process with line-oriented stdout and stderr.

    Not tied to any provider: adapters own the protocol, this owns the process.
    """

    def __init__(
        self,
        command: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._command = list(command)
        self._cwd = cwd or Path.cwd()
        self._env = {**os.environ, **(env or {})}
        self._proc: asyncio.subprocess.Process | None = None
        # Kept so a startup failure can be reported with the agent's own words
        # instead of a bare exit code.
        self._stderr_tail: list[str] = []
        self._stderr_task: asyncio.Task[None] | None = None

    # -- lifecycle --------------------------------------------------------- #

    @property
    def command(self) -> list[str]:
        return list(self._command)

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc else None

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def returncode(self) -> int | None:
        return self._proc.returncode if self._proc else None

    def stderr_tail(self) -> str:
        return "".join(self._stderr_tail)

    async def start(self) -> None:
        """Spawn the process. Idempotent."""
        if self.is_running():
            return
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self._command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self._cwd),
                env=self._env,
                limit=STREAM_LIMIT,
                # Own process group, so cancelling a turn signals the agent and
                # its children without ever reaching Jarvis itself.
                start_new_session=True,
            )
        except (OSError, ValueError) as exc:
            raise ProcessExited(None, str(exc)) from exc

        self._stderr_task = asyncio.create_task(self._drain_stderr(), name="executor:stderr")

    async def stop(self) -> None:
        """Terminate the process, escalating to SIGKILL if it ignores SIGTERM."""
        proc = self._proc
        if proc is None:
            return

        if proc.returncode is None:
            self._signal_group(signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), timeout=TERMINATE_GRACE_S)
            except TimeoutError:
                logger.warning("pid %s ignored SIGTERM, sending SIGKILL", proc.pid)
                self._signal_group(signal.SIGKILL)
                with contextlib.suppress(Exception):
                    await proc.wait()

        if self._stderr_task is not None:
            self._stderr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._stderr_task
            self._stderr_task = None

        # Closing the transport avoids "subprocess is still running" warnings at
        # interpreter shutdown.
        with contextlib.suppress(Exception):
            if proc.stdin is not None and not proc.stdin.is_closing():
                proc.stdin.close()

    def interrupt(self) -> None:
        """Send SIGINT to the process group, the usual "cancel this turn" signal."""
        if self.is_running():
            self._signal_group(signal.SIGINT)

    def _signal_group(self, sig: signal.Signals) -> None:
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return
        try:
            # start_new_session made the child a group leader, so pid == pgid.
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            with contextlib.suppress(ProcessLookupError):
                proc.send_signal(sig)

    async def wait(self) -> int:
        if self._proc is None:
            raise ProcessExited(None, "process was never started")
        return await self._proc.wait()

    # -- io ---------------------------------------------------------------- #

    async def write_line(self, data: str) -> None:
        """Write one newline-terminated line to stdin.

        Raises:
            ProcessExited: the process is gone, so the write cannot be delivered.
        """
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise ProcessExited(self.returncode, self.stderr_tail())
        try:
            proc.stdin.write(data.encode("utf-8") + b"\n")
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ProcessExited(self.returncode, self.stderr_tail()) from exc

    def close_stdin(self) -> None:
        """Signal end-of-input. Some agents only finish a turn once stdin closes."""
        proc = self._proc
        if proc is not None and proc.stdin is not None and not proc.stdin.is_closing():
            with contextlib.suppress(Exception):
                proc.stdin.close()

    async def lines(self) -> AsyncIterator[str]:
        """Yield stdout lines until the process closes it.

        Over-long lines are returned rather than raised on: a huge tool result is
        the agent working normally, not a protocol violation.
        """
        proc = self._proc
        if proc is None or proc.stdout is None:
            raise ProcessExited(self.returncode, "process was never started")

        while True:
            try:
                raw = await proc.stdout.readline()
            except ValueError:
                # Line exceeded STREAM_LIMIT; salvage what was buffered.
                logger.warning("stdout line exceeded %d bytes; truncated", STREAM_LIMIT)
                continue
            if not raw:
                return
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line:
                yield line

    async def _drain_stderr(self) -> None:
        """Keep stderr drained so a chatty agent cannot deadlock on a full pipe."""
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        while True:
            raw = await proc.stderr.readline()
            if not raw:
                return
            text = raw.decode("utf-8", errors="replace")
            logger.debug("stderr: %s", text.rstrip())
            self._stderr_tail.append(text)
            # Bounded: only the tail matters for diagnosing a failed start.
            if len(self._stderr_tail) > 50:
                del self._stderr_tail[0]

    async def __aenter__(self) -> Executor:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()
