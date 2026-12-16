"""LocalBox: runs commands directly on the host (no VM isolation).

For deployments where Tart is not available (Linux NAS) or when the user wants
commands to run on the machine hosting airlie. No isolation: commands run as
the airlie server user.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from airlie.boxes.protocol import OUTPUT_MAX, BackendMissing, ExecResult, Network


class LocalBox:
    """A Box that runs commands directly on the host using asyncio subprocesses."""

    def __init__(self, name: str, *, workdir: Path | None = None) -> None:
        self.name = name
        self._workdir = workdir or Path(tempfile.gettempdir()) / f"airlie-{name}"
        self._created = False

    async def exists(self) -> bool:
        return self._workdir.exists()

    async def running(self) -> bool:
        # LocalBox is always "running" (no VM lifecycle)
        return True

    async def create(self, image: str, *, cpus: int, memory_gb: float, disk_gb: int) -> None:
        """Create the workspace directory and clone the repo."""
        if self._created:
            return
        self._workdir.mkdir(parents=True, exist_ok=True)
        self._created = True

    async def boot(self, *, network: Network, timeout_s: float) -> None:
        """No-op for LocalBox (no VM to boot)."""
        pass

    async def exec(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] = {},
        cwd: str | None = None,
        stdin: bytes | None = None,
        timeout_s: float = 120.0,
    ) -> ExecResult:
        """Run a command in the workspace directory."""
        actual_cwd = cwd or str(self._workdir)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=actual_cwd,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env={**dict(__import__("os").environ), **dict(env)},
            )
            stdout, _ = await asyncio.wait_for(
                proc.communicate(input=stdin),
                timeout=timeout_s,
            )
            output = stdout.decode("utf-8", errors="replace")[:OUTPUT_MAX]
            return ExecResult(rc=proc.returncode, output=output)
        except TimeoutError:
            proc.kill()
            return ExecResult(rc=None, output="command timed out")
        except FileNotFoundError as e:
            raise BackendMissing(f"command not found: {argv[0]}") from e
        except Exception as e:
            return ExecResult(rc=None, output=str(e))

    async def exec_bytes(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        stdin: bytes | None = None,
        timeout_s: float = 120.0,
        max_bytes: int = OUTPUT_MAX,
    ) -> tuple[int | None, bytes]:
        """Run a command and return raw bytes."""
        actual_cwd = cwd or str(self._workdir)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=actual_cwd,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(input=stdin),
                timeout=timeout_s,
            )
            if proc.returncode == 0:
                return (proc.returncode, stdout[:max_bytes])
            return (proc.returncode, stderr[:max_bytes])
        except TimeoutError:
            proc.kill()
            return (None, b"command timed out")
        except FileNotFoundError as e:
            raise BackendMissing(f"command not found: {argv[0]}") from e

    async def stop(self) -> None:
        """No-op for LocalBox (no VM to stop)."""
        pass

    async def rename(self, new_name: str) -> None:
        """Rename the workspace directory."""
        new_workdir = self._workdir.parent / f"airlie-{new_name}"
        if self._workdir.exists():
            shutil.move(str(self._workdir), str(new_workdir))
        self._workdir = new_workdir
        self.name = new_name

    async def delete(self) -> None:
        """Remove the workspace directory."""
        if self._workdir.exists():
            shutil.rmtree(self._workdir)
        self._created = False
