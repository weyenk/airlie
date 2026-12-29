"""Skill eval: the agentskills.io eval-driven loop through the Engine seam.

One iteration runs every eval twice — `with_skill` (the whole SKILL.md as the system prompt) and
`without_skill` (the baseline) — as a single completion each, grades the assertions with an LLM judge,
and aggregates `benchmark.json`. The methodology is transcribed at
`.qwen/skills/create-skill-evals/references/evaluating-skills.md`; that doc is authoritative and this
module follows it. A single completion cannot execute tool-using skills, so those are graded on what the
model would do, not on executed artifacts — see docs/bench/README.md, *Skill evals*.
"""

from __future__ import annotations

import json
import statistics
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from airlie.config import Sampling
from airlie.engine.protocol import Engine
from airlie.engine.types import GenRequest, Message
from airlie.skills.library import split_frontmatter

ARMS = ("with_skill", "without_skill")

METRICS = ("pass_rate", "time_seconds", "tokens")
"""What `benchmark.json` averages per config, and what the with/without delta is taken over."""

GRADE_MAX_TOKENS = 2048
"""Grading replies are JSON with quoted evidence; the judge role's own cap (256) is for YES/NO admissions."""


class SkillEvalError(RuntimeError):
    """The skill dir, the eval set or an input file is wrong; the message names the path or eval id."""


@dataclass(frozen=True)
class Skill:
    name: str
    text: str
    path: Path
    dir: Path


@dataclass(frozen=True)
class SkillCase:
    id: int
    prompt: str
    expected_output: str
    files: tuple[Path, ...] = ()
    assertions: tuple[str, ...] = ()


_TOP_KEYS = frozenset({"skill_name", "evals"})
_EVAL_KEYS = frozenset({"id", "prompt", "expected_output", "files", "assertions"})


def load_skill(skill_dir: Path) -> Skill:
    """The skill under test: its SKILL.md, whole text — that is what the with_skill arm is given."""
    path = skill_dir / "SKILL.md"
    if not path.is_file():
        raise SkillEvalError(f"no SKILL.md in {skill_dir}")
    text = path.read_text()
    meta, _ = split_frontmatter(text)
    return Skill(meta.get("name") or skill_dir.name, text, path, skill_dir)


def _input_file(root: Path, rel: str, where: str, eval_id: int) -> Path:
    """One `files` entry, resolved and required to stay inside the skill directory. `files` is authored
    beside `evals.json`, so an absolute path or a `..` (or a symlink out) would inline into the engine
    request a file the eval never owned."""
    candidate = (root / rel).resolve()
    if not candidate.is_relative_to(root):
        raise SkillEvalError(
            f"{where} (id {eval_id}): 'files' entry '{rel}' resolves outside the skill directory {root}"
        )
    return candidate


def load_evals(skill_dir: Path) -> list[SkillCase]:
    """`evals/evals.json` in the skill dir, the agentskills.io schema: skill_name + evals[] of
    id/prompt/expected_output/files/assertions. Unknown keys are errors naming the key."""
    path = skill_dir / "evals" / "evals.json"
    if not path.is_file():
        raise SkillEvalError(f"no {path}")
    root = skill_dir.resolve()
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise SkillEvalError(f"{path}: invalid JSON: {e}") from None
    if not isinstance(data, dict):
        raise SkillEvalError(f"{path}: top level must be an object with skill_name and evals")
    for key in data:
        if key not in _TOP_KEYS:
            raise SkillEvalError(f"{path}: unknown top-level key '{key}'")
    if "skill_name" not in data:
        raise SkillEvalError(f"{path}: missing 'skill_name'")
    evals = data.get("evals")
    if not isinstance(evals, list) or not evals:
        raise SkillEvalError(f"{path}: 'evals' must be a non-empty list")
    out: list[SkillCase] = []
    seen: set[int] = set()
    for i, item in enumerate(evals):
        where = f"{path} eval[{i}]"
        if not isinstance(item, dict):
            raise SkillEvalError(f"{where}: must be an object")
        for key in item:
            if key not in _EVAL_KEYS:
                raise SkillEvalError(f"{where}: unknown key '{key}'")
        if "id" not in item or type(item["id"]) is not int:  # a bool is an int subclass, and not an id
            raise SkillEvalError(f"{where}: 'id' must be an integer")
        if item["id"] in seen:
            raise SkillEvalError(f"{where}: duplicate eval id {item['id']}")
        seen.add(item["id"])
        prompt = item.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise SkillEvalError(f"{where} (id {item['id']}): 'prompt' must be a non-empty string")
        expected = item.get("expected_output")
        if not isinstance(expected, str) or not expected.strip():
            raise SkillEvalError(f"{where} (id {item['id']}): 'expected_output' must be a non-empty string")
        raw_files = item.get("files", [])
        if not isinstance(raw_files, list):  # a string would iterate character by character
            raise SkillEvalError(f"{where} (id {item['id']}): 'files' must be a list")
        files: list[Path] = []
        for rel in raw_files:
            if not isinstance(rel, str):
                raise SkillEvalError(f"{where} (id {item['id']}): 'files' entries must be strings")
            files.append(_input_file(root, rel, where, item["id"]))
        raw_assertions = item.get("assertions", [])
        if not isinstance(raw_assertions, list):
            raise SkillEvalError(f"{where} (id {item['id']}): 'assertions' must be a list")
        assertions: list[str] = []
        for a in raw_assertions:
            if not isinstance(a, str):
                raise SkillEvalError(f"{where} (id {item['id']}): 'assertions' entries must be strings")
            assertions.append(a)
        out.append(SkillCase(item["id"], prompt, expected, tuple(files), tuple(assertions)))
    return out


