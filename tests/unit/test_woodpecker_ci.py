"""The Woodpecker test gate: .woodpecker/ci.yml replaces the GitHub Actions
pipeline's test stages; preview deploys wait for it, and main's prod pipeline
is deploy-only — the merge is the gate.

Structure checks only; running the gate needs the NAS (see
deploy/woodpecker/README.md).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str) -> dict:
    return yaml.safe_load((ROOT / ".woodpecker" / name).read_text())


def _steps(name: str) -> list[dict]:
    return [s for s in _load(name)["steps"] if isinstance(s, dict)]


def _by_name(name: str) -> dict:
    return {s["name"]: s for s in _steps("ci.yml")}


def test_ci_runs_on_manual_pipelines_on_pr_branches_only() -> None:
    # Main deliberately does not match: the merge is the prod gate and the
    # preview pipeline already gated the exact image prod pulls — a pyramid
    # re-run on main only delayed every deploy behind it.
    assert _load("ci.yml")["when"] == [{"event": "manual", "evaluate": 'CI_COMMIT_BRANCH != "main"'}]


def test_ci_covers_the_test_pyramid_in_order() -> None:
    names = [step["name"] for step in _steps("ci.yml")]
    assert names == [
        "build-test-image",
        "static",
        "web-hub",
        "unit",
        "functional",
        "contract",
        "integration",
        "e2e",
        "journey",
        "performance",
        "security",
    ]


def test_test_layers_run_inside_the_test_image_offline() -> None:
    steps = _by_name("ci.yml")
    for layer in ("unit", "functional", "contract", "integration", "journey", "performance", "security"):
        assert steps[layer]["image"] == "airlie-test"
        assert steps[layer]["network_mode"] == "none"
        assert steps[layer]["commands"] == [f"python scripts/run_layer.py {layer}"]
    # 15000 ms for the 4-core NAS, not the GitHub runner's 1000: see the comment in ci.yml.
    assert steps["unit"]["environment"] == {"AIRLIE_TEST_BUDGET_MS": "15000"}


def test_static_and_web_hub_use_the_expected_gates() -> None:
    steps = _by_name("ci.yml")
    assert steps["static"]["commands"] == ["ruff check .", "ruff format --check .", "mypy"]
    assert "task web:gate" in steps["web-hub"]["commands"]
    assert "task hub:gate" in steps["web-hub"]["commands"]
    assert steps["web-hub"]["image"] == "node:26-slim"


def test_e2e_builds_its_own_image_and_needs_the_docker_socket() -> None:
    e2e = _by_name("ci.yml")["e2e"]
    assert e2e["image"] == "docker:cli"
    assert "/var/run/docker.sock:/var/run/docker.sock" in e2e["volumes"]
    assert any("ops/e2e/Containerfile" in cmd for cmd in e2e["commands"])
    # Woodpecker has no per-step retry, so the step carries its own: one retry, only
    # after a failure, so a flake costs minutes instead of a pipeline re-run.
    assert e2e["commands"] == [
        "docker buildx build --load -t airlie-e2e -f ops/e2e/Containerfile .",
        "docker run --rm airlie-e2e || docker run --rm airlie-e2e",
    ]


def test_deploy_prod_step_gets_the_portainer_url_from_a_secret() -> None:
    # deploy.py's default PORTAINER_URL is the host loopback (127.0.0.1:19900);
    # on the Woodpecker bridge that loopback is the step container's own, so the
    # stack GET was refused (pipeline 26). The NAS address comes from a repo
    # secret (a real endpoint never goes in git); network_mode: host is gated
    # behind a trusted repo by the workflow linter, so it is not an option.
    deploy = next(s for s in _steps("prod.yml") if s["name"] == "deploy-prod")
    assert deploy["environment"]["PORTAINER_URL"] == {"from_secret": "portainer_url"}
    assert "network_mode" not in deploy


def test_preview_waits_for_ci_and_prod_is_deploy_only() -> None:
    # Preview deploys start only after the gate is green; prod carries no
    # dependency — on main the pipeline is deploy-only (ci does not match
    # main), and on a PR branch prod does not match at all.
    assert _load("preview.yml")["depends_on"] == ["ci"]
    assert "depends_on" not in _load("prod.yml")
    for name in ("preview.yml", "prod.yml"):
        assert _load(name)["concurrency"] == 1


def test_deploy_workflows_gate_on_branch_not_a_variable() -> None:
    # Gating on a variable made UI selection fail ("does not match its
    # conditions") unless DEPLOY_TARGET was typed in, and let that variable
    # spoof prod from a PR branch. The branch is authoritative instead.
    assert _load("preview.yml")["when"] == [{"event": "manual", "evaluate": 'CI_COMMIT_BRANCH != "main"'}]
    assert _load("prod.yml")["when"] == [{"event": "manual", "evaluate": 'CI_COMMIT_BRANCH == "main"'}]
    for name in ("preview.yml", "prod.yml"):
        assert "DEPLOY_TARGET" not in (ROOT / ".woodpecker" / name).read_text()


def test_prod_pulls_the_promoted_image_from_the_release_registry() -> None:
    # The build-once promotion flow: the PR's preview pipeline builds and pushes
    # the image to GHCR; prod pulls that same image instead of rebuilding. The
    # promote SHA is passed from trigger.py via the promote.sha file. Both
    # secrets fail closed, and the registry reference stays a secret so no real
    # endpoint is in git.
    steps = {s["name"]: s for s in _steps("prod.yml")}
    pull = steps["pull-and-tag"]
    assert pull["image"] == "docker:cli"
    assert "/var/run/docker.sock:/var/run/docker.sock" in pull["volumes"]
    assert pull["environment"]["RELEASE_REGISTRY"]["from_secret"] == "release_registry"
    assert pull["environment"]["REGISTRY_TOKEN"]["from_secret"] == "registry_token"
    assert any("promote.sha" in cmd for cmd in pull["commands"])
    assert any(".prod-tag" in cmd for cmd in pull["commands"])
    assert any('docker pull "$RELEASE_REGISTRY:$PROMOTE_SHA"' in cmd for cmd in pull["commands"])
    assert any("docker tag" in cmd for cmd in pull["commands"])
    assert "ghcr.io" not in (ROOT / ".woodpecker" / "prod.yml").read_text()


def test_preview_pushes_the_built_image_to_the_release_registry() -> None:
    # The build-once promotion flow: preview builds the image, deploys it to
    # airlie-preview, then pushes it to GHCR tagged with the PR head SHA. This
    # is the image that will be promoted to prod. Both secrets fail closed.
    steps = {s["name"]: s for s in _steps("preview.yml")}
    push = steps["push-image"]
    assert push["depends_on"] == ["deploy-preview"]
    assert push["image"] == "docker:cli"
    assert "/var/run/docker.sock:/var/run/docker.sock" in push["volumes"]
    assert push["environment"]["RELEASE_REGISTRY"]["from_secret"] == "release_registry"
    assert push["environment"]["REGISTRY_TOKEN"]["from_secret"] == "registry_token"
    assert any(".preview-tag" in cmd for cmd in push["commands"])
    assert any('docker push "$RELEASE_REGISTRY:$SHA8"' in cmd for cmd in push["commands"])
    assert any("exit 1" in cmd for cmd in push["commands"])
    assert "ghcr.io" not in (ROOT / ".woodpecker" / "preview.yml").read_text()


def test_no_step_overrides_the_generated_entrypoint() -> None:
    # Woodpecker builds the entrypoint itself ("/bin/sh", "-c", the CI_SCRIPT
    # decoder) and carries the commands in CI_SCRIPT. Setting `entrypoint`
    # replaces it, so the commands never run: "/bin/sh: -c requires an argument".
    for name in ("ci.yml", "preview.yml", "prod.yml"):
        for step in _steps(name):
            assert "entrypoint" not in step, f"{name} step {step['name']} sets entrypoint"


def test_ci_does_not_override_the_workspace_base() -> None:
    # Woodpecker bind-mounts the per-workflow volume at `workspace.base`, so
    # `base: /` makes every non-clone step fail to start ("destination can't
    # be '/'"). The defaults are what the clone step already uses.
    assert "workspace" not in _load("ci.yml")


def test_ci_has_no_github_actions_remnants() -> None:
    text = (ROOT / ".woodpecker" / "ci.yml").read_text()
    assert "uses:" not in text
    assert "${{" not in text
    assert "GITHUB_" not in text


def test_preview_and_prod_hand_the_tag_through_the_workspace() -> None:
    # Each step is a fresh container; only the per-workflow volume persists, so
    # the /tmp/tag.txt the build step wrote was gone by the deploy step and the
    # tag arrived empty. The tag crosses in a file in the checkout itself.
    for name, tagfile in (("preview.yml", ".preview-tag"), ("prod.yml", ".prod-tag")):
        text = (ROOT / ".woodpecker" / name).read_text()
        assert "/tmp/tag.txt" not in text
        assert tagfile in text


def test_commands_do_not_use_brace_form_variables() -> None:
    # Woodpecker envsubst's the whole YAML at compile time and replaces unknown
    # brace-form variables with the empty string before the shell sees them — the
    # web-hub go-task URL once compiled to task_linux_.tar.gz and 404'd. Bare $NAME
    # and $(...) pass through to the shell untouched, which is what the steps use.
    brace = re.compile(r"\$\{")
    for name in ("ci.yml", "preview.yml", "prod.yml"):
        for step in _steps(name):
            for cmd in step["commands"]:
                assert not brace.search(cmd), f"{name} step {step['name']}: ${{...}} is envsubst'd away"
