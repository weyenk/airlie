"""`airlie bench skill-eval` from the command line: phases, iteration choice, and errors said cleanly."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from typer.testing import CliRunner

from airlie import cli
from airlie.engine import FakeEngine, FakeReply

runner = CliRunner()

SKILL_TEXT = "---\nname: demo-skill\nsummary: does things\n---\n# demo-skill\nFollow the steps.\n"


def write_cfg(tmp_path: Path) -> Path:
    d = tmp_path / "cfg"
    d.mkdir(exist_ok=True)
    # architect/judge are the eval's own roles; the rest satisfy config's default role references
    roles = ("architect", "judge", "summarizer", "aggregator")
    for role in roles:
        (d / f"{role}.md").write_text(f"# {role}\n")
    data = {
        "version": 1,
        "engines": {"main": {"kind": "http", "base_url": "http://x/v1", "models": ["base"]}},
        "models": {"base": {}},
        "roles": {r: {"prompt": f"{r}.md", "model": "base"} for r in roles},
    }
    p = d / "airlie.yaml"
    p.write_text(yaml.safe_dump(data))
    return p


def make_skill(tmp_path: Path, evals: list[dict] | None = None) -> Path:
    d = tmp_path / "demo"
    (d / "evals" / "files").mkdir(parents=True)
    (d / "SKILL.md").write_text(SKILL_TEXT)
    (d / "evals" / "files" / "in.csv").write_text("a,b\n1,2\n")
    (d / "evals" / "evals.json").write_text(
        json.dumps(
            {
                "skill_name": "demo-skill",
                "evals": evals
                or [
                    {
                        "id": 1,
                        "prompt": "clean the csv",
                        "expected_output": "a cleaned csv",
                        "files": ["evals/files/in.csv"],
                        "assertions": ["the reply mentions rows"],
                    }
                ],
            }
        )
    )
    return d


def judge_reply(passed: bool = True) -> FakeReply:
    return FakeReply(
        text=json.dumps(
            {
                "assertion_results": [
                    {"text": "the reply mentions rows", "passed": passed, "evidence": "says '2 rows'"}
                ]
            }
        )
    )


def engine(*, pass_rate_replies: int = 1) -> FakeEngine:
    """One run reply per arm, then one judge reply per arm per iteration."""
    return FakeEngine(
        {
            "architect": [FakeReply(text="a cleaned csv with 2 rows")] * (2 * pass_rate_replies),
            "judge": [judge_reply()] * (2 * pass_rate_replies),
        }
    )


def flat(text: str) -> str:
    """Rich wraps a long message at the terminal width, which splits a phrase across lines depending on
    how wide the runner happened to be — so match against the unwrapped text."""
    return " ".join(text.split())


def invoke(tmp_path: Path, skill: Path, *args: str):  # type: ignore[no-untyped-def]
    return runner.invoke(
        cli.app,
        [
            "bench",
            "skill-eval",
            str(skill),
            "--workspace",
            str(tmp_path / "ws"),
            "--config",
            str(write_cfg(tmp_path)),
            *args,
        ],
    )


def test_a_full_iteration_runs_grades_and_writes_a_benchmark(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    eng = engine()
    monkeypatch.setattr(cli, "_http_engine", lambda cfg, name: eng)
    res = invoke(tmp_path, make_skill(tmp_path))
    assert res.exit_code == 0, flat(res.output)
    assert "ran 2 arm(s)" in flat(res.output) and "graded 2 arm(s)" in flat(res.output)
    assert "with_skill" in flat(res.output) and "delta" in flat(res.output)
    bench = json.loads((tmp_path / "ws" / "iteration-1" / "benchmark.json").read_text())
    assert bench["run_summary"]["with_skill"]["pass_rate"]["mean"] == 1.0
    assert bench["evals"] == {"total": 1, "paired": {"pass_rate": 1, "time_seconds": 1, "tokens": 1}}


def test_no_grade_runs_but_writes_no_benchmark(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The documented first round has no assertions yet; aggregating anyway would report pass 0.00."""
    eng = engine()
    monkeypatch.setattr(cli, "_http_engine", lambda cfg, name: eng)
    skill = make_skill(tmp_path, evals=[{"id": 1, "prompt": "p", "expected_output": "e"}])
    res = invoke(tmp_path, skill, "--no-grade")
    assert res.exit_code == 0, flat(res.output)
    assert "ran 2 arm(s)" in flat(res.output)
    assert "no grading" in flat(res.output)
    arm = tmp_path / "ws" / "iteration-1" / "eval-1" / "with_skill"
    assert (arm / "outputs" / "reply.md").is_file()
    assert not (tmp_path / "ws" / "iteration-1" / "benchmark.json").exists()
    assert len(eng.requests) == 2  # the judge was never called