def eval_dir_name(case: SkillCase) -> str:
    return f"eval-{case.id}"


def slugify(name: str) -> str:
    return "".join(c.lower() if c.isalnum() else "-" for c in name).strip("-")


def latest_iteration(workspace: Path) -> int | None:
    """The highest numbered iteration that exists, None when the workspace holds none."""
    highest: int | None = None
    for p in workspace.glob("iteration-*"):
        if not p.is_dir():
            continue
        tail = p.name[len("iteration-") :]
        if tail.isdigit():
            highest = int(tail) if highest is None else max(highest, int(tail))
    return highest


def next_iteration(workspace: Path) -> int:
    latest = latest_iteration(workspace)
    return 1 if latest is None else latest + 1


def _user_text(case: SkillCase) -> str:
    parts = [case.prompt]
    for f in case.files:
        try:
            content = f.read_text(errors="replace")
        except OSError as e:
            raise SkillEvalError(f"eval {case.id}: cannot read input file {f}: {e}") from None
        parts.append(f"--- input file: {f} ---\n{content}")
    return "\n\n".join(parts)


def _system_text(skill: Skill) -> str:
    return (
        "You have the following skill installed. Follow it exactly when handling the user's request.\n\n"
        f'<skill name="{skill.name}">\n{skill.text}\n</skill>'
    )


async def run_case(
    engine: Engine,
    skill: Skill,
    case: SkillCase,
    *,
    arm: str,
    out_dir: Path,
    role: str,
    sampling: Sampling,
    max_tokens: int,
) -> Path:
    """One eval in one arm as a single completion; writes outputs/reply.md, request.json, timing.json."""
    if arm not in ARMS:
        raise SkillEvalError(f"unknown arm '{arm}'")
    messages: list[Message] = []
    if arm == "with_skill":
        messages.append(Message(role="system", content=_system_text(skill)))
    messages.append(Message(role="user", content=_user_text(case)))
    req = GenRequest(role=role, messages=messages, sampling=sampling, max_tokens=max_tokens)
    started = time.monotonic()
    res = await engine.generate(req)
    duration_ms = (time.monotonic() - started) * 1000.0
    (out_dir / "outputs").mkdir(parents=True, exist_ok=True)
    (out_dir / "outputs" / "reply.md").write_text(res.text)
    (out_dir / "request.json").write_text(
        json.dumps(
            {"role": role, "messages": [{"role": m.role, "content": m.content} for m in messages]},
            indent=1,
        )
    )
    (out_dir / "timing.json").write_text(
        json.dumps(
            {"total_tokens": res.prompt_tokens + res.completion_tokens, "duration_ms": round(duration_ms)},
            indent=1,
        )
    )
    return out_dir


async def run_iteration(
    engine: Engine,
    skill: Skill,
    cases: list[SkillCase],
    *,
    iter_dir: Path,
    role: str,
    sampling: Sampling,
    max_tokens: int,
    force: bool = False,
) -> list[str]:
    """Both arms of every case into `iter_dir`; arms that already have a reply are skipped (resumable)."""
    ran: list[str] = []
    for case in cases:
        for arm in ARMS:
            out = iter_dir / eval_dir_name(case) / arm
            if (out / "outputs" / "reply.md").is_file() and not force:
                continue
            await run_case(
                engine, skill, case, arm=arm, out_dir=out, role=role, sampling=sampling, max_tokens=max_tokens
            )
            ran.append(f"{eval_dir_name(case)}/{arm}")
    return ran


