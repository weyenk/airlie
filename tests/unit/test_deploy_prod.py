"""scripts/deploy_prod.py: releasing a stack that now holds four services.

Nothing covered this script before, and the part that matters is the part a typo breaks silently: the
compose rewrite and which services get recreated. `ssh` is replaced with a recorder, so nothing here
touches a NAS; the sed the script emits is handed to real `sed`, because checking the string alone
would not catch a pattern that fails to match a nested YAML key.
"""

from __future__ import annotations

import importlib.util
import json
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
  telegram-ashley:
    image: ghcr.io/weyenk/airlie@sha256:OLD
    command: ['airlie', 'telegram']
  companion:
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


def test_the_rewrite_gives_every_airlie_service_the_new_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = tmp_path / "stack"
    stack.mkdir()
    compose = stack / dp.COMPOSE_FILE
    compose.write_text(COMPOSE.replace("OLD", "b" * 64))

    captured: list[str] = []

    def capturing(cmd: str, host: str, key: str, timeout: int = 300) -> str:
        captured.append(cmd)
        # The postcondition's answer: a box whose rewrite matched — every airlie service now names
        # the new reference. What the sed program actually does is checked below, through real sed
        # against a real file.
        if "config --format json" in cmd:
            services = {name: {"image": NEW} for name in dp.AIRLIE_SERVICES}
            services["companion"] = {"image": "postgres:16"}
            return json.dumps({"services": services})
        return ""

    monkeypatch.setattr(dp, "ssh", capturing)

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
    assert len(airlie_lines) == 3
    assert all(line.strip() == f"image: {NEW}" for line in airlie_lines)
    # The companion service's postgres:16 is not an airlie image and must ride out the deploy.
    assert "image: postgres:16" in rewritten
    # An unanchored `s|image:.*|` would have rewritten that comment too, blanking out the warning
    # anyone reading the file relies on.
    assert "# image: lines like this one are rewritten by scripts/deploy_prod.py" in rewritten


def test_a_service_the_rewrite_missed_fails_the_postcondition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A handbuild line survives the sed, and the line count alone would not notice: the check is
    per service. `docker compose config` resolves each airlie service's image, and one that is not
    the new reference stops the deploy before anything is recreated."""

    def answering(cmd: str, host: str, key: str, timeout: int = 300) -> str:
        if "config --format json" in cmd:
            services = {name: {"image": NEW} for name in dp.AIRLIE_SERVICES}
            services["telegram-ashley"] = {"image": "airlie-handbuild-8fb29318:latest"}
            return json.dumps({"services": services})
        return ""

    monkeypatch.setattr(dp, "ssh", answering)

    with pytest.raises(RuntimeError, match="telegram-ashley"):
        dp.set_image("homenet", "", "/stack", NEW)


def test_the_reference_is_taken_from_the_first_image_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dp, "ssh", lambda cmd, host, key, timeout=300: f"    image: {OLD}")

    assert dp.current_image("homenet", "", "/stack") == OLD


def test_the_current_digest_greps_the_key_not_a_line_mentioning_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`grep 'image:'` would also match prose in this file; the anchor is what keeps the rollback
    reference a digest — and the airlie prefix is what keeps it off the postgres:16 line, which
    set_image never rewrites."""
    captured: list[str] = []

    def answering(cmd: str, host: str, key: str, timeout: int = 300) -> str:
        captured.append(cmd)
        return f"    image: {OLD}"

    monkeypatch.setattr(dp, "ssh", answering)

    dp.current_image("homenet", "", "/stack")

    assert "^[[:space:]]*image:" in captured[0]
    assert re.escape(dp.IMAGE_PREFIX) in captured[0]


def test_the_rollback_reference_is_the_airlie_line_even_when_postgres_comes_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stack file carries postgres:16 too. An unscoped first-image-line read is correct only
    while the airlie service happens to come first; a reordered file would answer with a database
    reference, and a failed deploy's rollback would pin serve to the Postgres image."""
    box = Box()
    monkeypatch.setattr(dp, "ssh", box)

    assert dp.current_image("homenet", "", "/stack") == OLD


