"""DockerBox against an in-memory Docker API: create, exec, image commit, and the output cap."""

from __future__ import annotations

import asyncio
import io
import json
import tarfile
from collections.abc import Coroutine
from typing import Any

import httpx
import pytest

from airlie.boxes.docker import DockerBox, PortainerAPI, demux, image_ref, network_mode
from airlie.boxes.protocol import BoxUnavailable, Network
from tests.support.docker_api import FakeDockerAPI


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


def box(api: FakeDockerAPI | None = None) -> tuple[DockerBox, FakeDockerAPI]:
    fake = api or FakeDockerAPI()
    return DockerBox("airlie-chat-ab12", fake, sleep=lambda _s: asyncio.sleep(0), poll_s=0), fake


def frame(kind: int, payload: bytes) -> bytes:
    return bytes([kind, 0, 0, 0]) + len(payload).to_bytes(4, "big") + payload


def test_demux_splits_stdout_and_stderr() -> None:
    raw = frame(1, b"out") + frame(2, b"err") + frame(1, b"!")
    assert demux(raw) == (b"out!", b"err")


def test_image_ref_keeps_a_digest_and_defaults_a_missing_tag() -> None:
    assert image_ref("ubuntu:24.04") == ("ubuntu", "24.04")
    assert image_ref("ubuntu") == ("ubuntu", "latest")
    digest = "ghcr.io/example/chat@sha256:" + "ab" * 32
    assert image_ref(digest) == (digest, "")


def test_off_is_the_only_network_mode_without_a_bridge() -> None:
    assert network_mode(Network("off")) == "none"
    assert network_mode(Network("open")) == "bridge"
    assert network_mode(Network("allow_list", ("pypi.org",))) == "bridge"


def test_create_pulls_a_missing_image_and_leaves_the_container_stopped() -> None:
    chat, api = box()
    run(chat.create("ubuntu:24.04", cpus=2, memory_gb=1.5, disk_gb=10))
    assert api.pulls == ["ubuntu:24.04"]
    assert "airlie-chat-ab12" in api.containers
    assert api.containers["airlie-chat-ab12"]["Running"] is False
    assert api.containers["airlie-chat-ab12"]["HostConfig"]["Memory"] == int(1.5 * 1024**3)
    assert run(chat.exists()) is True
    assert run(chat.running()) is False


def test_create_does_not_pull_an_image_that_is_already_there() -> None:
    chat, api = box()
    api.images.add("ubuntu:24.04")
    run(chat.create("ubuntu:24.04", cpus=1, memory_gb=1, disk_gb=1))
    assert api.pulls == []


def test_boot_starts_the_container_and_off_recreates_it_without_a_network() -> None:
    chat, api = box()
    api.images.add("ubuntu:24.04")
    run(chat.create("ubuntu:24.04", cpus=1, memory_gb=1, disk_gb=1))
    run(chat.boot(network=Network("off"), timeout_s=2))
    assert api.containers["airlie-chat-ab12"]["Running"] is True
    assert api.containers["airlie-chat-ab12"]["HostConfig"]["NetworkMode"] == "none"


def test_exec_returns_merged_output_and_the_exit_code() -> None:
    chat, api = box()
    api.images.add("ubuntu:24.04")
    run(chat.create("ubuntu:24.04", cpus=1, memory_gb=1, disk_gb=1))
    run(chat.boot(network=Network("open"), timeout_s=2))
    api.stdout, api.stderr, api.exit_code = b"hello\n", b"warn\n", 7
    result = run(chat.exec(["echo", "hello"], env={"PATH": "/usr/bin"}, cwd="/home/admin/work"))
    assert result.rc == 7
    assert "hello" in result.output and "warn" in result.output
    created = [body for body in api.execs.values() if body["body"].get("Cmd") == ["echo", "hello"]]
    assert created and created[0]["body"]["WorkingDir"] == "/home/admin/work"
    assert created[0]["body"]["Env"] == ["PATH=/usr/bin"]


def test_exec_stdin_is_staged_in_the_container_and_removed_after() -> None:
    chat, api = box()
    api.images.add("ubuntu:24.04")
    run(chat.create("ubuntu:24.04", cpus=1, memory_gb=1, disk_gb=1))
    run(chat.boot(network=Network("open"), timeout_s=2))
    payload = b"bundle-bytes"
    run(chat.exec(["cat"], stdin=payload))
    fed = [body for body in api.execs.values() if body["body"].get("Cmd") == ["cat"]]
    assert fed and fed[0]["stdin"] == payload
    assert fed[0]["body"]["AttachStdin"] is False
    assert ("PUT", "/containers/airlie-chat-ab12/archive") in api.calls
    assert api.containers["airlie-chat-ab12"].get("files") == {}