_JUDGE_PROMPT = """You grade one run of a skill against its assertions. Judge each assertion strictly: a \
PASS needs concrete evidence quoted or referenced from the output — a label without the substance is a FAIL.

Expected output (what success looks like):
{expected}

Actual output:
<output>
{reply}
</output>

Assertions:
{numbered}

Reply with JSON only, one result per assertion in the same order:
{{"assertion_results": [{{"text": "<the assertion>", "passed": true,
"evidence": "<quote or reference>"}}]}}"""


def _first_json_object(text: str) -> dict[str, Any] | None:
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start : end + 1])
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def _parse_grading(text: str, assertions: tuple[str, ...]) -> dict[str, Any]:
    """The judge's results per assertion, in assertion order; the summary is computed here, never trusted
    from the judge. A PASS without evidence is a FAIL — the grading principle, enforced not hoped for."""
    results: list[dict[str, Any]] = []
    data = _first_json_object(text)
    raw = data.get("assertion_results") if data else None
    for i, assertion in enumerate(assertions):
        item = raw[i] if isinstance(raw, list) and i < len(raw) else None
        if isinstance(item, dict):
            # `is True`, not `bool(...)`: a 4B judge writes the string "false" often enough to matter,
            # and `bool("false")` is True — a false verdict would score as a PASS.
            evidence = item.get("evidence")
            evidence = evidence.strip() if isinstance(evidence, str) else ""
            passed = item.get("passed") is True
            if passed and not evidence:
                passed, evidence = False, "PASS claimed with no evidence"
        else:
            passed = False
            evidence = "judge returned unparsable output" if data is None else "no result for this assertion"
        results.append({"text": assertion, "passed": passed, "evidence": evidence})
    passed_n = sum(int(r["passed"]) for r in results)
    total = len(results)
    return {
        "assertion_results": results,
        "summary": {
            "passed": passed_n,
            "failed": total - passed_n,
            "total": total,
            "pass_rate": passed_n / total if total else 0.0,
        },
    }


async def grade_case(
    engine: Engine,
    case: SkillCase,
    *,
    out_dir: Path,
    judge_role: str,
    sampling: Sampling,
    max_tokens: int = GRADE_MAX_TOKENS,
) -> Path | None:
    """Grade one arm's reply against the case's assertions; None when the case has none yet."""
    if not case.assertions:
        return None
    reply_path = out_dir / "outputs" / "reply.md"
    if not reply_path.is_file():
        raise SkillEvalError(
            f"eval {case.id}: no run to grade ({reply_path} missing); run the iteration first"
        )
    numbered = "\n".join(f"{i}. {a}" for i, a in enumerate(case.assertions, 1))
    prompt = _JUDGE_PROMPT.format(
        expected=case.expected_output, reply=reply_path.read_text(), numbered=numbered
    )
    req = GenRequest(
        role=judge_role,
        messages=[Message(role="user", content=prompt)],
        sampling=sampling,
        max_tokens=max_tokens,
    )
    res = await engine.generate(req)
    (out_dir / "grading.json").write_text(json.dumps(_parse_grading(res.text, case.assertions), indent=1))
    return out_dir / "grading.json"


async def grade_iteration(
    engine: Engine,
    cases: list[SkillCase],
    *,
    iter_dir: Path,
    judge_role: str,
    sampling: Sampling,
    force: bool = False,
) -> list[str]:
    graded: list[str] = []
    for case in cases:
        for arm in ARMS:
            out = iter_dir / eval_dir_name(case) / arm
            if (out / "grading.json").is_file() and not force:
                continue
            if not (out / "outputs" / "reply.md").is_file():
                continue
            path = await grade_case(engine, case, out_dir=out, judge_role=judge_role, sampling=sampling)
            if path is not None:
                graded.append(f"{eval_dir_name(case)}/{arm}")
    return graded


def _stats(vals: list[float]) -> dict[str, float]:
    if not vals:
        return {"mean": 0.0, "stddev": 0.0}
    return {
        "mean": round(statistics.fmean(vals), 4),
        "stddev": round(statistics.stdev(vals), 4) if len(vals) > 1 else 0.0,
    }


