"""A stand-in box for a device chat. File and command tools talk to the Mac directly and never exec here."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from airlie.boxes.protocol import ExecResult, Network
from airlie.engine.types import EngineError


class DeviceBox:
    def __init__(self, name: str, hub: object | None = None) -> None:
        self.name = name
        self.hub = hub
        self.said_yes: Callable[..., bool] | None = None

    async def exists(self) -> bool:
        return True

    async def running(self) -> bool:
        return True

    async def create(self, image: str, *, cpus: int, memory_gb: float, disk_gb: int) -> None:
        raise EngineError("a Mac chat has no VM")

    async def boot(self, *, network: Network, timeout_s: float) -> None:
        return None

    async def exec(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] = {},  # noqa: B006
        cwd: str | None = None,
        stdin: bytes | None = None,
        timeout_s: float = 120.0,
    ) -> ExecResult:
        raise EngineError("a Mac chat runs commands on the Mac, not through a VM")

    async def exec_bytes(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        stdin: bytes | None = None,
        timeout_s: float = 120.0,
        max_bytes: int = 4 * 1024 * 1024,
    ) -> tuple[int | None, bytes]:
        raise EngineError("a Mac chat runs commands on the Mac, not through a VM")

    async def stop(self) -> None:
        return None

    async def rename(self, new_name: str) -> None:
        self.name = new_name

    async def delete(self) -> None:
        return None
