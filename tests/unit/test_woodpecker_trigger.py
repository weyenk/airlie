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
    assert triggers == [
        {"kind": "main", "branch": "main", "sha": MAIN_SHA, "variables": {"DEPLOY_TARGET": "prod"}},
        {
            "kind": "pr",
            "branch": "feat/x",
            "sha": PR_SHA,
            "variables": {"DEPLOY_TARGET": "preview", "PR_NUMBER": "7"},
        },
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


def test_poll_once_triggers_and_records_only_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path = tmp_path / "trigger-state.json"
    monkeypatch.setattr(
        trig, "github_get", lambda path: {"sha": MAIN_SHA} if "commits" in path else [pr(7, "feat/x", PR_SHA)]
    )
    calls: list[tuple[str, dict]] = []

    def fake_trigger(branch: str, variables: dict) -> bool:
        calls.append((branch, variables))
        return branch == "main"  # PR trigger fails; it must not be recorded.

    monkeypatch.setattr(trig, "woodpecker_trigger", fake_trigger)
    trig.poll_once(state_path)
    state = json.loads(state_path.read_text())
    assert state["main_sha"] == MAIN_SHA
    assert state["prs"] == {}
    assert calls == [
        ("main", {"DEPLOY_TARGET": "prod"}),
        ("feat/x", {"DEPLOY_TARGET": "preview", "PR_NUMBER": "7"}),
    ]

    # Next poll: main is recorded, the failed PR trigger retries.
    calls.clear()
    monkeypatch.setattr(
        trig, "woodpecker_trigger", lambda branch, variables: calls.append((branch, variables)) or True
    )
    trig.poll_once(state_path)
    assert calls == [("feat/x", {"DEPLOY_TARGET": "preview", "PR_NUMBER": "7"})]
    assert json.loads(state_path.read_text())["prs"] == {"7": PR_SHA}
