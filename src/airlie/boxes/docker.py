"""DockerBox: the Box seam on Docker containers, reached through Portainer's Docker API proxy.

Airlie never talks to a Docker socket. Portainer is the control plane: each call is
`{url}/api/endpoints/{id}/docker/...` with `X-API-Key`. A chat is one container; a recipe image
is a committed Docker image of the same name Tart would give a cached VM.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import tarfile
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Protocol
from urllib.parse import quote

import httpx

from airlie.boxes.protocol import OUTPUT_MAX, BackendMissing, BoxUnavailable, ExecResult, Network
from airlie.boxes.tart import HOSTS_BEGIN, HOSTS_END, HOSTS_SCRIPT, dns_resolve

MISSING = (
    "Portainer is not configured for boxes.backend docker: set boxes.portainer.url and "
    "boxes.portainer.endpoint_id, and put the Portainer API token in PORTAINER_API_KEY "
    "(or boxes.portainer.api_key_env)"
)
PREPARE = (
    "id -u admin >/dev/null 2>&1 || useradd -m -s /bin/bash admin; "
    "mkdir -p /home/admin/work && chown -R admin:admin /home/admin; "
    "command -v git >/dev/null 2>&1 || "
    "(apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "
    "git ca-certificates)"
)
"""Ubuntu's image has neither git nor the recipe's admin user; Tart's base image already does.
Prepared on create, while the container still has the bridge network."""


def demux(raw: bytes) -> tuple[bytes, bytes]:
    """Docker's multiplexed exec stream: 8-byte frames (stream, three zero bytes, big-endian size)."""
    out, err = bytearray(), bytearray()
    i = 0
    while i + 8 <= len(raw):
        kind = raw[i]
        size = int.from_bytes(raw[i + 4 : i + 8], "big")
        i += 8
        chunk = raw[i : i + size]
        i += size
        if kind == 2:
            err += chunk
        else:
            out += chunk
    return bytes(out), bytes(err)


def image_ref(image: str) -> tuple[str, str]:
    """`(fromImage, tag)` for Docker's pull query. A digest stays on fromImage; a missing tag is latest."""
    if "@" in image:
        return image, ""
    name, sep, tag = image.rpartition(":")
    if sep and "/" not in tag:
        return name, tag
    return image, "latest"


def network_mode(network: Network) -> str:
    """off is no network; open and allow_list use the bridge. Docker has no softnet, so allow_list
    writes the allowed names into /etc/hosts and does not filter other addresses."""
    return "none" if network.mode == "off" else "bridge"


class DockerAPI(Protocol):
    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: Mapping[str, Any] | None = None,
        timeout_s: float = 60.0,
    ) -> tuple[int, bytes]: ...

    async def exec_stream(
        self,
        exec_id: str,
        *,
        stdin: bytes | None,
        timeout_s: float,
        limit: int,
    ) -> tuple[int | None, bytes, bytes]: ...

    async def put_archive(
        self, container: str, path: str, archive: bytes, *, timeout_s: float = 60.0
    ) -> None: ...


