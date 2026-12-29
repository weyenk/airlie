"""deploy/woodpecker/portainer.yml: the Portainer stack body that replaced
the plain docker compose setup. Structure checks only; the live cutover is
verified on the NAS (see deploy/woodpecker/README.md)."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
STACK = ROOT / "deploy" / "woodpecker" / "portainer.yml"


def _load() -> dict:
    return yaml.safe_load(STACK.read_text())


def test_stack_has_server_agent_and_prebuilt_trigger() -> None:
    services = _load()["services"]
    assert services["server"]["image"] == "woodpeckerci/woodpecker-server:v3"
    assert services["agent"]["image"] == "woodpeckerci/woodpecker-agent:v3"
    # Portainer deploys pre-built images; it does not build from a context.
    assert services["trigger"]["image"] == "woodpecker-trigger:latest"
    assert "build" not in services["trigger"]


def test_stack_loads_secrets_from_stack_env() -> None:
    # Portainer writes stack Env to stack.env but does not inject it; every
    # service must load it or the secrets silently never arrive.
    for service in _load()["services"].values():
        assert service["env_file"] == ["stack.env"]


def test_stack_keeps_host_networking_and_socket_access() -> None:
    services = _load()["services"]
    # Bridge egress to github.com:443 fails on this NAS.
    assert services["server"]["network_mode"] == "host"
    assert services["trigger"]["network_mode"] == "host"
    assert "/var/run/docker.sock:/var/run/docker.sock" in services["agent"]["volumes"]


def test_stack_uses_bind_mounts_for_state() -> None:
    services = _load()["services"]
    assert services["server"]["volumes"] == ["/volume1/Docker/woodpecker/data:/var/lib/woodpecker"]
    assert "/volume1/Docker/woodpecker/agent-conf:/etc/woodpecker" in services["agent"]["volumes"]
    assert services["trigger"]["volumes"] == ["/volume1/Docker/woodpecker/trigger-state:/state"]
