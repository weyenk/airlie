"""The committed homenet stack: four services — three on one image, plus the companion Postgres —
and the one config all three airlie containers read.

These read the shipped files rather than a fixture copy, because the failures they exist for are drift
between files that must agree — a service renamed in compose while the adapter's `serve_url` still names
the old one; a key renamed in the schema that leaves the shipped config unloadable (the
`chat.personas` → `chat.agents` rename did exactly that, and nothing in the suite noticed, because
nothing loaded this file); a third service that the deploy script quietly never recreates.
"""

from __future__ import annotations

import importlib.util
import shutil
import urllib.parse
from pathlib import Path
from typing import Any

import pytest
import yaml

from airlie.config.load import load_config

ROOT = Path(__file__).resolve().parents[2]
STACK = ROOT / "deploy" / "homenet"

SCRIPT = ROOT / "scripts" / "deploy_prod.py"
_spec = importlib.util.spec_from_file_location("deploy_prod", SCRIPT)
assert _spec and _spec.loader
dp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dp)


def compose() -> dict[str, Any]:
    return yaml.safe_load((STACK / "docker-compose.yml").read_text())  # type: ignore[no-any-return]


def stack_config() -> dict[str, Any]:
    return yaml.safe_load((STACK / "airlie.yaml").read_text())  # type: ignore[no-any-return]


def _has_dsn_source(service: dict[str, Any]) -> bool:
    return "AIRLIE_COMPANION_DSN" in service.get("environment", {}) or "stack.env" in service.get(
        "env_file", []
    )


def test_the_stack_runs_serve_the_two_adapters_and_companion_side_by_side() -> None:
    services = compose()["services"]

    assert set(services) == {"airlie", "telegram", "telegram-ashley", "companion"}


def test_companion_is_postgres_not_an_airlie_image_and_serves_serve() -> None:
    """The companion store replaces the old qwen-telegram stack's apple-db. It keeps a hand-edited
    Postgres line (never a release digest) — pgvector, because the knowledge table's DDL creates
    the vector extension and plain postgres:16 refuses it — and publishes no host port. Serve does
    not gate on it: a healthy-dependency would make one unhealthy database a whole-product outage."""
    services = compose()["services"]
    companion = services["companion"]

    assert companion["image"] == "pgvector/pgvector:pg16"
    assert "ports" not in companion
    assert "healthcheck" in companion
    assert "depends_on" not in services["airlie"]
    # The password is a stack Env entry, never a literal in git.
    assert companion["environment"]["POSTGRES_PASSWORD"].startswith("${AIRLIE_COMPANION_PASSWORD:?")
    assert _has_dsn_source(services["airlie"])


def test_the_services_come_from_one_image_and_the_adapters_only_change_the_command() -> None:
    services = compose()["services"]
    serve = services["airlie"]

    assert "command" not in serve, "serve is the image's own CMD"
    for name, container in (("telegram", "airlie-telegram"), ("telegram-ashley", "airlie-telegram-ashley")):
        adapter = services[name]
        assert adapter["command"] == ["airlie", "telegram"]
        assert adapter["image"] == serve["image"]
        assert adapter["container_name"] == container


def test_the_deploy_script_recreates_every_service_the_stack_defines() -> None:
    """The recreate names services rather than discovering them, so a service added to the stack and
    not to the script keeps running its old image forever."""
    assert set(dp.SERVICES) == set(compose()["services"])


@pytest.mark.parametrize("service_name", ["telegram", "telegram-ashley"])
def test_the_adapters_publish_nothing_because_they_only_call_out(service_name: str) -> None:
    adapter = compose()["services"][service_name]

    assert "ports" not in adapter, "polling needs no inbound route, which is the point of polling"
    assert "healthcheck" not in adapter, "a poller holds no port to ask"


def test_the_adapter_mounts_the_config_and_state_it_needs_to_survive_a_redeploy() -> None:
    adapter, serve = compose()["services"]["telegram"], compose()["services"]["airlie"]

    mounts = set(adapter["volumes"])
    assert "./airlie.yaml:/etc/airlie/airlie.yaml:ro" in mounts
    assert "./prompts:/etc/airlie/prompts:ro" in mounts
    # Its own store lives in the shared volume, so the per-person credentials survive the container.
    assert set(serve["volumes"]) <= mounts


def test_the_second_adapter_keeps_its_store_in_a_volume_of_its_own() -> None:
    """Two adapters sharing one state root would write the same telegram.sqlite file name over each
    other's store, so the second gets a declared volume of its own — and does not take the shared one."""
    services = compose()["services"]
    mounts = set(services["telegram-ashley"]["volumes"])

    assert "./airlie.yaml:/etc/airlie/airlie.yaml:ro" in mounts
    assert "./prompts:/etc/airlie/prompts:ro" in mounts
    assert "airlie-state:/home/airlie/.local/state/airlie" not in mounts
    assert "telegram-ashley-state:/home/airlie/.local/state/airlie" in mounts
    assert "telegram-ashley-state" in compose()["volumes"]


