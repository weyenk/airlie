"""LocalBox, on real host processes (no Tart, no mocks of the subprocess): the environment it forwards,
the output cap, the exec_bytes contract, the timeout, the rename refusal. These are the security and
correctness fixes PR #317's review asked for; each is load-bearing: breaking the fix fails a test here."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import pytest

from airlie.boxes.local import LocalBox, safe_env
from airlie.boxes.protocol import BackendMissing

_LOOPS: list[asyncio.AbstractEventLoop] = []


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    """Run `coro` on a loop kept open until the end of the process: a process a test left running is
    reaped by that loop, and its transport is never garbage-collected against a closed loop (which
    Python logs as an "Event loop is closed" unraisable error)."""
    loop = _LOOPS.pop() if _LOOPS else asyncio.new_event_loop()
    _LOOPS.append(loop)
    return loop.run_until_complete(coro)


def teardown_module() -> None:
    for loop in _LOOPS:
        loop.close()


@pytest.fixture
def box(tmp_path: Path) -> LocalBox:
    b = LocalBox("airlie-chat-test", workdir=tmp_path / "work")
    run(b.create("img", cpus=1, memory_gb=1.0, disk_gb=1))
    return b


# --- the environment (review item 1: no host secrets reach the subprocess) ------------------------------


def test_safe_env_keeps_the_safe_variables_and_drops_serves_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AIRLIE_SERVE_SECRET", "s3cret")
    monkeypatch.setenv("GH_TOKEN", "gh-token")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", "/home/tester")

    env = safe_env()

    assert env["PATH"] == "/usr/bin:/bin" and env["HOME"] == "/home/tester"
    assert "AIRLIE_SERVE_SECRET" not in env and "GH_TOKEN" not in env


def test_exec_gives_the_command_the_safe_environment_only(
    box: LocalBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AIRLIE_SERVE_SECRET", "s3cret")
    monkeypatch.setenv("GH_TOKEN", "gh-token")

    result = run(box.exec(["env"]))

    assert "AIRLIE_SERVE_SECRET" not in result.output
    assert "GH_TOKEN" not in result.output
    assert "PATH=" in result.output


def test_exec_still_passes_the_callers_environment_over_the_safe_one(box: LocalBox) -> None:
    result = run(box.exec(["env"], env={"MY_VAR": "my-value"}))

    assert "MY_VAR=my-value" in result.output


def test_exec_rewrites_guest_home_and_path_onto_the_host(
    box: LocalBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/opt/live/bin:/usr/bin:/bin")
    host_home = box._workdir.parent / "host-home"
    host_home.mkdir()
    monkeypatch.setenv("HOME", str(host_home))
    result = run(
        box.exec(
            ["sh", "-c", 'printf "HOME=%s\\nPATH=%s\\n" "$HOME" "$PATH"'],
            env={"HOME": "/home/admin", "PATH": "/usr/local/bin:/usr/bin:/bin"},
        )
    )
    assert result.rc == 0
    assert "HOME=/home/admin" not in result.output
    assert "PATH=/usr/local/bin:/usr/bin:/bin" not in result.output
    assert "PATH=/opt/live/bin:/usr/bin:/bin" in result.output
    home_line = next(line for line in result.output.splitlines() if line.startswith("HOME="))
    home = Path(home_line.split("=", 1)[1])
    assert home.is_dir()
    expected = host_home if len(str(host_home)) < 60 else None
    if expected is not None:
        assert home == expected
    else:
        assert home.as_posix().startswith("/tmp/alh-")
        assert len(str(home)) < 40


# --- the output cap (review item 2: a command cannot fill the host's memory) -----------------------------


def test_exec_keeps_at_most_its_cap_of_output(box: LocalBox, monkeypatch: pytest.MonkeyPatch) -> None:
    """A command writing far more than the cap: the output stops at the cap (the rest read and dropped),
    the command is killed at once and its pipes drain, so nothing of the rest is kept and nothing blocks
    the host. The real cap is 4 MB; the contract is what this pins, so the run shrinks the cap."""
    import airlie.boxes.local as local_mod

    small = 4096
    monkeypatch.setattr(local_mod, "OUTPUT_MAX", small)

    result = run(box.exec(["sh", "-c", "yes"], timeout_s=20))

    assert result.rc is None  # the cap killed it: `yes` never ends on its own
    assert len(result.output.encode()) <= small + 64  # the cap plus the note exec adds


def test_exec_bytes_keeps_a_stream_up_to_its_cap(box: LocalBox) -> None:
    rc, out = run(box.exec_bytes(["sh", "-c", "printf 'x%.0s' $(seq 1 100)"], max_bytes=200))

    assert rc == 0 and out == b"x" * 100


# --- the exec_bytes contract (review item 3: over the cap is refused, never cut) -------------------------


def test_exec_bytes_refuses_a_stream_over_the_cap(box: LocalBox) -> None:
    """`yes` writes past the cap within milliseconds: the pump notices on the byte one past `max_bytes`,
    the command is killed at once and the stream is refused (rc None, "output over N bytes"), never cut
    and never left running."""
    started = time.monotonic()
    rc, out = run(box.exec_bytes(["sh", "-c", "yes"], max_bytes=100, timeout_s=30))

    assert rc is None
    assert out == b"output over 100 bytes"
    assert time.monotonic() - started < 10  # refused at once, not at the 30 s timeout


def test_exec_bytes_accepts_a_stream_of_exactly_its_cap(box: LocalBox) -> None:
    rc, out = run(box.exec_bytes(["sh", "-c", "head -c 100 /dev/zero | tr '\\0' 'x'"], max_bytes=100))

    assert rc == 0 and len(out) == 100


def test_exec_bytes_returns_stdout_on_success_and_stderr_on_failure(box: LocalBox) -> None:
    rc, out = run(box.exec_bytes(["sh", "-c", "echo out; echo err >&2; exit 3"]))

    assert (rc, out) == (3, b"err\n")


def test_exec_bytes_returns_stderr_of_a_failed_command(box: LocalBox) -> None:
    rc, out = run(box.exec_bytes(["sh", "-c", "echo fatal >&2; exit 128"]))

    assert (rc, out) == (128, b"fatal\n")


# --- timeout and missing program --------------------------------------------------------------------------


def test_a_timeout_gives_rc_none_and_keeps_the_partial_output(box: LocalBox) -> None:
    result = run(box.exec(["sh", "-c", "echo partial; exec sleep 60"], timeout_s=0.3))

    assert result.rc is None
    assert "partial" in result.output
    assert "timed out" in result.output


def test_a_missing_program_is_the_backend_missing(box: LocalBox) -> None:
    with pytest.raises(BackendMissing):
        run(box.exec(["/nonexistent/airlie-binary"]))


# --- rename (review item 7: refused while a command runs) --------------------------------------------------


def test_rename_moves_the_workspace(box: LocalBox, tmp_path: Path) -> None:
    marker = box._workdir / "file.txt"
    marker.write_text("hi")

    run(box.rename("new-name"))

    assert box.name == "new-name"
    assert (tmp_path / "airlie-new-name" / "file.txt").read_text() == "hi"
    assert not marker.exists()  # the old workspace is gone


def test_rename_is_refused_while_a_command_runs(box: LocalBox) -> None:
    async def scenario() -> None:
        task = asyncio.create_task(box.exec(["sleep", "5"], timeout_s=10))
        while box._inflight == 0:  # let the command start
            await asyncio.sleep(0)
        try:
            with pytest.raises(RuntimeError, match="cannot rename"):
                await box.rename("other")
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)  # the killed process is reaped before the loop goes

    run(scenario())


# --- delete -----------------------------------------------------------------------------------------------


def test_not_running_until_the_workspace_exists(tmp_path: Path) -> None:
    box = LocalBox("airlie-chat-unstarted", workdir=tmp_path / "later")
    assert run(box.running()) is False
    run(box.create("img", cpus=1, memory_gb=1.0, disk_gb=1))
    assert run(box.running()) is True
    seen = run(box.exec(["pwd"]))
    assert seen.rc == 0 and seen.output.strip() == "/home/admin/work"
    mapped = run(box.exec(["pwd"], cwd="/home/admin/work"))
    assert mapped.rc == 0 and mapped.output.strip() == "/home/admin/work"
    moved = run(box.exec(["mv", "-T", str(tmp_path / "later"), str(tmp_path / "later")]))
    # empty workspace is cleared so seed can mv the clone into place; a no-op mv of a missing
    # source then fails as mv, not as a missing cwd.
    assert moved.rc != 0


def test_delete_removes_the_workspace(box: LocalBox) -> None:
    (box._workdir / "file.txt").write_text("hi")

    run(box.delete())

    assert not box._workdir.exists()


def test_delete_is_refused_while_a_command_runs(box: LocalBox) -> None:
    async def scenario() -> None:
        task = asyncio.create_task(box.exec(["sleep", "5"], timeout_s=10))
        while box._inflight == 0:
            await asyncio.sleep(0)
        try:
            with pytest.raises(RuntimeError, match="cannot delete"):
                await box.delete()
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)  # the killed process is reaped before the loop goes

    run(scenario())


def test_exec_output_names_files_by_the_guest_workspace(box: LocalBox, tmp_path: Path) -> None:
    (tmp_path / "work" / "notes.txt").write_text("hello\n")
    found = run(box.exec(["find", "/home/admin/work", "-type", "f"]))
    assert found.rc == 0
    lines = [line for line in found.output.splitlines() if line.strip()]
    assert lines
    assert all(line.startswith("/home/admin/work/") for line in lines)
    assert "/home/admin/work/notes.txt" in lines
    assert str(tmp_path / "work") not in found.output