class PortainerAPI:
    """Portainer's Docker proxy for one endpoint. The API token is read from the environment at call
    time and never stored on the instance or written to a log."""

    def __init__(
        self,
        url: str,
        endpoint_id: int,
        *,
        api_key_env: str = "PORTAINER_API_KEY",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base = url.rstrip("/")
        self._endpoint = endpoint_id
        self._api_key_env = api_key_env
        self._client = client

    def _key(self) -> str:
        key = os.environ.get(self._api_key_env, "")
        if not key:
            raise BackendMissing(MISSING)
        return key

    def _headers(self) -> dict[str, str]:
        return {"X-API-Key": self._key()}

    def _docker(self, path: str) -> str:
        return f"{self._base}/api/endpoints/{self._endpoint}/docker{path}"

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: Mapping[str, Any] | None = None,
        timeout_s: float = 60.0,
    ) -> tuple[int, bytes]:
        client = self._client or httpx.AsyncClient(timeout=timeout_s)
        own = self._client is None
        try:
            for attempt in range(3):
                try:
                    response = await client.request(
                        method,
                        self._docker(path),
                        params=dict(params or {}),
                        json=None if json_body is None else dict(json_body),
                        headers=self._headers(),
                        timeout=timeout_s,
                    )
                    break
                except httpx.ConnectError as e:
                    if attempt == 2:
                        raise BoxUnavailable(f"Portainer did not answer {method} {path}: {e}") from e
                    await asyncio.sleep(0.2 * (attempt + 1))
                except httpx.HTTPError as e:
                    raise BoxUnavailable(f"Portainer did not answer {method} {path}: {e}") from e
            return response.status_code, response.content
        finally:
            if own:
                await client.aclose()

    async def exec_stream(
        self,
        exec_id: str,
        *,
        stdin: bytes | None,
        timeout_s: float,
        limit: int,
    ) -> tuple[int | None, bytes, bytes]:
        """Start an exec and demux stdout/stderr. Portainer does not answer a hijacked `Upgrade: tcp`
        exec, so this is an ordinary POST; stdin is staged in a file by the caller instead."""
        if stdin:
            raise BoxUnavailable("Portainer exec cannot carry stdin; stage it in a file first")
        try:
            status, raw = await self.request(
                "POST",
                f"/exec/{quote(exec_id)}/start",
                json_body={"Detach": False, "Tty": False},
                timeout_s=timeout_s,
            )
        except BoxUnavailable as e:
            if isinstance(e.__cause__, httpx.TimeoutException):
                return None, b"", b""
            raise
        if status not in (200, 101):
            raise BoxUnavailable(f"Portainer exec start failed ({status})")
        out, err = demux(raw)
        return 0, out[: limit + 1], err[: limit + 1]

    async def put_archive(
        self, container: str, path: str, archive: bytes, *, timeout_s: float = 60.0
    ) -> None:
        """Extract the tar `archive` into `path` inside `container`."""
        client = self._client or httpx.AsyncClient(timeout=timeout_s)
        own = self._client is None
        try:
            try:
                response = await client.put(
                    self._docker(f"/containers/{quote(container)}/archive"),
                    params={"path": path},
                    content=archive,
                    headers={**self._headers(), "Content-Type": "application/x-tar"},
                    timeout=timeout_s,
                )
            except httpx.HTTPError as e:
                raise BoxUnavailable(f"Portainer did not accept an archive for {container}: {e}") from e
        finally:
            if own:
                await client.aclose()
        if response.status_code != 200:
            detail = response.content.decode("utf-8", "replace").strip()[:500]
            raise BoxUnavailable(
                f"Portainer archive for {container} failed ({response.status_code}): {detail}"
            )


