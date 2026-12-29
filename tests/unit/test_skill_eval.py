"""Skill eval: loaders, both arms through FakeEngine, judge grading, benchmark aggregation."""

from __future__ import annotations

import json
import statistics
from pathlib import Path

import pytest

from airlie.bench.skill_eval import (
    ARMS,
    GRADE_MAX_TOKENS,
    SkillCase,
    SkillEvalError,
    aggregate,
    grade_case,
    grade_iteration,
    latest_iteration,
    load_evals,
    load_skill,
    next_iteration,
    read_feedback,
    render,
    run_case,
    run_iteration,
    slugify,
)
from airlie.config import Sampling
from airlie.engine import FakeEngine, FakeReply

SKILL_TEXT = "---\nname: demo-skill\nsummary: does things\n---\n# demo-skill\nFollow the steps exactly.\n"


def make_skill(tmp_path: Path, *, name: str = "demo-skill", evals: dict | None = None) -> Path:
    d = tmp_path / "demo"
    (d / "evals" / "files").mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(SKILL_TEXT if name == "demo-skill" else f"---\nname: {name}\n---\n# {name}\n")
    (d / "evals" / "files" / "in.csv").write_text("a,b\n1,2\n")
    data = evals or {
        "skill_name": name,
        "evals": [
            {
                "id": 1,
                "prompt": "clean the csv",
                "expected_output": "a cleaned csv",
                "files": ["evals/files/in.csv"],
                "assertions": ["the reply mentions rows", "the reply is not empty"],
            }
        ],
    }
    (d / "evals" / "evals.json").write_text(json.dumps(data))
    return d


# ---- loaders ----


def test_load_skill_uses_frontmatter_name_and_whole_text(tmp_path: Path) -> None:
    skill = load_skill(make_skill(tmp_path))
    assert skill.name == "demo-skill"
    assert skill.text == SKILL_TEXT  # the whole file is what the with_skill arm is given
    assert load_skill(make_skill(tmp_path, name="other")).name == "other"


def test_load_skill_without_frontmatter_name_falls_back_to_dir(tmp_path: Path) -> None:
    d = tmp_path / "plain"
    d.mkdir()
    (d / "SKILL.md").write_text("# plain\nDo the thing.\n")
    assert load_skill(d).name == "plain"


def test_load_skill_without_skill_md_raises(tmp_path: Path) -> None:
    with pytest.raises(SkillEvalError, match="no SKILL.md"):
        load_skill(tmp_path)


def test_load_evals_resolves_files_and_keeps_assertions_optional(tmp_path: Path) -> None:
    d = make_skill(
        tmp_path,
        evals={
            "skill_name": "demo-skill",
            "evals": [{"id": 7, "prompt": "p", "expected_output": "e"}],
        },
    )
    (case,) = load_evals(d)
    assert (case.id, case.prompt, case.expected_output) == (7, "p", "e")
    assert case.files == () and case.assertions == ()
    d2 = make_skill(tmp_path / "with-files")
    (case2,) = load_evals(d2)
    assert case2.files == (d2 / "evals" / "files" / "in.csv",)
    assert case2.assertions == ("the reply mentions rows", "the reply is not empty")


@pytest.mark.parametrize(
    "data,match",
    [
        ({"skill_name": "s", "evals": []}, "non-empty"),
        ({"skill_name": "s", "evals": [{"prompt": "p", "expected_output": "e"}]}, "id"),
        ({"skill_name": "s", "evals": [{"id": 1, "expected_output": "e"}]}, "prompt"),
        ({"skill_name": "s", "evals": [{"id": 1, "prompt": "p"}]}, "expected_output"),
        ({"evals": [{"id": 1, "prompt": "p", "expected_output": "e"}]}, "skill_name"),
        ({"skill_name": "s", "evals": [{"id": 1, "prompt": "p", "expected_output": "e", "nope": 1}]}, "nope"),
        (
            {"skill_name": "s", "evals": [{"id": 1, "prompt": "p", "expected_output": "e"}], "extra": 1},
            "extra",
        ),
    ],
)
def test_load_evals_errors_name_the_path_and_key(tmp_path: Path, data: dict, match: str) -> None:
    d = make_skill(tmp_path, evals=data)
    with pytest.raises(SkillEvalError, match=match):
        load_evals(d)