def test_portainer_exec_is_an_ordinary_post_and_archive_carries_the_tar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PORTAINER_API_KEY", "test-token")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/start"):
            return httpx.Response(200, content=frame(1, b"ok"))
        return httpx.Response(200)

    async def go() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            api = PortainerAPI("http://portainer.test", 3, client=client)
            rc, out, err = await api.exec_stream("exec-1", stdin=None, timeout_s=5, limit=64)
            assert (rc, out, err) == (0, b"ok", b"")
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                info = tarfile.TarInfo("in")
                info.size = 3
                tar.addfile(info, io.BytesIO(b"abc"))
            await api.put_archive("box", "/tmp", buf.getvalue())
            with pytest.raises(BoxUnavailable):
                await api.exec_stream("exec-1", stdin=b"abc", timeout_s=5, limit=64)

    run(go())
    start, archive = seen
    assert start.method == "POST"
    assert "upgrade" not in {k.lower() for k in start.headers}
    assert json.loads(start.content) == {"Detach": False, "Tty": False}
    assert archive.method == "PUT"
    assert archive.url.path.endswith("/containers/box/archive")
    assert archive.url.params["path"] == "/tmp"
    with tarfile.open(fileobj=io.BytesIO(archive.content), mode="r") as tar:
        member = tar.extractfile("in")
        assert member is not None and member.read() == b"abc"


def test_exec_bytes_returns_stdout_on_success_and_stderr_on_failure() -> None:
    chat, api = box()
    api.images.add("ubuntu:24.04")
    run(chat.create("ubuntu:24.04", cpus=1, memory_gb=1, disk_gb=1))
    run(chat.boot(network=Network("open"), timeout_s=2))
    api.stdout, api.stderr, api.exit_code = b"bundle", b"", 0
    assert run(chat.exec_bytes(["git", "bundle"])) == (0, b"bundle")
    api.stdout, api.stderr, api.exit_code = b"", b"nope", 1
    assert run(chat.exec_bytes(["git", "bundle"])) == (1, b"nope")


def test_exec_bytes_refuses_a_stream_over_its_cap() -> None:
    chat, api = box()
    api.images.add("ubuntu:24.04")
    run(chat.create("ubuntu:24.04", cpus=1, memory_gb=1, disk_gb=1))
    run(chat.boot(network=Network("open"), timeout_s=2))
    api.stdout = b"abcd"
    rc, data = run(chat.exec_bytes(["cat"], max_bytes=3))
    assert rc is None
    assert data == b"output over 3 bytes"


def test_a_hung_command_times_out_with_no_exit_code() -> None:
    chat, api = box()
    api.images.add("ubuntu:24.04")
    run(chat.create("ubuntu:24.04", cpus=1, memory_gb=1, disk_gb=1))
    run(chat.boot(network=Network("open"), timeout_s=2))
    api.hang = True
    api.stdout = b"partial"
    result = run(chat.exec(["sleep", "9"], timeout_s=1))
    assert result.rc is None
    assert "timed out" in result.output


def test_rename_commits_an_image_and_drops_the_build_container() -> None:
    chat, api = box()
    api.images.add("ubuntu:24.04")
    run(chat.create("ubuntu:24.04", cpus=1, memory_gb=1, disk_gb=1))
    run(chat.rename("airlie-env-final"))
    assert chat.name == "airlie-env-final"
    assert "airlie-chat-ab12" not in api.containers
    assert run(chat.exists()) is True
    clone = DockerBox("airlie-chat-ffff", api, sleep=lambda _s: asyncio.sleep(0), poll_s=0)
    run(clone.create("airlie-env-final", cpus=1, memory_gb=1, disk_gb=1))
    assert api.containers["airlie-chat-ffff"]["Image"] == "airlie-env-final"
    assert api.pulls == []


def test_delete_removes_the_container() -> None:
    chat, api = box()
    api.images.add("ubuntu:24.04")
    run(chat.create("ubuntu:24.04", cpus=1, memory_gb=1, disk_gb=1))
    run(chat.delete())
    assert "airlie-chat-ab12" not in api.containers
    assert run(chat.exists()) is False


def test_boot_without_a_container_says_so() -> None:
    chat, _api = box()
    with pytest.raises(BoxUnavailable, match="does not exist"):
        run(chat.boot(network=Network("open"), timeout_s=1))