def stdin_archive(name: str, data: bytes) -> bytes:
    """A tar holding one file `name` with `data`, for `put_archive`."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mode = 0o600
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class DockerBox:
    def __init__(
        self,
        name: str,
        api: DockerAPI,
        *,
        resolve: Callable[[str], Awaitable[list[str]]] = dns_resolve,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], float] = time.monotonic,
        poll_s: float = 0.5,
    ) -> None:
        self.name = name
        self._api = api
        self._resolve = resolve
        self._sleep = sleep
        self._now = now
        self._poll_s = poll_s
        self._hosts: dict[str, list[str]] = {}

    async def _call(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: Mapping[str, Any] | None = None,
        timeout_s: float = 60.0,
        ok: tuple[int, ...] = (200, 201, 204),
        missing_ok: bool = False,
    ) -> tuple[int, bytes]:
        status, body = await self._api.request(
            method, path, params=params, json_body=json_body, timeout_s=timeout_s
        )
        if missing_ok and status == 404:
            return status, body
        if status not in ok:
            detail = body.decode("utf-8", "replace").strip()[:500]
            raise BoxUnavailable(f"docker {method} {path} failed ({status}): {detail}")
        return status, body

    async def _inspect_container(self) -> dict[str, Any] | None:
        status, body = await self._call("GET", f"/containers/{quote(self.name)}/json", missing_ok=True)
        if status == 404:
            return None
        data = json.loads(body)
        return data if isinstance(data, dict) else None

    async def _image_exists(self, name: str) -> bool:
        for ref in (name, f"{name}:latest"):
            status, _ = await self._call("GET", f"/images/{quote(ref, safe='')}/json", missing_ok=True)
            if status != 404:
                return True
        return False

    async def exists(self) -> bool:
        return await self._inspect_container() is not None or await self._image_exists(self.name)

    async def running(self) -> bool:
        info = await self._inspect_container()
        state = info.get("State") if info else None
        return bool(isinstance(state, dict) and state.get("Running"))

    async def _ensure_image(self, image: str) -> None:
        if await self._image_exists(image):
            return
        source, tag = image_ref(image)
        params = {"fromImage": source}
        if tag:
            params["tag"] = tag
        status, body = await self._api.request("POST", "/images/create", params=params, timeout_s=3600.0)
        if status not in (200, 201):
            detail = body.decode("utf-8", "replace").strip()[:500]
            raise BoxUnavailable(f"could not pull {image} ({status}): {detail}")
        if b'"error"' in body or b'"errorDetail"' in body:
            raise BoxUnavailable(f"could not pull {image}: {body.decode('utf-8', 'replace')[-500:]}")
        if not await self._image_exists(image):
            raise BoxUnavailable(f"could not pull {image}: the image is still missing")

    async def create(self, image: str, *, cpus: int, memory_gb: float, disk_gb: int) -> None:
        del disk_gb  # Docker disk quotas are not portable across the engines Portainer manages
        if await self._inspect_container() is not None:
            return
        await self._ensure_image(image)
        await self._call(
            "POST",
            "/containers/create",
            params={"name": self.name},
            json_body={
                "Image": image,
                "Cmd": ["sleep", "infinity"],
                "Labels": {"airlie.box": "1", "airlie.network": "bridge"},
                "HostConfig": {
                    "Memory": int(memory_gb * 1024**3),
                    "NanoCpus": int(cpus * 1_000_000_000),
                    "NetworkMode": "bridge",
                    "RestartPolicy": {"Name": "no"},
                },
            },
        )
        await self._start()
        await self._answering(60.0)
        prepared = await self.exec(["sh", "-c", PREPARE], timeout_s=600.0)
        if prepared.rc != 0:
            raise BoxUnavailable(f"could not prepare {self.name}: {prepared.output.strip()}")
        await self.stop()

    async def _start(self) -> None:
        await self._call("POST", f"/containers/{quote(self.name)}/start", ok=(204, 304))

    async def _recreate(self, mode: str) -> None:
        """NetworkMode is fixed at create. Commit the filesystem, replace the container, keep the name."""
        info = await self._inspect_container()
        if info is None:
            raise BoxUnavailable(f"container {self.name} is gone")
        if await self.running():
            await self.stop()
        image = f"airlie-box-{self.name}"
        await self._call(
            "POST",
            "/commit",
            params={"container": self.name, "repo": image, "tag": "latest"},
        )
        raw_host = info.get("HostConfig")
        host: dict[str, Any] = raw_host if isinstance(raw_host, dict) else {}
        memory = int(host.get("Memory") or 0)
        nano = int(host.get("NanoCpus") or 0)
        await self._call("DELETE", f"/containers/{quote(self.name)}", params={"force": "true"})
        host_config: dict[str, Any] = {"NetworkMode": mode, "RestartPolicy": {"Name": "no"}}
        if memory:
            host_config["Memory"] = memory
        if nano:
            host_config["NanoCpus"] = nano
        await self._call(
            "POST",
            "/containers/create",
            params={"name": self.name},
            json_body={
                "Image": f"{image}:latest",
                "Cmd": ["sleep", "infinity"],
                "Labels": {"airlie.box": "1", "airlie.network": mode},
                "HostConfig": host_config,
            },
        )

    async def boot(self, *, network: Network, timeout_s: float) -> None:
        info = await self._inspect_container()
        if info is None:
            raise BoxUnavailable(f"container {self.name} does not exist")
        wanted = network_mode(network)
        raw_config = info.get("Config")
        config: dict[str, Any] = raw_config if isinstance(raw_config, dict) else {}
        raw_labels = config.get("Labels")
        labels: dict[str, Any] = raw_labels if isinstance(raw_labels, dict) else {}
        raw_host = info.get("HostConfig")
        host: dict[str, Any] = raw_host if isinstance(raw_host, dict) else {}
        current = labels.get("airlie.network") or host.get("NetworkMode") or "bridge"
        if current != wanted:
            await self._recreate(wanted)
        if not await self.running():
            await self._start()
        await self._answering(timeout_s)
        if network.mode == "allow_list":
            await self._write_hosts(network)

    async def _answering(self, timeout_s: float) -> None:
        deadline = self._now() + timeout_s
        while True:
            left = deadline - self._now()
            if left <= 0:
                raise BoxUnavailable(f"{self.name} did not answer within {timeout_s:g}s")
            result = await self.exec(["true"], timeout_s=max(1.0, min(10.0, left)))
            if result.rc == 0:
                return
            if not await self.running():
                raise BoxUnavailable(f"{self.name} stopped before it answered")
            await self._sleep(self._poll_s)

    async def _write_hosts(self, network: Network) -> None:
        self._hosts = {}
        for entry in network.allow:
            if "/" in entry:
                continue
            try:
                found = await self._resolve(entry)
            except Exception as e:
                raise BoxUnavailable(f"allowed host {entry} did not resolve: {e!r}") from e
            if not found:
                raise BoxUnavailable(f"allowed host {entry} did not resolve: no IPv4 address")
            self._hosts[entry] = found
        lines = [f"{c.split('/')[0]} {host}" for host, found in self._hosts.items() for c in found]
        if not lines:
            return
        block = "\n".join([HOSTS_BEGIN, *lines, HOSTS_END]) + "\n"
        res = await self.exec(
            ["sh", "-c", HOSTS_SCRIPT],
            env={"PATH": "/usr/local/bin:/usr/bin:/bin"},
            stdin=block.encode(),
            timeout_s=30.0,
        )
        if res.rc != 0:
            raise BoxUnavailable(
                f"could not write the allowed hosts into {self.name}'s /etc/hosts: {res.output}"
            )

    async def _exec_id(
        self,
        argv: Sequence[str],
        env: Mapping[str, str],
        cwd: str | None,
        *,
        stdin: bool,
    ) -> str:
        payload: dict[str, Any] = {
            "AttachStdout": True,
            "AttachStderr": True,
            "AttachStdin": stdin,
            "Cmd": list(argv),
            "Tty": False,
        }
        if env:
            payload["Env"] = [f"{k}={v}" for k, v in env.items()]
        if cwd:
            payload["WorkingDir"] = cwd
        _, body = await self._call("POST", f"/containers/{quote(self.name)}/exec", json_body=payload)
        data = json.loads(body)
        exec_id = data.get("Id") if isinstance(data, dict) else None
        if not isinstance(exec_id, str) or not exec_id:
            raise BoxUnavailable(f"docker exec create for {self.name} returned no id")
        return exec_id

    async def _run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: str | None,
        stdin: bytes | None,
        timeout_s: float,
        limit: int,
    ) -> tuple[int | None, bytes, bytes]:
        staged: str | None = None
        if stdin is not None:
            staged = f"airlie-stdin-{uuid.uuid4().hex}"
            await self._api.put_archive(self.name, "/tmp", stdin_archive(staged, stdin), timeout_s=timeout_s)
            argv = ["sh", "-c", 'f=$1; shift; exec "$@" < "$f"', "airlie-stdin", f"/tmp/{staged}", *argv]
        try:
            exec_id = await self._exec_id(argv, env, cwd, stdin=False)
            rc, out, err = await self._api.exec_stream(exec_id, stdin=None, timeout_s=timeout_s, limit=limit)
        finally:
            if staged is not None:
                cleanup = await self._exec_id(["rm", "-f", f"/tmp/{staged}"], {}, None, stdin=False)
                await self._api.exec_stream(cleanup, stdin=None, timeout_s=30.0, limit=1024)
        deadline = self._now() + timeout_s
        info: Any = {}
        while True:
            _, inspected = await self._call("GET", f"/exec/{quote(exec_id)}/json", missing_ok=True)
            try:
                info = json.loads(inspected) if inspected else {}
            except json.JSONDecodeError:
                info = {}
            if rc is None or not (isinstance(info, dict) and info.get("Running")):
                break
            if self._now() >= deadline:
                return None, out, err
            await self._sleep(self._poll_s)
        exit_code = info.get("ExitCode") if isinstance(info, dict) else None
        if rc is None:
            return None, out, err
        return (int(exit_code) if isinstance(exit_code, int) else rc), out, err

    async def exec(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] = {},  # noqa: B006 - never mutated
        cwd: str | None = None,
        stdin: bytes | None = None,
        timeout_s: float = 120.0,
    ) -> ExecResult:
        rc, out, err = await self._run(
            argv, env=env, cwd=cwd, stdin=stdin, timeout_s=timeout_s, limit=OUTPUT_MAX
        )
        text = (out + err).decode("utf-8", "replace")
        if rc is None:
            note = f"error: command timed out after {timeout_s:g}s"
            return ExecResult(None, f"{text}\n{note}" if text else note)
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
        rc, out, err = await self._run(
            argv, env={}, cwd=cwd, stdin=stdin, timeout_s=timeout_s, limit=max_bytes + 1
        )
        if len(out) > max_bytes or len(err) > max_bytes:
            return None, f"output over {max_bytes} bytes".encode()
        return rc, out if rc == 0 else err

    async def stop(self) -> None:
        if await self._inspect_container() is None:
            return
        await self.exec(["sync"], timeout_s=20.0)
        await self._call(
            "POST",
            f"/containers/{quote(self.name)}/stop",
            params={"t": "20"},
            ok=(204, 304),
            missing_ok=True,
        )

    async def rename(self, new_name: str) -> None:
        """Commit the stopped container as a Docker image named `new_name`, then drop the container.
        Images.ensure treats that name as the cached image; a later chat creates a new container from it."""
        if await self.running():
            await self.stop()
        if await self._inspect_container() is None:
            raise BoxUnavailable(f"container {self.name} does not exist")
        await self._call(
            "POST", "/commit", params={"container": self.name, "repo": new_name, "tag": "latest"}
        )
        await self._call("DELETE", f"/containers/{quote(self.name)}", params={"force": "true"})
        self.name = new_name

    async def rename_container(self, new_name: str) -> None:
        """Rename this container in place, keeping its filesystem."""
        await self._call(
            "POST",
            f"/containers/{quote(self.name)}/rename",
            params={"name": new_name},
            ok=(204,),
        )
        self.name = new_name

    async def delete(self) -> None:
        if await self.running():
            await self.stop()
        await self._call(
            "DELETE",
            f"/containers/{quote(self.name)}",
            params={"force": "true"},
            missing_ok=True,
        )
        await self._call("DELETE", f"/images/{quote(self.name, safe='')}", missing_ok=True)
        await self._call(
            "DELETE",
            f"/images/{quote(f'airlie-box-{self.name}:latest', safe='')}",
            missing_ok=True,
        )


def docker_box(name: str, url: str, endpoint_id: int, api_key_env: str) -> DockerBox:
    return DockerBox(name, PortainerAPI(url, endpoint_id, api_key_env=api_key_env))