def test_load_evals_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(SkillEvalError, match="evals.json"):
        load_evals(tmp_path)


@pytest.mark.parametrize(
    "files,match",
    [
        (["../secret.txt"], "outside the skill directory"),  # a parent escape
        (["evals/../../secret.txt"], "outside the skill directory"),
        (["/etc/hosts"], "outside the skill directory"),  # absolute
        (["evals/files/../../../etc/hosts"], "outside the skill directory"),
    ],
)
def test_load_evals_rejects_an_input_file_outside_the_skill_dir(
    tmp_path: Path, files: list, match: str
) -> None:
    """`files` is inlined into the engine request, so a path that leaves the skill directory would leak
    a file the eval never owned into the prompt and into `request.json`."""
    (tmp_path / "secret.txt").write_text("hunter2")
    d = make_skill(
        tmp_path,
        evals={
            "skill_name": "demo-skill",
            "evals": [{"id": 1, "prompt": "p", "expected_output": "e", "files": files}],
        },
    )
    with pytest.raises(SkillEvalError, match=match):
        load_evals(d)


def test_load_evals_rejects_a_symlink_that_leaves_the_skill_dir(tmp_path: Path) -> None:
    """The escape check resolves, so a link inside the skill tree pointing out is caught too."""
    (tmp_path / "outside.txt").write_text("hunter2")
    d = make_skill(tmp_path)
    (d / "evals" / "files" / "link.txt").symlink_to(tmp_path / "outside.txt")
    (d / "evals" / "evals.json").write_text(
        json.dumps(
            {
                "skill_name": "demo-skill",
                "evals": [
                    {"id": 1, "prompt": "p", "expected_output": "e", "files": ["evals/files/link.txt"]}
                ],
            }
        )
    )
    with pytest.raises(SkillEvalError, match="outside the skill directory"):
        load_evals(d)


@pytest.mark.parametrize(
    "evals,match",
    [
        ([{"id": True, "prompt": "p", "expected_output": "e"}], "integer"),  # bool is an int subclass
        ([{"id": "1", "prompt": "p", "expected_output": "e"}], "integer"),
        ([{"id": 1.0, "prompt": "p", "expected_output": "e"}], "integer"),
        (
            [
                {"id": 1, "prompt": "p", "expected_output": "e"},
                {"id": 1, "prompt": "q", "expected_output": "f"},
            ],
            "duplicate eval id 1",
        ),
        (
            [
                {"id": 1, "prompt": "p", "expected_output": "e"},
                {"id": 2, "prompt": "p", "expected_output": "e"},
            ],
            None,
        ),  # distinct ids are fine
        (
            [{"id": 1, "prompt": "p", "expected_output": "e", "files": "evals/files/in.csv"}],
            "'files' must be a list",
        ),
        (
            [{"id": 1, "prompt": "p", "expected_output": "e", "assertions": "the reply is not empty"}],
            "'assertions' must be a list",
        ),
    ],
)
def test_load_evals_rejects_colliding_and_malformed_cases(
    tmp_path: Path, evals: list, match: str | None
) -> None:
    d = make_skill(tmp_path, evals={"skill_name": "demo-skill", "evals": evals})
    if match is None:
        assert [c.id for c in load_evals(d)] == [1, 2]
        return
    with pytest.raises(SkillEvalError, match=match):
        load_evals(d)


