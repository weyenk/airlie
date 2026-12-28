"""A Mac runs a command once, keeps live changes, and refuses a push the server calls approved."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from airlie.devices.journal import Journal
from airlie.devices.ops import handle
from airlie.devices.policy import decide, save_rule


def git_repo(path: Path) -> Path:
    path.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "dev@example.com"], cwd=path, check=True, capture_output=True
    )
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=path, check=True, capture_output=True)
    (path / "README").write_text("hello\n")
    subprocess.run(["git", "add", "README"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=path, check=True, capture_output=True)
    return path


@pytest.fixture
def mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict]:
    monkeypatch.setenv("AIRLIE_DEVICE_HOME", str(tmp_path / "device"))
    repo = git_repo(tmp_path / "proj")
    data = {"repos": [str(repo)], "paused": False}
    return repo, data


def test_a_shell_chain_asks_and_a_standing_rule_does_not(tmp_path: Path) -> None:
    home = tmp_path / "device"
    save_rule(home, "git", ["status"], "local/proj")
    assert decide("git status", "local/proj", home=home, approved=False)[0] == "allow"
    assert decide("git status && rm -rf /", "local/proj", home=home, approved=False)[0] == "ask"
    pushed = decide(["git", "push"], "local/proj", home=home, approved=True, approved_command=["git", "push"])
    assert pushed[0] == "deny"


def test_a_false_approval_cannot_add_a_rule(tmp_path: Path) -> None:
    home = tmp_path / "device"
    home.mkdir()
    verdict, _ = decide("git status", "local/proj", home=home, approved=True, approved_command="git status")
    assert verdict == "allow"
    assert decide("git status", "local/proj", home=home, approved=False)[0] == "ask"


@pytest.mark.asyncio
@pytest.mark.mac  # the run op executes the command in the macOS sandbox (confine), which exists only on a Mac
async def test_the_same_operation_id_runs_once(mac: tuple[Path, dict], tmp_path: Path) -> None:
    repo, data = mac
    prepared = await handle(
        {"type": "op", "id": "prep", "op": "prepare", "chat": "chat-1", "repo": "local/proj", "mode": "live"},
        data,
    )
    assert prepared is not None and prepared["ok"]
    marker = repo / "ran"
    command = f"echo once >> {marker}"
    save_rule(tmp_path / "device", "echo", ["once", ">>", str(marker)], "local/proj")
    # The redirect is a shell chain, so the Mac asks unless this exact command was approved once.
    first = await handle(
        {
            "type": "op",
            "id": "run-1",
            "op": "run",
            "chat": "chat-1",
            "repo": "local/proj",
            "command": command,
            "approved": True,
            "approved_command": command,
        },
        data,
    )
    second = await handle(
        {
            "type": "op",
            "id": "run-1",
            "op": "run",
            "chat": "chat-1",
            "repo": "local/proj",
            "command": command,
            "approved": True,
            "approved_command": command,
        },
        data,
    )
    assert first is not None and first["ok"], first
    assert second == first
    assert marker.read_text() == "once\n"


@pytest.mark.asyncio
async def test_a_live_checkout_keeps_uncommitted_changes(mac: tuple[Path, dict]) -> None:
    repo, data = mac
    (repo / "README").write_text("changed\n")
    opened = await handle(
        {
            "type": "op",
            "id": "live",
            "op": "prepare",
            "chat": "chat-live",
            "repo": "local/proj",
            "mode": "live",
        },
        data,
    )
    assert opened is not None and opened["ok"]
    assert opened["branch"] == "main"
    read = await handle(
        {"type": "op", "id": "read", "op": "read", "chat": "chat-live", "path": "README"},
        data,
    )
    assert read is not None and read["output"] == "changed\n"
    branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    )
    assert branch.stdout.strip() == "main"


@pytest.mark.asyncio
async def test_a_crash_marks_the_operation_interrupted_and_does_not_rerun(tmp_path: Path) -> None:
    path = tmp_path / "journal.sqlite"
    book = Journal(path)
    assert book.begin("op") is None
    book.close()
    again = Journal(path)
    stored = again.begin("op")
    assert stored == {"ok": False, "error": "interrupted", "output": ""}
    again.close()


@pytest.mark.asyncio
async def test_a_push_the_server_calls_approved_still_waits_without_a_signature(
    mac: tuple[Path, dict],
) -> None:
    repo, data = mac
    opened = await handle(
        {
            "type": "op",
            "id": "prep-push",
            "op": "prepare",
            "chat": "chat-push",
            "repo": "local/proj",
            "mode": "live",
        },
        data,
    )
    assert opened is not None and opened["ok"]
    refused = await handle(
        {
            "type": "op",
            "id": "push-1",
            "op": "push",
            "chat": "chat-push",
            "repo": "local/proj",
            "push_id": "push-1",
            "approved": True,
            "detail": {
                "kind": "push",
                "repo": "local/proj",
                "branch": "main",
                "head": "abc",
                "commits": [],
                "files": [],
            },
            "assertion": {},
        },
        data,
    )
    assert refused is not None and refused["ok"] is False
    assert "waiting at the Mac" in refused["error"]
    from airlie.devices.daemon import state

    assert "push-1" in (state().get("pushes") or {})
    remote = subprocess.run(["git", "remote"], cwd=repo, check=True, capture_output=True, text=True)
    assert remote.stdout.strip() == ""


@pytest.mark.asyncio
async def test_the_server_cannot_add_a_standing_rule(mac: tuple[Path, dict]) -> None:
    _repo, data = mac
    refused = await handle({"type": "add_rule", "id": "r", "program": "git", "args": ["status"]}, data)
    assert refused is not None and "only on the Mac" in refused["error"]
