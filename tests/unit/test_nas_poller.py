"""deploy/nas-poller/poller.py: polling decides, preview gates, prod waits.

Pure logic only — the docker, Portainer and HTTP seams are monkeypatched, so
nothing here touches a NAS. The file is loaded by path, as tests/unit/test_deploy_prod.py
does for scripts/deploy_prod.py.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "nas-poller" / "poller.py"
spec = importlib.util.spec_from_file_location("nas_poller", SCRIPT)
assert spec and spec.loader
poller = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poller)

SHA = "0123456789abcdef0123456789abcdef01234567"
TAG = "airlie-handbuild-01234567:latest"

PREVIEW_COMPOSE = """\
services:
  airlie:
    image: airlie-handbuild-aaaaaaaa:latest
    container_name: airlie-preview
    ports:
      - "18091:8090"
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


def test_image_tag_is_the_first_eight_chars(tmp_path: Path) -> None:
    assert poller.image_tag_for_sha(SHA) == TAG


def test_swap_image_lines_rewrites_handbuilds_only() -> None:
    new_text, count = poller.swap_image_lines(PROD_COMPOSE, TAG)
    assert count == 2
    assert new_text.count(TAG) == 2
    assert "airlie-handbuild-bbbbbbbb" not in new_text


def test_swap_image_lines_leaves_other_images_alone() -> None:
    new_text, count = poller.swap_image_lines(PREVIEW_COMPOSE, TAG)
    assert count == 1
    assert "postgres:16" in new_text
    assert "airlie-handbuild-aaaaaaaa" not in new_text


def test_parse_commit_sha_requires_a_string_sha() -> None:
    assert poller.parse_commit_sha({"sha": SHA}) == SHA
    with pytest.raises(poller.PollerError):
        poller.parse_commit_sha({"sha": 42})
    with pytest.raises(poller.PollerError):
        poller.parse_commit_sha("not a dict")


def test_should_build_skips_seen_and_pending_shas() -> None:
    state = poller.default_state()
    assert poller.should_build(state, SHA, now=1000.0)
    state["last_built_sha"] = SHA
    assert not poller.should_build(state, SHA, now=1000.0)
    state = poller.make_pending(poller.default_state(), SHA, TAG)
    assert not poller.should_build(state, SHA, now=1000.0)


def test_should_build_retries_after_failed_backoff() -> None:
    state = poller.default_state()
    state["last_failed_sha"] = SHA
    state["last_failed_at"] = 1000.0
    assert not poller.should_build(state, SHA, now=1000.0 + poller.RETRY_AFTER_S - 1)
    assert poller.should_build(state, SHA, now=1000.0 + poller.RETRY_AFTER_S + 1)


def test_make_pending_supersedes_an_older_pending() -> None:
    state = poller.make_pending(poller.default_state(), "a" * 40, "airlie-handbuild-aaaaaaaa:latest")
    state = poller.make_pending(state, SHA, TAG)
    assert state["pending"] == {"sha": SHA, "image": TAG, "created_at": state["pending"]["created_at"]}
    assert state["pending"]["sha"] == SHA


