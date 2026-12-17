"""LocalBox: runs commands directly on the host (no VM isolation).

For deployments where Tart is not available (Linux NAS) or when the user wants
commands to run on the machine hosting airlie. No isolation: commands run as
the airlie server user. The subprocesses get the safe host variables
(`protocol.SAFE_ENV`) plus whatever the caller passes as `env` — never the
whole host environment — and their output is pumped through a cap
(`protocol.OUTPUT_MAX`), the rest read and dropped, as the Box contract says.
There is no image to clone (`create` makes the workspace only): the session's
`seed` (boxes.transit) puts the repository in, as a git bundle over `exec`,
into the recipe's workdir."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from airlie.boxes.protocol import OUTPUT_MAX, SAFE_ENV, BackendMissing, ExecResult, Network
from airlie.boxes.tart import _feed  # the same stdin mechanics, not a fork of them
from airlie.subproc import DRAIN_S, kill_group, started


def safe_env() -> dict[str, str]:
    """The host environment a LocalBox command gets: the safe variables and nothing of serve's own
    (keys, tokens), mirroring how `tart_env()` filters for TartBox."""
    return {k: v for k, v in os.environ.items() if k in SAFE_ENV}


class LocalBox:
    """A Box that runs commands directly on the host using asyncio subprocesses."""

    def __init__(self, name: str, *, workdir: Path | None = None) -> None:
        self.name = name
        self._workdir = workdir or Path(tempfile.gettempdir()) / f"airlie-{name}"
        self._created = False
        self._inflight = 0
        """Commands running right now: `rename` refuses while it is over zero."""

    async def exists(self) -> bool:
        return self._workdir.exists()

    async def running(self) -> bool:
        # LocalBox is always "running" (no VM lifecycle)
        return True

    async def create(self, image: str, *, cpus: int, memory_gb: float, disk_gb: int) -> None:
        """Create the workspace directory. There is no image to clone here: the session's `seed`
        (boxes.transit) puts the repository in, as a git bundle over `exec`, into the recipe's workdir."""
        if self._created:
            return
        self._workdir.mkdir(parents=True, exist_ok=True)
        self._created = True

    async def boot(self, *, network: Network, timeout_s: float) -> None:
        """No-op for LocalBox (no VM to boot)."""
        pass

    async def _spawn(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: str | None,
        stdin: bytes | None,
        merged: bool,
    ) -> asyncio.subprocess.Process:
        """The process argv starts, or BackendMissing when its program is not there. Another spawn
        failure (a bad cwd, a refused fork) is raised: the caller answers it, as a tool call's."""
        try:
            return await started(
                asyncio.create_subprocess_exec(
                    *argv,
                    cwd=cwd or str(self._workdir),
                    stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT if merged else asyncio.subprocess.PIPE,
                    env={**safe_env(), **dict(env)},
                    start_new_session=True,  # its own process group: killpg reaches what it starts
                )
            )
        except FileNotFoundError as e:
            raise BackendMissing(f"command not found: {argv[0]}") from e

    async def _run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: str | None,
        stdin: bytes | None,
        timeout_s: float,
        limit: int,
        merged: bool,
    ) -> tuple[int | None, bytearray, bytearray]:
        """Run argv and pump its streams: each kept up to `limit` bytes, the rest read and dropped so the
        command is never blocked. (rc, stdout, stderr); on a timeout rc is None and the two are what the
        command had written by then, with a note on the exec side. A cancelled caller kills what the
        command started and nothing lives on. A stream that crosses `limit` ends the command at once (its
        group is killed and the pumps drain what is left): a refused stream must not leave the command
        writing to a pipe nobody reads — a `yes` would run forever otherwise."""
        self._inflight += 1
        try:
            proc = await self._spawn(argv, env=env, cwd=cwd, stdin=stdin, merged=merged)
            out, err = bytearray(), bytearray()
            crossed = asyncio.Event()

            async def capped(stream: asyncio.StreamReader | None, into: bytearray) -> None:
                # keep up to `limit` bytes; the rest is read and dropped. When the cap fills, the command
                # is ended at once (the watcher kills its group): a refused stream must not leave it
                # writing to a pipe nobody reads — a `yes` would run forever otherwise.
                while stream is not None and not crossed.is_set():
                    chunk = await stream.read(65536)
                    if not chunk:
                        return
                    room = limit - len(into)
                    if room <= 0:
                        crossed.set()
                        return
                    into += chunk[:room]
                    if len(into) >= limit:
                        crossed.set()
                        return

            async def watch() -> None:
                await crossed.wait()
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)

            watch_task = asyncio.create_task(watch())
            pumps = [capped(proc.stdout, out), capped(proc.stderr, err)]
            if stdin is not None:
                pumps.append(_feed(proc, stdin))
            work = asyncio.gather(*pumps, proc.wait())
            racing: set[asyncio.Future[Any]] = {work, watch_task}
            try:
                done, _ = await asyncio.wait(racing, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
                if work not in done:  # the cap crossed: the command is being killed, then drained
                    with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                        await asyncio.wait_for(work, DRAIN_S)
                    return None, out, err
                await work  # the command ended on its own: its result is final
            except TimeoutError:
                # kill the group, then let the pumps read what is left in the pipes, so the partial output
                # is kept (as TartBox's RealRunner does)
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(work, DRAIN_S)
                return None, out, err
            except BaseException:  # cancelled: nothing it started may outlive its caller
                work.cancel()
                await kill_group(proc)
                raise
            finally:
                watch_task.cancel()
                # close the transport now, while the loop is still alive: a killed command's transport
                # left to garbage collection calls close() on whatever loop runs last — once that loop is
                # closed, __del__ raises "Event loop is closed" (an unraisable that surfaces in tests).
                transport = getattr(proc, "_transport", None)
                if transport is not None:
                    transport.close()
            return proc.returncode, out, err
        finally:
            self._inflight -= 1

    async def exec(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] = {},  # noqa: B006 - never mutated
        cwd: str | None = None,
        stdin: bytes | None = None,
        timeout_s: float = 120.0,
    ) -> ExecResult:
        """Run a command in the workspace directory."""
        rc, out, err = await self._run(
            argv, env=env, cwd=cwd, stdin=stdin, timeout_s=timeout_s, limit=OUTPUT_MAX, merged=True
        )
        text = (out + err).decode("utf-8", errors="replace")
        if rc is None:
            note = f"error: command timed out after {timeout_s:g}s"
            return ExecResult(None, f"{text}\n{note}" if text.strip() else note)
        return ExecResult(rc, text)

    async def exec_bytes(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        stdin: bytes | None = None,
        timeout_s: float = 120.0,
        max_bytes: int = OUTPUT_MAX,
    ) -> tuple[int | None, bytes]:
        """stdout on success; when the command fails (or times out) its stderr instead. The pump keeps one
        byte more than `max_bytes`, so a stream over it is told apart from one exactly at it and refused,
        never cut."""
        rc, out, err = await self._run(
            argv, env={}, cwd=cwd, stdin=stdin, timeout_s=timeout_s, limit=max_bytes + 1, merged=False
        )
        if len(out) > max_bytes or len(err) > max_bytes:
            return None, f"output over {max_bytes} bytes".encode()
        return rc, bytes(out) if rc == 0 else bytes(err)

    async def stop(self) -> None:
        """No-op for LocalBox (no VM to stop)."""
        pass

    async def rename(self, new_name: str) -> None:
        """Rename the workspace directory. Refused while a command runs in it: its working directory
        would move underneath it."""
        if self._inflight:
            raise RuntimeError(f"cannot rename {self.name} while commands are running in its workspace")
        new_workdir = self._workdir.parent / f"airlie-{new_name}"
        if self._workdir.exists():
            shutil.move(str(self._workdir), str(new_workdir))
        self._workdir = new_workdir
        self.name = new_name

    async def delete(self) -> None:
        """Remove the workspace directory."""
        if self._inflight:
            raise RuntimeError(f"cannot delete {self.name} while commands are running in its workspace")
        if self._workdir.exists():
            shutil.rmtree(self._workdir)
        self._created = False