def test_a_box_with_no_airlie_image_line_has_no_rollback_reference(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The handbuild box: the file names no ghcr reference, so there is nothing to roll back to.
    The deploy refuses before it touches anything, instead of crashing on the empty grep."""
    box = Box(no_airlie_line=True)

    assert deploy(monkeypatch, box) == 2

    assert box.recreated == []
    assert not any("docker pull" in c for c in box.commands)
    err = capsys.readouterr().err
    assert "refusing" in err
    assert "handbuild" in err


def test_a_preflight_that_cannot_run_is_a_refusal_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A compose command over SSH dies on a missing ${VAR:?} stack entry — Portainer's own Env is
    not what the script's compose reads. The discipline is a clean `refusing:` exit 2 naming the
    variable, not an unhandled RuntimeError escaping main()."""

    def exploding(cmd: str, host: str, key: str, timeout: int = 300) -> str:
        if "config --services" in cmd:
            raise RuntimeError(
                "ssh homenet failed (1): ERROR: required variable AIRLIE_COMPANION_PASSWORD is "
                "missing a value: set AIRLIE_COMPANION_PASSWORD"
            )
        return ""

    monkeypatch.setattr(dp, "ssh", exploding)
    monkeypatch.setattr(dp.sys, "argv", ["deploy_prod.py", "--digest", GOOD])

    assert dp.main() == 2
    err = capsys.readouterr().err
    assert "refusing" in err
    assert "AIRLIE_COMPANION_PASSWORD" in err


def test_a_rewrite_the_pattern_misses_fails_loudly_instead_of_printing_ok(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The handbuild case: the box's airlie image lines carry no ghcr prefix, the sed matches
    nothing, and without the postcondition the deploy recreates the OLD image and prints ok — the
    box runs the previous release while the script says the new one is live."""
    box = Box(rewrite_matches=False)

    assert deploy(monkeypatch, box) == 1

    err = capsys.readouterr().err
    assert "still name something other than" in err
    assert "rolled back" in err
    assert box.image == OLD
    # The first serve recreate never happened — the postcondition failed before it — and the
    # rollback ran on the reference the file still names.
    assert box.recreated == [
        ("companion", OLD),
        ("airlie", OLD),
        ("telegram", OLD),
        ("telegram-ashley", OLD),
    ]


class Box:
    """The NAS behind the ssh seam, as far as a deploy can tell: a compose file naming one image, serve
    healthy or not on a given image, and two adapters whose states are each read twice.

    `rewrite_matches=False` is a box whose airlie image lines the sed pattern does not recognise (a
    handbuild, a quoted value); `no_airlie_line=True` is the same box taken to its limit: no
    airlie-prefixed line at all, so there is no rollback reference to read."""

    def __init__(
        self,
        *,
        services: str = "airlie\ntelegram\ntelegram-ashley\ncompanion",
        broken: tuple[str, ...] = (),
        up_fails_on: tuple[str, ...] = (),
        adapter: tuple[str, ...] = ("running 0",),
        adapter2: tuple[str, ...] = ("running 0",),
        adapter_up_fails: bool = False,
        rewrite_matches: bool = True,
        no_airlie_line: bool = False,
    ) -> None:
        self.image = OLD
        self.services = services
        self.broken = broken
        self.up_fails_on = up_fails_on
        self.adapter_states = {
            "airlie-telegram": list(adapter),
            "airlie-telegram-ashley": list(adapter2),
        }
        self.adapter_up_fails = adapter_up_fails
        self.rewrite_matches = rewrite_matches
        self.no_airlie_line = no_airlie_line
        self.commands: list[str] = []
        self.recreated: list[tuple[str, str]] = []

    def __call__(self, cmd: str, host: str, key: str, timeout: int = 300) -> str:
        self.commands.append(cmd)
        if "config --services" in cmd:
            return self.services
        if "config --format json" in cmd:
            # The set_image postcondition: compose resolves each service's image. The box answers
            # from the image the file names now — after a rewrite that matched, the new reference on
            # every airlie service; after one that missed, the old one on all of them.
            services = {
                name: {"image": "postgres:16" if name == "companion" else self.image}
                for name in self.services.split()
            }
            return json.dumps({"services": services})
        if cmd.startswith("grep"):
            if self.no_airlie_line:
                return ""
            # The rollback read is scoped to the airlie prefix; an unscoped grep would answer with
            # the file's first image line — postgres:16 in a file whose service order changed.
            if re.escape(dp.IMAGE_PREFIX) in cmd:
                return f"    image: {self.image}"
            return "image: postgres:16"
        if "sed -i" in cmd:
            found = re.search(r"image: (\S+)\|'", cmd)
            assert found, cmd
            if self.rewrite_matches:
                self.image = found.group(1)
        elif "compose up" in cmd:
            named = cmd.split("--no-deps ", 1)[1]
            self.recreated.append((named, self.image))
            if named in ("telegram", "telegram-ashley") and self.adapter_up_fails:
                raise RuntimeError("ssh homenet failed (1): no such container")
            if named not in ("telegram", "telegram-ashley") and self.image in self.up_fails_on:
                raise subprocess.TimeoutExpired(cmd, timeout)
        elif "curl" in cmd:
            return "000" if self.image in self.broken else "200"
        elif "docker inspect" in cmd:
            container = "airlie-telegram-ashley" if "airlie-telegram-ashley" in cmd else "airlie-telegram"
            states = self.adapter_states[container]
            return states.pop(0) if len(states) > 1 else states[0]
        return ""


def deploy(monkeypatch: pytest.MonkeyPatch, box: Box) -> int:
    monkeypatch.setattr(dp, "ssh", box)
    monkeypatch.setattr(dp, "wait_healthy", lambda host, key: dp.health_ok(host, key))
    monkeypatch.setattr(dp.time, "sleep", lambda s: None)
    monkeypatch.setattr(dp.sys, "argv", ["deploy_prod.py", "--digest", GOOD])
    return int(dp.main())


def test_serve_is_recreated_alone_and_the_adapters_after_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One `compose up` naming both keeps the adapters' service_healthy dependency, and an unhealthy
    serve then fails the command before the health check and the rollback are ever reached."""
    box = Box()

    assert deploy(monkeypatch, box) == 0

    # Companion first, while the file still names the old digest: its image is never rewritten.
    assert box.recreated == [
        ("companion", OLD),
        ("airlie", NEW),
        ("telegram", NEW),
        ("telegram-ashley", NEW),
    ]
    out = capsys.readouterr().out
    assert "airlie-telegram is running" in out
    assert "airlie-telegram-ashley is running" in out


@pytest.mark.parametrize("fault", ["broken", "up_fails_on"])
def test_a_serve_that_does_not_come_up_rolls_every_service_back(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    """Unhealthy, or the recreate itself failing: either way the box ends on the digest it had."""
    box = Box(**{fault: (NEW,)})  # type: ignore[arg-type]

    assert deploy(monkeypatch, box) == 1

    assert box.image == OLD
    assert box.recreated == [
        ("companion", OLD),
        ("airlie", NEW),
        ("airlie", OLD),
        ("telegram", OLD),
        ("telegram-ashley", OLD),
    ]
    assert "rolled back" in capsys.readouterr().err


def test_a_rollback_that_fails_too_is_said_rather_than_raised(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    box = Box(up_fails_on=(NEW, OLD))

    assert deploy(monkeypatch, box) == 1

    assert "ROLLBACK FAILED" in capsys.readouterr().err


def test_a_companion_that_cannot_be_recreated_is_said_without_failing_the_deploy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The companion recreate runs while the file still names the OLD image; its failure is a
    WARNING, never fatal — serve's health is still the judge. Reducing the handler body to `pass`
    keeps the deploy green but silent, which is the only thing this assertion catches."""
    box = Box(up_fails_on=(OLD,))

    assert deploy(monkeypatch, box) == 0

    err = capsys.readouterr().err
    assert "companion did not recreate" in err
    # Box records the recreate before raising, so the failed attempt is in the log anyway.
    assert box.recreated[0] == ("companion", OLD)
    assert box.image == NEW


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
    # The second bot's adapter is judged on its own and stays green here.
    assert "airlie-telegram-ashley is running" in out
    assert box.image == NEW


def test_a_second_adapter_that_does_not_stay_up_is_said_without_failing_the_deploy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One bot's adapter being down is a warning about that bot, never a roll-back of a healthy
    serve — and never silence about the other one."""
    box = Box(adapter2=("exited 0",))

    assert deploy(monkeypatch, box) == 0

    out, err = capsys.readouterr()
    assert "airlie-telegram is running" in out
    assert "airlie-telegram-ashley is not running" in err
    assert "docker logs airlie-telegram-ashley" in err
    assert box.image == NEW


def test_an_adapter_that_cannot_be_recreated_does_not_undo_a_healthy_serve(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    box = Box(adapter_up_fails=True)

    assert deploy(monkeypatch, box) == 0

    assert box.image == NEW
    err = capsys.readouterr().err
    assert "airlie-telegram is not running" in err
    assert "airlie-telegram-ashley is not running" in err


def test_the_default_stack_directory_is_the_portainer_project_directory() -> None:
    assert dp.STACK_DIR == "/volume1/Docker/PortainerCE/data/compose/16"


def test_stack_dir_override_is_used_for_compose_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    box = Box()
    monkeypatch.setattr(dp, "ssh", box)
    monkeypatch.setattr(dp, "wait_healthy", lambda host, key: dp.health_ok(host, key))
    monkeypatch.setattr(dp.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        dp.sys,
        "argv",
        ["deploy_prod.py", "--digest", GOOD, "--stack-dir", "/custom"],
    )

    assert dp.main() == 0
    assert box.commands[0] == "cd /custom && docker compose config --services"
    assert "cd /custom && docker compose up -d --no-deps airlie" in box.commands