def test_next_iteration_scans_existing(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    assert next_iteration(ws) == 1
    assert latest_iteration(ws) is None
    (ws / "iteration-1").mkdir(parents=True)
    (ws / "iteration-2").mkdir()
    (ws / "iteration-x").mkdir()  # not a number: ignored
    (ws / "iteration-4").write_text("not a directory")  # ignored
    assert next_iteration(ws) == 3
    assert latest_iteration(ws) == 2


def test_slugify() -> None:
    assert slugify("Demo Skill v2") == "demo-skill-v2"


# ---- runs ----


async def test_run_iteration_gives_both_arms_and_writes_artifacts(tmp_path: Path) -> None:
    d = make_skill(tmp_path)
    skill = load_skill(d)
    (case,) = load_evals(d)
    eng = FakeEngine({"architect": [FakeReply(text="clean reply words")] * 2})
    iter_dir = tmp_path / "iteration-1"
    ran = await run_iteration(
        eng, skill, [case], iter_dir=iter_dir, role="architect", sampling=Sampling(), max_tokens=100
    )
    assert ran == ["eval-1/with_skill", "eval-1/without_skill"]
    with_req, without_req = eng.requests
    assert with_req.messages[0].role == "system" and SKILL_TEXT in with_req.messages[0].content
    assert without_req.messages[0].role == "user"  # the baseline gets no skill
    assert all(m.role == "user" for m in without_req.messages)
    user = with_req.messages[1].content
    assert "clean the csv" in user and "a,b" in user  # prompt + inlined input file
    for arm in ARMS:
        out = iter_dir / "eval-1" / arm
        assert (out / "outputs" / "reply.md").read_text() == "clean reply words"
        timing = json.loads((out / "timing.json").read_text())
        assert timing["total_tokens"] > 0 and timing["duration_ms"] >= 0
        assert json.loads((out / "request.json").read_text())["role"] == "architect"


async def test_run_iteration_resumes_and_force_redoes(tmp_path: Path) -> None:
    d = make_skill(tmp_path)
    skill, (case,) = load_skill(d), load_evals(d)
    iter_dir = tmp_path / "iteration-1"
    done = iter_dir / "eval-1" / "without_skill" / "outputs"
    done.mkdir(parents=True)
    (done / "reply.md").write_text("old")
    eng = FakeEngine({"architect": [FakeReply(text="fresh")] * 3})  # 1 resumed run + 2 forced
    ran = await run_iteration(
        eng, skill, [case], iter_dir=iter_dir, role="architect", sampling=Sampling(), max_tokens=100
    )
    assert ran == ["eval-1/with_skill"]  # the existing arm was skipped
    ran = await run_iteration(
        eng,
        skill,
        [case],
        iter_dir=iter_dir,
        role="architect",
        sampling=Sampling(),
        max_tokens=100,
        force=True,
    )
    assert ran == ["eval-1/with_skill", "eval-1/without_skill"]  # force redoes both
    assert (done / "reply.md").read_text() == "fresh"


async def test_run_case_with_missing_input_file_names_the_eval(tmp_path: Path) -> None:
    d = make_skill(
        tmp_path,
        evals={
            "skill_name": "demo-skill",
            "evals": [{"id": 3, "prompt": "p", "expected_output": "e", "files": ["evals/files/gone.csv"]}],
        },
    )
    (case,) = load_evals(d)
    eng = FakeEngine({"architect": [FakeReply(text="x")]})
    with pytest.raises(SkillEvalError, match="eval 3"):
        await run_case(
            eng,
            load_skill(d),
            case,
            arm="with_skill",
            out_dir=tmp_path / "out",
            role="architect",
            sampling=Sampling(),
            max_tokens=10,
        )


# ---- grading ----


def _judge_json(results: list[dict]) -> str:
    return json.dumps(
        {"assertion_results": results, "summary": {"passed": 99, "total": 99, "pass_rate": 1.0}}
    )


async def test_grade_case_writes_grading_with_framework_summary(tmp_path: Path) -> None:
    d = make_skill(tmp_path)
    (case,) = load_evals(d)
    out = tmp_path / "arm"
    (out / "outputs").mkdir(parents=True)
    (out / "outputs" / "reply.md").write_text("a cleaned csv with 2 rows")
    eng = FakeEngine(
        {
            "judge": [
                FakeReply(
                    text=_judge_json(
                        [
                            {"text": "the reply mentions rows", "passed": True, "evidence": "says '2 rows'"},
                            {
                                "text": "the reply is not empty",
                                "passed": True,
                                "evidence": "",
                            },  # no evidence: not a PASS
                        ]
                    )
                )
            ]
        }
    )
    path = await grade_case(eng, case, out_dir=out, judge_role="judge", sampling=Sampling())
    assert path == out / "grading.json"
    grading = json.loads(path.read_text())
    assert grading["summary"] == {
        "passed": 1,
        "failed": 1,
        "total": 2,
        "pass_rate": 0.5,
    }  # judge's own summary ignored
    assert grading["assertion_results"][1] == {
        "text": "the reply is not empty",
        "passed": False,
        "evidence": "PASS claimed with no evidence",
    }
    assert eng.requests[0].max_tokens == GRADE_MAX_TOKENS


async def test_grade_case_unparsable_judge_fails_every_assertion(tmp_path: Path) -> None:
    d = make_skill(tmp_path)
    (case,) = load_evals(d)
    out = tmp_path / "arm"
    (out / "outputs").mkdir(parents=True)
    (out / "outputs" / "reply.md").write_text("whatever")
    eng = FakeEngine({"judge": [FakeReply(text="I think it looks good!")]})
    await grade_case(eng, case, out_dir=out, judge_role="judge", sampling=Sampling())
    grading = json.loads((out / "grading.json").read_text())
    assert grading["summary"]["failed"] == 2
    assert all(r["evidence"] == "judge returned unparsable output" for r in grading["assertion_results"])


async def test_grade_case_partial_judge_results_mark_the_rest(tmp_path: Path) -> None:
    d = make_skill(tmp_path)
    (case,) = load_evals(d)
    out = tmp_path / "arm"
    (out / "outputs").mkdir(parents=True)
    (out / "outputs" / "reply.md").write_text("x")
    eng = FakeEngine(
        {
            "judge": [
                FakeReply(
                    text=_judge_json([{"text": "the reply mentions rows", "passed": True, "evidence": "e"}])
                )
            ]
        }
    )
    await grade_case(eng, case, out_dir=out, judge_role="judge", sampling=Sampling())
    grading = json.loads((out / "grading.json").read_text())
    assert grading["assertion_results"][1]["evidence"] == "no result for this assertion"


async def test_grade_case_without_reply_raises(tmp_path: Path) -> None:
    d = make_skill(tmp_path)
    (case,) = load_evals(d)
    eng = FakeEngine({"judge": [FakeReply(text="{}")]})
    with pytest.raises(SkillEvalError, match="no run to grade"):
        await grade_case(eng, case, out_dir=tmp_path / "missing", judge_role="judge", sampling=Sampling())


@pytest.mark.parametrize(
    "verdict,evidence",
    [
        ("false", "says nothing"),  # the string "false" is not a PASS
        ("no", "says nothing"),
        (1, "says nothing"),
        (None, "says nothing"),
        (True, "  "),  # whitespace evidence is no evidence
        (True, 42),  # evidence must be a string, not something to str()
    ],
)
async def test_grade_case_never_scores_a_non_boolean_pass(
    tmp_path: Path, verdict: object, evidence: object
) -> None:
    """`bool("false")` is True, so a lenient `bool(...)` turns the judge's string "false" into a PASS."""
    d = make_skill(tmp_path)
    (case,) = load_evals(d)
    out = tmp_path / "arm"
    (out / "outputs").mkdir(parents=True)
    (out / "outputs" / "reply.md").write_text("x")
    eng = FakeEngine(
        {"judge": [FakeReply(text=_judge_json([{"text": "a", "passed": verdict, "evidence": evidence}]))]}
    )
    await grade_case(eng, case, out_dir=out, judge_role="judge", sampling=Sampling())
    grading = json.loads((out / "grading.json").read_text())
    assert grading["summary"] == {"passed": 0, "failed": 2, "total": 2, "pass_rate": 0.0}
    assert grading["assertion_results"][0]["passed"] is False


async def test_grade_case_maps_results_by_position_and_ignores_the_judges_text(
    tmp_path: Path,
) -> None:
    """The judge is asked for one result per assertion in order; a result is taken at its index even when
    the judge wrote a different `text`, so a misordered reply is graded against the wrong assertion and
    labelled with the assertion's own text. Pinned here because it is deliberate, not an oversight."""
    d = make_skill(tmp_path)
    (case,) = load_evals(d)
    out = tmp_path / "arm"
    (out / "outputs").mkdir(parents=True)
    (out / "outputs" / "reply.md").write_text("x")
    eng = FakeEngine(
        {
            "judge": [
                FakeReply(
                    text=_judge_json(
                        [  # swapped: each result carries the *other* assertion's text
                            {"text": "the reply is not empty", "passed": True, "evidence": "e1"},
                            {"text": "the reply mentions rows", "passed": False, "evidence": "e2"},
                        ]
                    )
                )
            ]
        }
    )
    await grade_case(eng, case, out_dir=out, judge_role="judge", sampling=Sampling())
    grading = json.loads((out / "grading.json").read_text())
    assert [(r["text"], r["passed"]) for r in grading["assertion_results"]] == [
        ("the reply mentions rows", True),  # position 0 wins over the judge's text
        ("the reply is not empty", False),
    ]


async def test_grade_iteration_skips_cases_without_assertions(tmp_path: Path) -> None:
    d = make_skill(
        tmp_path,
        evals={"skill_name": "demo-skill", "evals": [{"id": 1, "prompt": "p", "expected_output": "e"}]},
    )
    skill, (case,) = load_skill(d), load_evals(d)
    iter_dir = tmp_path / "iteration-1"
    eng = FakeEngine({"architect": [FakeReply(text="x")] * 2, "judge": []})
    await run_iteration(
        eng, skill, [case], iter_dir=iter_dir, role="architect", sampling=Sampling(), max_tokens=10
    )
    graded = await grade_iteration(eng, [case], iter_dir=iter_dir, judge_role="judge", sampling=Sampling())
    assert graded == []  # no assertions yet: nothing to grade
    assert not (iter_dir / "eval-1" / "with_skill" / "grading.json").exists()


# ---- aggregation and report ----


def _write_arm(iter_dir: Path, eval_name: str, arm: str, *, pass_rate: float, tokens: int, ms: int) -> None:
    d = iter_dir / eval_name / arm
    d.mkdir(parents=True)
    (d / "grading.json").write_text(
        json.dumps(
            {
                "assertion_results": [],
                "summary": {"passed": 1, "failed": 0, "total": 1, "pass_rate": pass_rate},
            }
        )
    )
    (d / "timing.json").write_text(json.dumps({"total_tokens": tokens, "duration_ms": ms}))


def _cases(*ids: int) -> list[SkillCase]:
    return [SkillCase(id=i, prompt="p", expected_output="e", assertions=("a",)) for i in ids]


def test_aggregate_computes_means_stddev_and_delta(tmp_path: Path) -> None:
    iter_dir = tmp_path / "iteration-1"
    _write_arm(iter_dir, "eval-1", "with_skill", pass_rate=1.0, tokens=100, ms=2000)
    _write_arm(iter_dir, "eval-1", "without_skill", pass_rate=0.5, tokens=50, ms=1000)
    _write_arm(iter_dir, "eval-2", "with_skill", pass_rate=0.0, tokens=300, ms=4000)
    _write_arm(iter_dir, "eval-2", "without_skill", pass_rate=0.5, tokens=50, ms=1000)
    b = aggregate(iter_dir, _cases(1, 2))["run_summary"]
    assert b["with_skill"]["pass_rate"]["mean"] == pytest.approx(0.5)
    assert b["with_skill"]["pass_rate"]["stddev"] == pytest.approx(
        statistics.stdev([1.0, 0.0]), abs=1e-4
    )  # rounded to 4 places
    assert b["without_skill"]["pass_rate"] == {"mean": 0.5, "stddev": 0.0}
    assert b["delta"] == pytest.approx({"pass_rate": 0.0, "time_seconds": 2.0, "tokens": 150.0})
    assert b["with_skill"]["time_seconds"]["mean"] == pytest.approx(3.0)
    assert b["with_skill"]["tokens"]["mean"] == pytest.approx(200.0)


def test_aggregate_of_an_empty_iteration_is_zeros(tmp_path: Path) -> None:
    b = aggregate(tmp_path / "nothing", _cases(1))["run_summary"]
    assert b["with_skill"]["pass_rate"] == {"mean": 0.0, "stddev": 0.0}
    assert b["delta"]["pass_rate"] == 0.0


def test_aggregate_ignores_evals_that_are_not_in_the_case_set(tmp_path: Path) -> None:
    """A stale `eval-*` directory — an eval deleted from evals.json, or one an earlier `--only` run
    left behind — must not move this iteration's numbers."""
    iter_dir = tmp_path / "iteration-1"
    _write_arm(iter_dir, "eval-1", "with_skill", pass_rate=1.0, tokens=100, ms=2000)
    _write_arm(iter_dir, "eval-1", "without_skill", pass_rate=1.0, tokens=100, ms=2000)
    _write_arm(iter_dir, "eval-9", "with_skill", pass_rate=0.0, tokens=999, ms=999)
    _write_arm(iter_dir, "eval-9", "without_skill", pass_rate=0.0, tokens=999, ms=999)
    b = aggregate(iter_dir, _cases(1))
    assert b["run_summary"]["with_skill"]["pass_rate"]["mean"] == 1.0
    assert b["run_summary"]["with_skill"]["tokens"]["mean"] == 100.0
    assert b["evals"] == {"total": 1, "paired": {"pass_rate": 1, "time_seconds": 1, "tokens": 1}}


def test_aggregate_delta_only_covers_evals_where_both_arms_measured(tmp_path: Path) -> None:
    """One arm missing an artifact must not leave the delta comparing two different sets of evals."""
    iter_dir = tmp_path / "iteration-1"
    _write_arm(iter_dir, "eval-1", "with_skill", pass_rate=1.0, tokens=100, ms=2000)
    _write_arm(iter_dir, "eval-1", "without_skill", pass_rate=0.0, tokens=100, ms=2000)
    _write_arm(iter_dir, "eval-2", "with_skill", pass_rate=0.0, tokens=100, ms=2000)  # no baseline arm
    b = aggregate(iter_dir, _cases(1, 2))
    assert b["run_summary"]["with_skill"]["pass_rate"]["mean"] == pytest.approx(0.5)  # both evals
    assert b["run_summary"]["delta"]["pass_rate"] == 1.0  # eval-1 only: 1.0 - 0.0
    assert b["evals"]["paired"]["pass_rate"] == 1


def test_aggregate_of_a_malformed_artifact_names_the_path(tmp_path: Path) -> None:
    iter_dir = tmp_path / "iteration-1"
    _write_arm(iter_dir, "eval-1", "with_skill", pass_rate=1.0, tokens=100, ms=2000)
    _write_arm(iter_dir, "eval-1", "without_skill", pass_rate=0.5, tokens=50, ms=1000)
    broken = iter_dir / "eval-1" / "with_skill" / "grading.json"
    broken.write_text('{"assertion_results": [')  # truncated mid-write
    with pytest.raises(SkillEvalError, match="unreadable artifact"):
        aggregate(iter_dir, _cases(1))
    broken.write_text(json.dumps({"summary": {"pass_rate": "high"}}))
    with pytest.raises(SkillEvalError, match="pass_rate"):
        aggregate(iter_dir, _cases(1))


def test_render_reports_delta_and_feedback(tmp_path: Path) -> None:
    iter_dir = tmp_path / "iteration-1"
    _write_arm(iter_dir, "eval-1", "with_skill", pass_rate=1.0, tokens=100, ms=2000)
    _write_arm(iter_dir, "eval-1", "without_skill", pass_rate=0.5, tokens=50, ms=1000)
    (iter_dir / "feedback.json").write_text(json.dumps({"eval-1": "missing axis labels", "eval-2": ""}))
    skill = load_skill(make_skill(tmp_path))
    text = render(skill, 1, aggregate(iter_dir, _cases(1)), iter_dir)
    assert "skill eval demo-skill: iteration 1" in text
    assert "with_skill" in text and "delta" in text and "+0.50" in text
    assert "feedback eval-1: missing axis labels" in text
    assert "eval-2" not in text  # empty feedback is not printed


def test_read_feedback_tolerates_a_bad_file(tmp_path: Path) -> None:
    (tmp_path / "feedback.json").write_text("not json")
    assert read_feedback(tmp_path) == {}
    assert read_feedback(tmp_path / "none") == {}