def test_the_config_names_a_serve_the_stack_actually_defines() -> None:
    """serve_url is read inside the adapter container, where 127.0.0.1 is the container itself. Naming a
    service that isn't in this file is the other way that fails, and it fails at the first message."""
    host = urllib.parse.urlsplit(stack_config()["telegram"]["serve_url"]).hostname

    assert host in compose()["services"]


def test_each_adapter_gets_its_own_bot_token_and_the_engine_vars_it_loads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All three airlie containers load the same config, and an unexpanded `${VAR}` in an engine's
    base_url is a load error — so the adapters need the engine entries even though they never call the
    engine. They also open the companion store at startup, so they need the DSN as well: with
    companion.enabled true a missing one is a startup error, and the container crash-loops rather than
    answering anyone. Each adapter's token must interpolate a different stack Env entry: two pollers on
    one token is not a thing Telegram allows — the second gets a 409 and updates split between them."""
    services = compose()["services"]
    tokens = {}
    for name in ("telegram", "telegram-ashley"):
        adapter = services[name]["environment"]
        assert "AIRLIE_TELEGRAM_BOT_TOKEN" in adapter
        assert "AIRLIE_WORKFLOW_BASE_URL" in adapter
        assert _has_dsn_source(services[name])
        tokens[name] = adapter["AIRLIE_TELEGRAM_BOT_TOKEN"]
    assert tokens["telegram"] != tokens["telegram-ashley"]


def test_the_config_shipped_to_the_only_prod_environment_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Load it the way the container does: this file at /etc/airlie/airlie.yaml with the release's
    prompts beside it, since every role's prompt file has to exist next to the config."""
    monkeypatch.setenv("AIRLIE_WORKFLOW_BASE_URL", "http://192.168.4.34:8000/v1")
    monkeypatch.setenv("AIRLIE_WORKFLOW_API_KEY", "test-key")
    shutil.copy(STACK / "airlie.yaml", tmp_path / "airlie.yaml")
    shutil.copytree(ROOT / "prompts", tmp_path / "prompts")

    cfg = load_config(tmp_path / "airlie.yaml", tmp_path / "no-local-overrides.yaml")

    assert cfg.telegram.enabled is True
    assert cfg.telegram.public_url is None, "this stack polls: no public URL, so no webhook secret"
    assert cfg.telegram.users, "someone has to be allowed to talk to it"


def test_voice_notes_ship_switched_off_because_no_endpoint_belongs_in_git() -> None:
    """The transcription endpoint is the operator's, pointed at on the box — the same reason the chat
    engine's URL arrives as `${AIRLIE_WORKFLOW_BASE_URL}` from the environment instead of as a value
    here. What this file does guarantee is the three knobs' names, since a rename would otherwise
    silently drop voice notes back to a refusal nobody notices."""
    audio = stack_config()["telegram"]["audio"]

    assert audio["provider"] == "" and audio["base_url"] == ""
    # api_key_env is deliberately absent, which is how the documented default — the
    # AIRLIE_TELEGRAM_AUDIO_API_KEY Env entry — stays the thing that names the key.
    assert set(audio) == {"provider", "model", "base_url"}


@pytest.mark.parametrize("service_name", ["airlie", "telegram", "telegram-ashley"])
def test_service_reads_stack_env_for_the_dsn(service_name: str) -> None:
    service = compose()["services"][service_name]

    assert service["env_file"] == ["stack.env"]
    assert _has_dsn_source(service)


@pytest.mark.parametrize("service_name", ["airlie", "telegram", "telegram-ashley"])
def test_stack_env_dsn_is_not_replaced_by_a_blank_environment_entry(service_name: str) -> None:
    environment = compose()["services"][service_name].get("environment", {})

    assert environment.get("AIRLIE_COMPANION_DSN") not in (
        "",
        "${AIRLIE_COMPANION_DSN}",
        "${AIRLIE_COMPANION_DSN:-}",
    )


@pytest.mark.parametrize("service_name", ["airlie", "telegram", "telegram-ashley"])
def test_service_mounts_the_local_config_override(service_name: str) -> None:
    service = compose()["services"][service_name]
    expected = "./airlie.local.yaml:/etc/airlie/airlie.local.yaml:ro"

    assert expected in service["volumes"]


def test_homenet_embeddings_endpoint_is_left_to_the_local_override() -> None:
    embeddings = stack_config()["companion"]["embeddings"]

    # The model and the key's env NAME are config, not endpoints: the base_url (the Studio's LAN
    # address) is the one thing left to the box's airlie.local.yaml override, never in git.
    assert embeddings == {"model": "Embedded", "api_key_env": "AIRLIE_WORKFLOW_API_KEY"}
