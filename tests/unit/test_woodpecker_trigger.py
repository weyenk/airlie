"""deploy/woodpecker/trigger.py: what new GitHub work becomes a Woodpecker run.

Pure decision logic only; the GitHub and Woodpecker HTTP seams are
monkeypatched. Nothing here touches the NAS or GitHub.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "woodpecker" / "trigger.py"
spec = importlib.util.spec_from_file_location("woodpecker_trigger", SCRIPT)
assert spec and spec.loader
trig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trig)

MAIN_SHA = "a" * 40
PR_SHA = "b" * 40
PR_SHA_2 = "c" * 40


def pr(number: int, ref: str, sha: str) -> dict:
    return {"number": number, "head": {"ref": ref, "sha": sha}}


def head(number: int, ref: str, sha: str) -> dict:
    """Decide_triggers takes parse_pr_heads output, not raw GitHub PRs."""
    return {"number": number, "branch": ref, "sha": sha}


def test_parse_helpers_extract_only_well_formed_work() -> None:
    assert trig.parse_main_sha({"sha": MAIN_SHA}) == MAIN_SHA
    with pytest.raises(RuntimeError):
        trig.parse_main_sha({"sha": 42})
    heads = trig.parse_pr_heads([pr(7, "feat/x", PR_SHA), {"number": 8, "head": {"ref": "no-sha"}}])
    assert heads == [{"number": 7, "branch": "feat/x", "sha": PR_SHA}]
    assert trig.parse_pr_heads("not a list") == []


def test_new_main_triggers_prod_and_new_pr_triggers_preview() -> None:
    triggers = trig.decide_triggers(trig.default_state(), MAIN_SHA, [head(7, "feat/x", PR_SHA)])
    # No variables: the branch alone selects preview vs prod in Woodpecker.
    assert triggers == [
        {"kind": "main", "branch": "main", "sha": MAIN_SHA},
        {"kind": "pr", "branch": "feat/x", "sha": PR_SHA, "number": "7"},
    ]


def test_seen_shas_do_not_retrigger() -> None:
    state = trig.default_state()
    state = trig.record_triggered(state, trig.decide_triggers(state, MAIN_SHA, [])[0])
    state = trig.record_triggered(
        state, trig.decide_triggers(state, MAIN_SHA, [head(7, "feat/x", PR_SHA)])[0]
    )
    assert trig.decide_triggers(state, MAIN_SHA, [head(7, "feat/x", PR_SHA)]) == []


def test_new_pr_head_retiggers_preview() -> None:
    state = trig.record_triggered(
        trig.default_state(),
        trig.decide_triggers(trig.default_state(), MAIN_SHA, [head(7, "feat/x", PR_SHA)])[0],
    )
    assert trig.decide_triggers(state, MAIN_SHA, [head(7, "feat/x", PR_SHA_2)])[0]["sha"] == PR_SHA_2


def test_repo_lookup_uses_the_woodpecker_internal_id(monkeypatch: pytest.MonkeyPatch) -> None:
    assert trig.parse_repo_lookup({"id": 42, "full_name": "weyenk/airlie"}) == 42
    assert trig.parse_repo_lookup({"id": "42"}) is None
    assert trig.parse_repo_lookup({"full_name": "weyenk/airlie"}) is None

    monkeypatch.setattr(trig, "WOODPECKER_TOKEN", "tok")
    monkeypatch.setattr(trig, "WOODPECKER_REPO_ID", 0)
    monkeypatch.setattr(trig, "_repo_id_cache", None)
    calls: list[str] = []

    def fake_http(method: str, url: str, headers=None, body=None, timeout=30):
        calls.append(url)
        return 200, '{"id": 42, "full_name": "weyenk/airlie"}'

    monkeypatch.setattr(trig, "http_request", fake_http)
    assert trig.lookup_repo_id() == 42
    assert trig.lookup_repo_id() == 42  # cached, no second lookup
    assert calls == [f"{trig.WOODPECKER_URL}/api/repos/lookup/weyenk/airlie"]


def test_woodpecker_trigger_resolves_repo_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trig, "WOODPECKER_TOKEN", "tok")
    monkeypatch.setattr(trig, "WOODPECKER_REPO_ID", 0)
    monkeypatch.setattr(trig, "_repo_id_cache", None)
    seen: list[str] = []

    def fake_http(method: str, url: str, headers=None, body=None, timeout=30):
        seen.append(url)
        if "lookup" in url:
            return 200, '{"id": 42, "full_name": "weyenk/airlie"}'
        return 200, "{}"

    monkeypatch.setattr(trig, "http_request", fake_http)
    assert trig.woodpecker_trigger("main")
    assert seen == [
        f"{trig.WOODPECKER_URL}/api/repos/lookup/weyenk/airlie",
        f"{trig.WOODPECKER_URL}/api/repos/42/pipelines",
    ]


def test_woodpecker_trigger_separates_queued_from_nothing_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Woodpecker answers 204 when no workflow in the branch matches the manual
    # event — its own UI warns "no workflow to run" for the same response.
    # That is not a started run, and must not be logged as one.
    monkeypatch.setattr(trig, "WOODPECKER_TOKEN", "tok")
    monkeypatch.setattr(trig, "WOODPECKER_REPO_ID", 42)
    logged: list[str] = []
    monkeypatch.setattr(trig, "log", logged.append)

    monkeypatch.setattr(
        trig, "http_request", lambda method, url, headers=None, body=None, timeout=30: (204, "")
    )
    assert trig.woodpecker_trigger("main") is True
    assert any("nothing queued" in line for line in logged)

    logged.clear()
    monkeypatch.setattr(
        trig, "http_request", lambda method, url, headers=None, body=None, timeout=30: (500, "boom")
    )
    assert trig.woodpecker_trigger("main") is False


def test_poll_once_triggers_and_records_only_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path = tmp_path / "trigger-state.json"
    monkeypatch.setattr(
        trig, "github_get", lambda path: {"sha": MAIN_SHA} if "commits" in path else [pr(7, "feat/x", PR_SHA)]
    )
    calls: list[tuple[str, dict]] = []

    def fake_trigger(branch: str) -> bool:
        calls.append(branch)
        return branch == "main"  # PR trigger fails; it must not be recorded.

    monkeypatch.setattr(trig, "woodpecker_trigger", fake_trigger)
    trig.poll_once(state_path)
    state = json.loads(state_path.read_text())
    assert state["main_sha"] == MAIN_SHA
    assert state["prs"] == {}
    assert calls == ["main", "feat/x"]

    # Next poll: main is recorded, the failed PR trigger retries.
    calls.clear()
    monkeypatch.setattr(trig, "woodpecker_trigger", lambda branch: calls.append(branch) or True)
    trig.poll_once(state_path)
    assert calls == ["feat/x"]
    assert json.loads(state_path.read_text())["prs"] == {"7": PR_SHA}


def test_promote_sha_exists_before_any_pipeline_is_triggered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The prod pipeline reads the file in its first step. record_triggered()
    # marks main as seen, so a write after the trigger loop has no "main
    # advanced" signal left on the happy path — pipeline 49 failed on exactly
    # that: the file was never written and pull-and-tag died on cat.
    promote = tmp_path / "promote.sha"
    monkeypatch.setattr(trig, "PROMOTE_SHA_FILE", promote)
    monkeypatch.setattr(
        trig,
        "github_get",
        lambda path: {"sha": MAIN_SHA} if "commits" in path else [pr(7, "feat/x", PR_SHA)],
    )
    existed_at_trigger: list[bool] = []

    def fake_trigger(branch: str) -> bool:
        existed_at_trigger.append(promote.exists())
        return True

    monkeypatch.setattr(trig, "woodpecker_trigger", fake_trigger)
    trig.poll_once(tmp_path / "trigger-state.json")
    assert existed_at_trigger == [True, True]
    assert promote.read_text() == PR_SHA[:8]