def test_no_run_without_an_iteration_grades_the_latest_one(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    skill = make_skill(tmp_path)
    ws = tmp_path / "ws"
    first = ws / "iteration-1" / "eval-1"
    for arm in ("with_skill", "without_skill"):
        (first / arm / "outputs").mkdir(parents=True)
        (first / arm / "outputs" / "reply.md").write_text("an old reply")
        (first / arm / "timing.json").write_text(json.dumps({"total_tokens": 10, "duration_ms": 5}))
    eng = FakeEngine({"judge": [judge_reply(), judge_reply()]})
    monkeypatch.setattr(cli, "_http_engine", lambda cfg, name: eng)
    res = invoke(tmp_path, skill, "--no-run")  # iteration-2 does not exist yet
    assert res.exit_code == 0, flat(res.output)
    assert (first / "with_skill" / "grading.json").is_file()
    assert (ws / "iteration-1" / "benchmark.json").is_file()
    assert not (ws / "iteration-2").exists()


def test_no_run_with_no_iteration_at_all_says_so(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cli, "_http_engine", lambda cfg, name: engine())
    res = invoke(tmp_path, make_skill(tmp_path), "--no-run")
    assert res.exit_code == 1
    assert "no iteration to grade" in flat(res.output)


def test_no_run_names_a_missing_iteration(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cli, "_http_engine", lambda cfg, name: engine())
    res = invoke(tmp_path, make_skill(tmp_path), "--no-run", "--iteration", "7")
    assert res.exit_code == 1 and "no iteration at" in flat(res.output)


def test_no_run_and_no_grade_together_do_nothing(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cli, "_http_engine", lambda cfg, name: engine())
    res = invoke(tmp_path, make_skill(tmp_path), "--no-run", "--no-grade")
    assert res.exit_code == 1 and "do nothing" in flat(res.output)


def test_a_missing_input_file_is_said_not_traced(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A SkillEvalError from the run phase must leave as the clean red line the load phase uses."""
    monkeypatch.setattr(cli, "_http_engine", lambda cfg, name: engine())
    skill = make_skill(
        tmp_path,
        evals=[
            {
                "id": 1,
                "prompt": "p",
                "expected_output": "e",
                "files": ["evals/files/gone.csv"],
                "assertions": ["a"],
            }
        ],
    )
    res = invoke(tmp_path, skill)
    assert res.exit_code == 1
    assert "eval 1: cannot read input file" in flat(res.output)
    assert "Traceback" not in flat(res.output)


def test_a_bad_evals_json_is_said_before_any_run(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    eng = engine()
    monkeypatch.setattr(cli, "_http_engine", lambda cfg, name: eng)
    skill = make_skill(
        tmp_path,
        evals=[{"id": 1, "prompt": "p", "expected_output": "e", "files": ["../secret.txt"]}],
    )
    res = invoke(tmp_path, skill)
    assert res.exit_code == 1 and "outside the skill directory" in flat(res.output)
    assert eng.requests == []  # nothing was sent to the engine


def test_only_runs_and_aggregates_the_named_evals(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cli, "_http_engine", lambda cfg, name: engine(pass_rate_replies=2))
    skill = make_skill(
        tmp_path,
        evals=[
            {"id": 1, "prompt": "p", "expected_output": "e", "assertions": ["a"]},
            {"id": 2, "prompt": "q", "expected_output": "f", "assertions": ["b"]},
        ],
    )
    res = invoke(tmp_path, skill, "--only", "2")
    assert res.exit_code == 0, flat(res.output)
    iter_dir = tmp_path / "ws" / "iteration-1"
    assert (iter_dir / "eval-2" / "with_skill").is_dir() and not (iter_dir / "eval-1").exists()
    bench = json.loads((iter_dir / "benchmark.json").read_text())
    assert bench["evals"]["total"] == 1


def test_an_unknown_role_is_refused(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cli, "_http_engine", lambda cfg, name: engine())
    res = invoke(tmp_path, make_skill(tmp_path), "--role", "nobody")
    assert res.exit_code == 1 and "unknown role 'nobody'" in flat(res.output)


def test_an_unknown_only_id_is_refused(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cli, "_http_engine", lambda cfg, name: engine())
    res = invoke(tmp_path, make_skill(tmp_path), "--only", "9")
    assert res.exit_code == 1 and "no eval with id [9]" in flat(res.output)
