"""scripts/deploy_prod.py: releasing a stack that now holds two services.

Nothing covered this script before, and the part that matters is the part a typo breaks silently: the
compose rewrite and which services get recreated. `ssh` is replaced with a recorder, so nothing here
touches a NAS; the sed the script emits is handed to real `sed`, because checking the string alone
would not catch a pattern that fails to match a nested YAML key.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "deploy_prod.py"
spec = importlib.util.spec_from_file_location("deploy_prod", SCRIPT)
assert spec and spec.loader
dp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dp)

GOOD = "sha256:" + "a" * 64
OLD = "ghcr.io/weyenk/airlie@sha256:" + "b" * 64
NEW = "ghcr.io/weyenk/airlie@sha256:" + "a" * 64

COMPOSE = """\
name: airlie

services:
  airlie:
    # image: lines like this one are rewritten by scripts/deploy_prod.py — do not edit by hand.
    image: ghcr.io/weyenk/airlie@sha256:OLD
    restart: unless-stopped
  telegram:
    image: ghcr.io/weyenk/airlie@sha256:OLD
    command: ['airlie', 'telegram']

volumes:
  airlie-state:
"""


class Recorder:
    """The ssh seam: records every command, answers from `answers` (substring → stdout)."""

    def __init__(self, **answers: str) -> None:
        self.commands: list[str] = []
        self.answers = answers

    def __call__(self, cmd: str, host: str, key: str, timeout: int = 300) -> str:
        self.commands.append(cmd)
        for needle, out in self.answers.items():
            if needle in cmd:
                return out
        return ""


def test_both_services_are_recreated_together() -> None:
    assert "airlie" in dp.SERVICES.split()
    assert "telegram" in dp.SERVICES.split()


def test_a_bad_digest_is_refused_before_anything_is_pulled(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = Recorder()
    monkeypatch.setattr(dp, "ssh", calls)
    monkeypatch.setattr(dp.sys, "argv", ["deploy_prod.py", "--digest", "sha256:deadbeef"])

    assert dp.main() == 2
    assert calls.commands == []


def test_the_rewrite_gives_every_service_the_new_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = tmp_path / "stack"
    stack.mkdir()
    compose = stack / dp.COMPOSE_FILE
    compose.write_text(COMPOSE.replace("OLD", "b" * 64))

    captured: list[str] = []
    monkeypatch.setattr(dp, "ssh", lambda cmd, host, key, timeout=300: captured.append(cmd) or "")

    dp.set_image("homenet", "", str(stack), NEW)

    # Run the sed program the script actually emitted. Through stdin rather than -i, because
    # `sed -i` means different things to GNU sed and BSD sed.
    emitted = re.search(r"sed -i -E '([^']+)'", captured[0])
    assert emitted, f"no sed program in: {captured[0]}"
    rewritten = subprocess.run(
        ["sed", "-E", emitted.group(1)],
        input=compose.read_text(),
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    lines = [line for line in rewritten.splitlines() if line.strip().startswith("image:")]
    assert len(lines) == 2
    assert all(line.strip() == f"image: {NEW}" for line in lines)
    # An unanchored `s|image:.*|` would have rewritten that comment too, blanking out the warning
    # anyone reading the file relies on.
    assert "# image: lines like this one are rewritten by scripts/deploy_prod.py" in rewritten


def test_the_reference_is_taken_from_the_first_image_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dp, "ssh", lambda cmd, host, key, timeout=300: f"    image: {OLD}")

    assert dp.current_image("homenet", "", "/stack") == OLD


def test_the_current_digest_greps_the_key_not_a_line_mentioning_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`grep 'image:'` would also match prose in this file; the anchor is what keeps the rollback
    reference a digest."""
    captured: list[str] = []

    def answering(cmd: str, host: str, key: str, timeout: int = 300) -> str:
        captured.append(cmd)
        return f"    image: {OLD}"

    monkeypatch.setattr(dp, "ssh", answering)

    dp.current_image("homenet", "", "/stack")

    assert "^[[:space:]]*image:" in captured[0]


def test_a_deploy_recreates_both_services_and_reports_the_adapter(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = Recorder(**{"grep": "    image: " + OLD, "docker inspect": "true"})
    monkeypatch.setattr(dp, "ssh", calls)
    monkeypatch.setattr(dp, "wait_healthy", lambda host, key, timeout_s=60: True)
    monkeypatch.setattr(dp.sys, "argv", ["deploy_prod.py", "--digest", GOOD])

    assert dp.main() == 0

    recreated = [c for c in calls.commands if "compose up" in c]
    assert len(recreated) == 1
    assert "airlie telegram" in recreated[0]
    assert "--no-deps" in recreated[0]
    assert "airlie-telegram is running" in capsys.readouterr().out


def test_a_dead_adapter_is_said_out_loud_without_failing_the_deploy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = Recorder(**{"grep": "    image: " + OLD, "docker inspect": "false"})
    monkeypatch.setattr(dp, "ssh", calls)
    monkeypatch.setattr(dp, "wait_healthy", lambda host, key, timeout_s=60: True)
    monkeypatch.setattr(dp.sys, "argv", ["deploy_prod.py", "--digest", GOOD])

    assert dp.main() == 0

    err = capsys.readouterr().err
    assert "airlie-telegram is not running" in err
    assert "docker logs airlie-telegram" in err


def test_an_unhealthy_serve_rolls_both_services_back_to_the_previous_digest(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = Recorder(**{"grep": "    image: " + OLD, "docker inspect": "true"})
    monkeypatch.setattr(dp, "ssh", calls)
    monkeypatch.setattr(dp, "wait_healthy", lambda host, key, timeout_s=60: False)
    monkeypatch.setattr(dp.sys, "argv", ["deploy_prod.py", "--digest", GOOD])

    assert dp.main() == 1

    swaps = [c for c in calls.commands if "sed -i" in c]
    assert len(swaps) == 2
    assert GOOD in swaps[0]
    assert OLD in swaps[1], "rollback must point the file back at the digest that was running"
    recreated = [c for c in calls.commands if "compose up" in c]
    assert len(recreated) == 2 and all("airlie telegram" in c for c in recreated)
