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
  persistent:
    image: postgres:16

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

    airlie_lines = [line for line in rewritten.splitlines() if "ghcr.io/weyenk/airlie" in line]
    assert len(airlie_lines) == 2
    assert all(line.strip() == f"image: {NEW}" for line in airlie_lines)
    # The persistent service's postgres:16 is not an airlie image and must ride out the deploy.
    assert "image: postgres:16" in rewritten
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


class Box:
    """The NAS behind the ssh seam, as far as a deploy can tell: a compose file naming one image, serve
    healthy or not on a given image, and an adapter whose state is read twice."""

    def __init__(
        self,
        *,
        services: str = "airlie\ntelegram\npersistent",
        broken: tuple[str, ...] = (),
        up_fails_on: tuple[str, ...] = (),
        adapter: tuple[str, ...] = ("running 0",),
        adapter_up_fails: bool = False,
    ) -> None:
        self.image = OLD
        self.services = services
        self.broken = broken
        self.up_fails_on = up_fails_on
        self.adapter = list(adapter)
        self.adapter_up_fails = adapter_up_fails
        self.commands: list[str] = []
        self.recreated: list[tuple[str, str]] = []

    def __call__(self, cmd: str, host: str, key: str, timeout: int = 300) -> str:
        self.commands.append(cmd)
        if "config --services" in cmd:
            return self.services
        if cmd.startswith("grep"):
            return f"    image: {self.image}"
        if "sed -i" in cmd:
            found = re.search(r"image: (\S+)\|'", cmd)
            assert found, cmd
            self.image = found.group(1)
        elif "compose up" in cmd:
            named = cmd.split("--no-deps ", 1)[1]
            self.recreated.append((named, self.image))
            if named == "telegram" and self.adapter_up_fails:
                raise RuntimeError("ssh homenet failed (1): no such container")
            if named != "telegram" and self.image in self.up_fails_on:
                raise subprocess.TimeoutExpired(cmd, timeout)
        elif "curl" in cmd:
            return "000" if self.image in self.broken else "200"
        elif "docker inspect" in cmd:
            return self.adapter.pop(0) if len(self.adapter) > 1 else self.adapter[0]
        return ""


def deploy(monkeypatch: pytest.MonkeyPatch, box: Box) -> int:
    monkeypatch.setattr(dp, "ssh", box)
    monkeypatch.setattr(dp, "wait_healthy", lambda host, key: dp.health_ok(host, key))
    monkeypatch.setattr(dp.time, "sleep", lambda s: None)
    monkeypatch.setattr(dp.sys, "argv", ["deploy_prod.py", "--digest", GOOD])
    return int(dp.main())


def test_serve_is_recreated_alone_and_the_adapter_after_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One `compose up` naming both keeps the adapter's service_healthy dependency, and an unhealthy
    serve then fails the command before the health check and the rollback are ever reached."""
    box = Box()

    assert deploy(monkeypatch, box) == 0

    # Persistent first, while the file still names the old digest: its image is never rewritten.
    assert box.recreated == [("persistent", OLD), ("airlie", NEW), ("telegram", NEW)]
    assert "airlie-telegram is running" in capsys.readouterr().out


@pytest.mark.parametrize("fault", ["broken", "up_fails_on"])
def test_a_serve_that_does_not_come_up_rolls_both_services_back(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    """Unhealthy, or the recreate itself failing: either way the box ends on the digest it had."""
    box = Box(**{fault: (NEW,)})  # type: ignore[arg-type]

    assert deploy(monkeypatch, box) == 1

    assert box.image == OLD
    assert box.recreated == [("persistent", OLD), ("airlie", NEW), ("airlie", OLD), ("telegram", OLD)]
    assert "rolled back" in capsys.readouterr().err


def test_a_rollback_that_fails_too_is_said_rather_than_raised(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    box = Box(up_fails_on=(NEW, OLD))

    assert deploy(monkeypatch, box) == 1

    assert "ROLLBACK FAILED" in capsys.readouterr().err


def test_a_compose_file_without_the_adapter_is_refused_before_it_is_touched(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Otherwise the file is left naming a digest that never ran, and the next deploy records that as
    the one to roll back to."""
    box = Box(services="airlie")

    assert deploy(monkeypatch, box) == 2

    assert box.image == OLD
    assert box.recreated == []
    assert not any("docker pull" in c for c in box.commands)
    assert "telegram" in capsys.readouterr().err


@pytest.mark.parametrize(
    "adapter",
    [("missing 0",), ("exited 0",), ("restarting 3",), ("running 0", "running 1"), ("running 0", "exited 0")],
)
def test_an_adapter_that_does_not_stay_up_is_said_without_failing_the_deploy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], adapter: tuple[str, ...]
) -> None:
    box = Box(adapter=adapter)

    assert deploy(monkeypatch, box) == 0

    out, err = capsys.readouterr()
    assert "airlie-telegram is running" not in out
    assert "airlie-telegram is not running" in err
    assert "docker logs airlie-telegram" in err
    assert box.image == NEW


def test_an_adapter_that_cannot_be_recreated_does_not_undo_a_healthy_serve(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    box = Box(adapter_up_fails=True)

    assert deploy(monkeypatch, box) == 0

    assert box.image == NEW
    assert "airlie-telegram is not running" in capsys.readouterr().err