def test_state_round_trips_and_missing_file_is_default(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    assert poller.load_state(path) == poller.default_state()
    state = poller.make_pending(poller.default_state(), SHA, TAG)
    poller.save_state(path, state)
    assert poller.load_state(path)["pending"]["sha"] == SHA


def test_portainer_payload_round_trips_env_verbatim() -> None:
    env = [{"name": "SECRET", "value": "do-not-log"}]
    payload = poller.portainer_update_payload("airlie", PROD_COMPOSE, env)
    assert payload == {"Name": "airlie", "StackFileContent": PROD_COMPOSE, "Env": env}
    assert payload["Env"] is env


def _healthy(monkeypatch: pytest.MonkeyPatch, *ports: int) -> None:
    def fake_health(url: str, timeout_s: int = 180, interval_s: int = 3) -> bool:
        return any(f":{port}/health" in url for port in ports)

    monkeypatch.setattr(poller, "wait_healthy", fake_health)


def test_deploy_preview_swaps_backs_up_and_health_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preview_dir = tmp_path / "airlie-preview"
    preview_dir.mkdir()
    compose = preview_dir / "docker-compose.yml"
    compose.write_text(PREVIEW_COMPOSE)
    monkeypatch.setattr(poller, "PREVIEW_DIR", preview_dir)
    monkeypatch.setattr(poller, "PREVIEW_HEALTH_URL", "http://127.0.0.1:18091/health")
    commands: list[list[str]] = []
    monkeypatch.setattr(poller, "run_cmd", lambda argv, cwd=None, timeout=600: commands.append(argv) or "")
    monkeypatch.setattr(poller, "wait_for_images", lambda names, tag, timeout_s=300, interval_s=3: True)
    _healthy(monkeypatch, 18091)

    assert poller.deploy_preview(TAG, SHA)
    assert TAG in compose.read_text()
    assert (preview_dir / "docker-compose.yml.bak-pre-01234567").read_text() == PREVIEW_COMPOSE
    assert commands == [["docker", "compose", "-f", str(compose), "up", "-d", "airlie"]]


def test_deploy_preview_restores_the_backup_when_health_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preview_dir = tmp_path / "airlie-preview"
    preview_dir.mkdir()
    compose = preview_dir / "docker-compose.yml"
    compose.write_text(PREVIEW_COMPOSE)
    monkeypatch.setattr(poller, "PREVIEW_DIR", preview_dir)
    monkeypatch.setattr(poller, "PREVIEW_HEALTH_URL", "http://127.0.0.1:18091/health")
    monkeypatch.setattr(poller, "run_cmd", lambda argv, cwd=None, timeout=600: "")
    monkeypatch.setattr(poller, "wait_for_images", lambda names, tag, timeout_s=300, interval_s=3: False)
    monkeypatch.setattr(poller, "wait_healthy", lambda url, timeout_s=180, interval_s=3: False)

    assert not poller.deploy_preview(TAG, SHA)
    assert compose.read_text() == PREVIEW_COMPOSE


def test_deploy_prod_puts_swapped_compose_and_env_then_rolls_back_on_unhealthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(PROD_COMPOSE)
    monkeypatch.setattr(poller, "PROD_COMPOSE", compose)
    monkeypatch.setattr(poller, "PROD_HEALTH_URL", "http://127.0.0.1:18090/health")
    puts: list[tuple[str, str, list]] = []
    monkeypatch.setattr(
        poller, "portainer_get_stack", lambda stack_id: ("airlie", [{"name": "K", "value": "v"}])
    )

    def fake_put(stack_id: int, name: str, text: str, env: list) -> None:
        puts.append((name, text, env))

    monkeypatch.setattr(poller, "portainer_put_stack", fake_put)
    monkeypatch.setattr(poller, "wait_for_images", lambda names, tag, timeout_s=300, interval_s=3: False)
    monkeypatch.setattr(poller, "wait_healthy", lambda url, timeout_s=180, interval_s=3: False)

    assert not poller.deploy_prod(TAG)
    assert len(puts) == 2  # new image, then rollback to the original
    assert puts[0][1].count(TAG) == 2
    assert puts[0][2] == [{"name": "K", "value": "v"}]
    assert puts[1][1] == PROD_COMPOSE


def test_deploy_prod_succeeds_when_containers_report_the_new_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(PROD_COMPOSE)
    monkeypatch.setattr(poller, "PROD_COMPOSE", compose)
    puts: list[str] = []
    monkeypatch.setattr(poller, "portainer_get_stack", lambda stack_id: ("airlie", []))
    monkeypatch.setattr(poller, "portainer_put_stack", lambda stack_id, name, text, env: puts.append(text))
    seen: list[list[str]] = []

    def fake_images(names: list[str], tag: str, timeout_s: int = 300, interval_s: int = 3) -> bool:
        seen.append(names)
        return True

    monkeypatch.setattr(poller, "wait_for_images", fake_images)
    monkeypatch.setattr(poller, "wait_healthy", lambda url, timeout_s=180, interval_s=3: True)

    assert poller.deploy_prod(TAG)
    assert len(puts) == 1  # no rollback
    assert seen == [["airlie", "airlie-telegram"]]


def test_wait_for_images_requires_every_container_on_the_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        poller,
        "run_cmd",
        lambda argv, cwd=None, timeout=600: (
            "/airlie airlie-handbuild-bbbbbbbb:latest\n/airlie-telegram airlie-handbuild-bbbbbbbb:latest"
        ),
    )
    assert not poller.wait_for_images(["airlie", "airlie-telegram"], TAG, timeout_s=0, interval_s=0)
    monkeypatch.setattr(
        poller,
        "run_cmd",
        lambda argv, cwd=None, timeout=600: (
            "/airlie airlie-handbuild-01234567:latest\n/airlie-telegram airlie-handbuild-01234567:latest"
        ),
    )
    assert poller.wait_for_images(["airlie", "airlie-telegram"], TAG, timeout_s=0, interval_s=0)


def test_approve_and_reject_move_state_and_keep_pending_on_prod_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path = tmp_path / "state.json"
    state = poller.make_pending(poller.default_state(), SHA, TAG)
    poller.save_state(state_path, state)

    monkeypatch.setattr(poller, "deploy_prod", lambda tag: False)
    assert not poller.approve_pending(state_path)
    assert poller.load_state(state_path)["pending"]["image"] == TAG  # kept for retry

    monkeypatch.setattr(poller, "deploy_prod", lambda tag: True)
    assert poller.approve_pending(state_path)
    loaded = poller.load_state(state_path)
    assert loaded["pending"] is None
    assert loaded["last_good_prod"] == TAG
    assert loaded["last_built_sha"] == SHA

    # Reject clears pending and marks the sha built, so the poller does not rebuild it.
    poller.save_state(state_path, poller.make_pending(poller.default_state(), SHA, TAG))
    assert poller.reject_pending(state_path)
    loaded = poller.load_state(state_path)
    assert loaded["pending"] is None
    assert loaded["last_built_sha"] == SHA


def test_process_new_sha_blocks_pending_only_after_preview_is_healthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(poller, "sync_checkout", lambda sha: tmp_path)
    monkeypatch.setattr(poller, "build_image", lambda checkout, sha: TAG)
    monkeypatch.setattr(poller, "deploy_preview", lambda tag, sha: True)
    poller.process_new_sha(SHA, state_path)
    state = poller.load_state(state_path)
    assert state["pending"]["sha"] == SHA
    assert state["last_good_preview"] == TAG

    # A preview failure records the failure and leaves no pending.
    state_path.unlink()
    monkeypatch.setattr(poller, "deploy_preview", lambda tag, sha: False)
    poller.process_new_sha(SHA, state_path)
    state = poller.load_state(state_path)
    assert state["pending"] is None
    assert state["last_failed_sha"] == SHA


def test_render_page_shows_pending_without_leaking_a_token() -> None:
    state = poller.make_pending(poller.default_state(), SHA, TAG)
    page = poller.render_page(state)
    assert SHA in page and TAG in page
    assert "POLLER_APPROVE_TOKEN" not in page
    assert str(json.dumps(state)) not in page
