"""An in-memory Docker API for DockerBox tests: no Portainer, no daemon."""

from __future__ import annotations

import io
import json
import tarfile
from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote


class FakeDockerAPI:
    def __init__(self) -> None:
        self.images: set[str] = set()
        self.containers: dict[str, dict[str, Any]] = {}
        self.execs: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []
        self.pulls: list[str] = []
        self._exec_n = 0
        self.stdout = b""
        self.stderr = b""
        self.exit_code = 0
        self.hang = False

    def _image_key(self, ref: str) -> str:
        ref = unquote(ref)
        return ref[: -len(":latest")] if ref.endswith(":latest") else ref

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: Mapping[str, Any] | None = None,
        timeout_s: float = 60.0,
    ) -> tuple[int, bytes]:
        del timeout_s
        params = dict(params or {})
        self.calls.append((method, path))
        if method == "GET" and path.startswith("/images/") and path.endswith("/json"):
            ref = path[len("/images/") : -len("/json")]
            key = self._image_key(ref)
            if key in self.images or unquote(ref) in self.images:
                return 200, b"{}"
            return 404, b'{"message":"no such image"}'
        if method == "POST" and path == "/images/create":
            source = params.get("fromImage", "")
            tag = params.get("tag", "")
            ref = f"{source}:{tag}" if tag else source
            self.images.add(source)
            self.images.add(ref)
            self.pulls.append(ref)
            return 200, b'{"status":"pulled"}\n'
        if method == "POST" and path == "/containers/create":
            name = params["name"]
            body = dict(json_body or {})
            labels = dict(body.get("Labels") or {})
            host = dict(body.get("HostConfig") or {})
            self.containers[name] = {
                "Image": body.get("Image"),
                "Running": False,
                "Labels": labels,
                "HostConfig": host,
                "Memory": host.get("Memory"),
                "NanoCpus": host.get("NanoCpus"),
            }
            return 201, json.dumps({"Id": name}).encode()
        if method == "GET" and path.startswith("/containers/") and path.endswith("/json"):
            name = unquote(path[len("/containers/") : -len("/json")])
            found = self.containers.get(name)
            if found is None:
                return 404, b'{"message":"no such container"}'
            return 200, json.dumps(
                {
                    "State": {"Running": found["Running"]},
                    "Config": {"Labels": found["Labels"], "Image": found["Image"]},
                    "HostConfig": found["HostConfig"],
                }
            ).encode()
        if method == "POST" and path.endswith("/start") and path.startswith("/containers/"):
            name = unquote(path[len("/containers/") : -len("/start")])
            if name not in self.containers:
                return 404, b"{}"
            self.containers[name]["Running"] = True
            return 204, b""
        if method == "POST" and path.endswith("/stop") and path.startswith("/containers/"):
            name = unquote(path[len("/containers/") : -len("/stop")])
            if name not in self.containers:
                return 404, b"{}"
            self.containers[name]["Running"] = False
            return 204, b""
        if method == "POST" and path.endswith("/exec") and path.startswith("/containers/"):
            name = unquote(path[len("/containers/") : -len("/exec")])
            if name not in self.containers or not self.containers[name]["Running"]:
                return 409, b'{"message":"container is not running"}'
            self._exec_n += 1
            exec_id = f"exec-{self._exec_n}"
            body = dict(json_body or {})
            cmd = list(body.get("Cmd") or [])
            staged: bytes | None = None
            if len(cmd) >= 5 and cmd[:4] == ["sh", "-c", 'f=$1; shift; exec "$@" < "$f"', "airlie-stdin"]:
                files = self.containers[name].get("files") or {}
                staged = files.get(cmd[4])
                body["Cmd"] = cmd[5:]
            if len(cmd) == 3 and cmd[:2] == ["rm", "-f"] and str(cmd[2]).startswith("/tmp/airlie-stdin-"):
                (self.containers[name].get("files") or {}).pop(cmd[2], None)
            self.execs[exec_id] = {"container": name, "body": body, "Running": False, "staged": staged}
            return 201, json.dumps({"Id": exec_id}).encode()
        if method == "GET" and path.startswith("/exec/") and path.endswith("/json"):
            exec_id = unquote(path[len("/exec/") : -len("/json")])
            found = self.execs.get(exec_id)
            if found is None:
                return 404, b"{}"
            payload = {"Running": self.hang, "ExitCode": None if self.hang else self.exit_code}
            return 200, json.dumps(payload).encode()
        if method == "POST" and path == "/commit":
            container = params["container"]
            repo = params["repo"]
            if container not in self.containers:
                return 404, b"{}"
            self.images.add(repo)
            self.images.add(f"{repo}:latest")
            return 201, b"{}"
        if method == "DELETE" and path.startswith("/containers/"):
            name = unquote(path[len("/containers/") :])
            self.containers.pop(name, None)
            return 204, b""
        if method == "DELETE" and path.startswith("/images/"):
            ref = unquote(path[len("/images/") :])
            self.images.discard(self._image_key(ref))
            self.images.discard(ref)
            return 200, b"[]"
        return 500, f"unhandled {method} {path}".encode()

    async def put_archive(
        self, container: str, path: str, archive: bytes, *, timeout_s: float = 60.0
    ) -> None:
        del timeout_s
        self.calls.append(("PUT", f"/containers/{container}/archive"))
        if container not in self.containers:
            raise RuntimeError(f"no container {container}")
        files = self.containers[container].setdefault("files", {})
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r") as tar:
            for member in tar.getmembers():
                extracted = tar.extractfile(member)
                files[f"{path.rstrip('/')}/{member.name}"] = b"" if extracted is None else extracted.read()

    async def exec_stream(
        self,
        exec_id: str,
        *,
        stdin: bytes | None,
        timeout_s: float,
        limit: int,
    ) -> tuple[int | None, bytes, bytes]:
        del timeout_s
        found = self.execs.get(exec_id)
        if found is None:
            return 1, b"", b"missing exec"
        if stdin:
            raise RuntimeError("Portainer exec cannot carry stdin")
        found["stdin"] = found.get("staged")
        if self.hang:
            return None, self.stdout[: limit + 1], self.stderr[: limit + 1]
        return 0, self.stdout[: limit + 1], self.stderr[: limit + 1]
