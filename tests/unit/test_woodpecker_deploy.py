"""deploy/woodpecker/deploy.py: preview and prod deploys for Woodpecker steps.

Same seams as tests/unit/test_nas_poller.py: docker, Portainer and HTTP are
monkeypatched; nothing touches a NAS.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "woodpecker" / "deploy.py"
spec = importlib.util.spec_from_file_location("woodpecker_deploy", SCRIPT)
assert spec and spec.loader
dep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dep)

TAG = "airlie-handbuild-01234567:latest"
SHA = "0123456789abcdef0123456789abcdef01234567"

PREVIEW_COMPOSE = """\
services:
  airlie:
    image: airlie-handbuild-aaaaaaaa:latest
    container_name: airlie-preview
  companion:
    image: postgres:16
"""

PROD_COMPOSE = """\
services:
  airlie:
    image: airlie-handbuild-bbbbbbbb:latest
    container_name: airlie
  telegram:
    image: airlie-handbuild-bbbbbbbb:latest
    container_name: airlie-telegram
"""


def test_swap_image_lines_rewrites_only_handbuilds() -> None:
    new_text, count = dep.swap_image_lines(PREVIEW_COMPOSE, TAG)
    assert count == 1
    assert TAG in new_text and "postgres:16" in new_text
    new_text, count = dep.swap_image_lines(PROD_COMPOSE, TAG)
    assert count == 2


def test_previous_tag_reads_the_first_handbuild_line() -> None:
    assert dep.previous_tag(PROD_COMPOSE) == "airlie-handbuild-bbbbbbbb:latest"
    assert dep.previous_tag("services: {}\n") == ""


def test_portainer_payload_round_trips_env_verbatim() -> None:
    env = [{"name": "SECRET", "value": "do-not-log"}]
    assert dep.portainer_update_payload("airlie", PROD_COMPOSE, env) == {
        "Name": "airlie",
        "StackFileContent": PROD_COMPOSE,
        "Env": env,
    }


def test_deploy_preview_swaps_backs_up_and_health_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preview_dir = tmp_path / "airlie-preview"
    preview_dir.mkdir()
    compose = preview_dir / "docker-compose.yml"
    compose.write_text(PREVIEW_COMPOSE)
    monkeypatch.setattr(dep, "PREVIEW_DIR", preview_dir)
    commands: list[list[str]] = []
    monkeypatch.setattr(dep, "run_cmd", lambda argv, cwd=None, timeout=600: commands.append(argv) or "")
    monkeypatch.setattr(dep, "wait_for_images", lambda names, tag, timeout_s=300, interval_s=3: True)
    monkeypatch.setattr(dep, "wait_healthy", lambda container, port, timeout_s=180, interval_s=3: True)

    assert dep.deploy_preview(TAG)
    assert TAG in compose.read_text()
    assert (preview_dir / "docker-compose.yml.bak-pre-01234567").read_text() == PREVIEW_COMPOSE
    assert commands == [["docker", "compose", "-f", str(compose), "up", "-d", "airlie"]]


def test_deploy_preview_restores_the_backup_when_the_new_image_never_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preview_dir = tmp_path / "airlie-preview"
    preview_dir.mkdir()
    compose = preview_dir / "docker-compose.yml"
    compose.write_text(PREVIEW_COMPOSE)
    monkeypatch.setattr(dep, "PREVIEW_DIR", preview_dir)
    monkeypatch.setattr(dep, "run_cmd", lambda argv, cwd=None, timeout=600: "")
    monkeypatch.setattr(dep, "wait_for_images", lambda names, tag, timeout_s=300, interval_s=3: False)
    monkeypatch.setattr(dep, "wait_healthy", lambda container, port, timeout_s=180, interval_s=3: False)

    assert not dep.deploy_preview(TAG)
    assert compose.read_text() == PREVIEW_COMPOSE


def test_deploy_prod_rolls_back_when_the_new_image_does_not_land(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(PROD_COMPOSE)
    monkeypatch.setattr(dep, "PROD_COMPOSE", compose)
    puts: list[str] = []
    monkeypatch.setattr(
        dep, "portainer_get_stack", lambda stack_id: ("airlie", [{"name": "K", "value": "v"}])
    )
    monkeypatch.setattr(dep, "portainer_put_stack", lambda stack_id, name, text, env: puts.append(text))
    monkeypatch.setattr(dep, "wait_for_images", lambda names, tag, timeout_s=300, interval_s=3: False)
    monkeypatch.setattr(dep, "wait_healthy", lambda container, port, timeout_s=180, interval_s=3: False)

    assert not dep.deploy_prod(TAG)
    assert len(puts) == 2
    assert puts[0].count(TAG) == 2 and puts[1] == PROD_COMPOSE


def test_deploy_prod_succeeds_when_both_containers_report_the_new_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(PROD_COMPOSE)
    monkeypatch.setattr(dep, "PROD_COMPOSE", compose)
    puts: list[str] = []
    monkeypatch.setattr(dep, "portainer_get_stack", lambda stack_id: ("airlie", []))
    monkeypatch.setattr(dep, "portainer_put_stack", lambda stack_id, name, text, env: puts.append(text))
    seen: list[list[str]] = []

    def fake_images(names: list[str], tag: str, timeout_s: int = 300, interval_s: int = 3) -> bool:
        seen.append(names)
        return True

    monkeypatch.setattr(dep, "wait_for_images", fake_images)
    monkeypatch.setattr(dep, "wait_healthy", lambda container, port, timeout_s=180, interval_s=3: True)

    assert dep.deploy_prod(TAG)
    assert len(puts) == 1
    assert seen == [["airlie", "airlie-telegram"]]


def test_wait_for_images_requires_every_container_on_the_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        dep,
        "run_cmd",
        lambda argv, cwd=None, timeout=600: (
            "/airlie airlie-handbuild-bbbbbbbb:latest\n/airlie-telegram airlie-handbuild-bbbbbbbb:latest"
        ),
    )
    assert not dep.wait_for_images(["airlie", "airlie-telegram"], TAG, timeout_s=0, interval_s=0)
    monkeypatch.setattr(
        dep,
        "run_cmd",
        lambda argv, cwd=None, timeout=600: (
            "/airlie airlie-handbuild-01234567:latest\n/airlie-telegram airlie-handbuild-01234567:latest"
        ),
    )
    assert dep.wait_for_images(["airlie", "airlie-telegram"], TAG, timeout_s=0, interval_s=0)


def test_wait_healthy_probes_inside_the_container_over_the_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    # A step container sits on the Woodpecker bridge: the host's loopback is not
    # there (and the bridge gateway's published ports time out on this NAS), so
    # the probe runs in the target container itself, via the mounted socket.
    seen: list[list[str]] = []

    def fake_run(argv: list[str], cwd: str | None = None, timeout: int = 600) -> str:
        seen.append(argv)
        if len(seen) < 3:
            raise dep.DeployError("container not answering yet")
        return ""

    monkeypatch.setattr(dep, "run_cmd", fake_run)
    assert dep.wait_healthy("airlie-preview", 8090, timeout_s=10, interval_s=0)
    assert seen[0][:3] == ["docker", "exec", "airlie-preview"]
    assert "127.0.0.1:8090/health" in seen[0][-1]


def test_main_rejects_bad_args() -> None:
    assert dep.main(["deploy.py"]) == 2
    assert dep.main(["deploy.py", "bogus", TAG]) == 2