def _artifact(path: Path) -> dict[str, Any]:
    """A `grading.json` / `timing.json` as an object. A truncated or hand-edited file is a named error
    pointing at the path, not a `JSONDecodeError` or an `AttributeError` out of the middle of aggregation."""
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise SkillEvalError(f"{path}: unreadable artifact: {e}") from None
    if not isinstance(data, dict):
        raise SkillEvalError(f"{path}: artifact must be a JSON object")
    return data


def _number(data: dict[str, Any], key: str, path: Path) -> float:
    value = data.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SkillEvalError(f"{path}: '{key}' must be a number, got {value!r}")
    return float(value)


def _arm_values(case_dir: Path, arm: str) -> dict[str, float]:
    """What one arm of one eval actually produced: pass_rate from `grading.json`, time and tokens from
    `timing.json`. An artifact that is absent is simply not measured."""
    d = case_dir / arm
    values: dict[str, float] = {}
    grading, timing = d / "grading.json", d / "timing.json"
    if grading.is_file():
        summary = _artifact(grading).get("summary")
        if not isinstance(summary, dict):
            raise SkillEvalError(f"{grading}: 'summary' must be an object")
        values["pass_rate"] = _number(summary, "pass_rate", grading)
    if timing.is_file():
        t = _artifact(timing)
        values["time_seconds"] = _number(t, "duration_ms", timing) / 1000.0
        values["tokens"] = _number(t, "total_tokens", timing)
    return values


def aggregate(iter_dir: Path, cases: list[SkillCase]) -> dict[str, Any]:
    """`benchmark.json` for the iteration over `cases`: per-config means and the with/without delta —
    what the skill costs and what it buys.

    Only the named cases' `eval-<id>` directories are read, so an `eval-*` left behind by an earlier
    `evals.json`, or by an `--only` run, cannot move the numbers. Each arm's mean covers the evals that
    arm produced the artifact for; the delta covers only the evals where *both* arms have it, so it never
    compares two different sets. `evals.paired` records how many backed each delta."""
    per_eval = [{arm: _arm_values(iter_dir / eval_dir_name(case), arm) for arm in ARMS} for case in cases]
    configs: dict[str, dict[str, list[float]]] = {arm: {m: [] for m in METRICS} for arm in ARMS}
    paired: dict[str, dict[str, list[float]]] = {arm: {m: [] for m in METRICS} for arm in ARMS}
    for read in per_eval:
        for arm in ARMS:
            other = read[ARMS[1] if arm == ARMS[0] else ARMS[0]]
            for metric, value in read[arm].items():
                configs[arm][metric].append(value)
                if metric in other:
                    paired[arm][metric].append(value)
    run_summary = {
        arm: {metric: _stats(vals) for metric, vals in metrics.items()} for arm, metrics in configs.items()
    }
    delta = {
        metric: _stats(paired["with_skill"][metric])["mean"] - _stats(paired["without_skill"][metric])["mean"]
        for metric in METRICS
    }
    return {
        "run_summary": {
            "with_skill": run_summary["with_skill"],
            "without_skill": run_summary["without_skill"],
            "delta": delta,
        },
        "evals": {
            "total": len(cases),
            "paired": {metric: len(paired["with_skill"][metric]) for metric in METRICS},
        },
    }


def read_feedback(iter_dir: Path) -> dict[str, str]:
    """The human's per-eval notes (`feedback.json`, empty string = looked fine), if written."""
    path = iter_dir / "feedback.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def render(skill: Skill, iter_n: int, benchmark: dict[str, Any], iter_dir: Path) -> str:
    rs = benchmark["run_summary"]
    lines = [f"skill eval {skill.name}: iteration {iter_n} ({iter_dir})"]
    for arm in ARMS:
        s = rs[arm]
        lines.append(
            f"  {arm:<14} pass {s['pass_rate']['mean']:.2f}  "
            f"{s['time_seconds']['mean']:.1f}s  {s['tokens']['mean']:.0f} tokens"
        )
    d = rs["delta"]
    lines.append(
        f"  {'delta':<14} pass {d['pass_rate']:+.2f}  {d['time_seconds']:+.1f}s  {d['tokens']:+.0f} tokens"
    )
    for key, text in read_feedback(iter_dir).items():
        if text:
            lines.append(f"  feedback {key}: {text}")
    return "\n".join(lines)
