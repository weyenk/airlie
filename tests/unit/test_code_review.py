"""User-started `/review` package: args, capture, rules, findings, pipeline, live helpers."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from airlie.review.args import parse_args
from airlie.review.capture import capture_file, capture_local
from airlie.review.chunking import chunk_diff, needs_chunking
from airlie.review.findings import Finding, Location, ReviewReport, cap_approve_at_comment
from airlie.review.live import check_live_tools, should_run_live
from airlie.review.pipeline import assemble_report, dedupe_findings, parse_findings_blob, plan_pipeline
from airlie.review.report import save_report
from airlie.review.roster import roster_for
from airlie.review.rules import load_rules
from airlie.review.tool import ReviewTool
from airlie.tools.protocol import ToolContext


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "a.py")
    _git(tmp_path, "commit", "-m", "init")
    return tmp_path


def test_parse_args_empty_is_local_medium() -> None:
    v = parse_args("")
    assert v.target.kind == "local" and v.effort == "medium" and v.effort_source == "default"


def test_parse_args_pr_number_defaults_high_and_defers_comment() -> None:
    v = parse_args("42 --effort low --comment")
    assert v.target.kind == "pr-number" and v.target.number == 42
    assert v.effort == "low" and v.comment_requested and not v.comment_effective
    assert any("deferred" in w for w in v.warnings)


def test_parse_args_file_and_effort_flag() -> None:
    v = parse_args("src/app.py --effort=high")
    assert v.target.kind == "file" and v.target.path == "src/app.py" and v.effort == "high"


def test_parse_args_pr_url() -> None:
    v = parse_args("https://github.com/acme/api/pull/7")
    assert v.target.kind == "pr-url" and v.target.number == 7 and v.target.owner == "acme"
    assert v.effort == "high"


def test_capture_local_includes_untracked(repo: Path) -> None:
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "new.py").write_text("y = 1\n", encoding="utf-8")
    scope = capture_local(repo)
    assert not scope.empty and "a.py" in scope.paths and "new.py" in scope.paths
    assert "new file" in scope.diff or "+y = 1" in scope.diff


def test_capture_local_empty_when_clean(repo: Path) -> None:
    assert capture_local(repo).empty


def test_capture_file_untracked(repo: Path) -> None:
    (repo / "b.py").write_text("z = 0\n", encoding="utf-8")
    scope = capture_file(repo, "b.py")
    assert not scope.empty and scope.paths == ("b.py",)


def test_load_rules_from_agents_section(repo: Path) -> None:
    (repo / "AGENTS.md").write_text(
        "# X\n\n## Code Review\n\nNo secrets in logs.\n\n## Other\n\nok\n",
        encoding="utf-8",
    )
    rules = load_rules(repo)
    assert "No secrets" in rules.text and rules.source.startswith("AGENTS.md")


def test_load_rules_prefers_native_file(repo: Path) -> None:
    (repo / "review-rules.md").write_text("Prefer fail closed.\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("## Code Review\n\nIgnored\n", encoding="utf-8")
    assert load_rules(repo).text.strip() == "Prefer fail closed."


def test_finding_requires_failure_scenario() -> None:
    with pytest.raises(ValueError, match="failure_scenario"):
        Finding.from_dict({"severity": "critical", "confidence": "high", "summary": "x"})


def test_report_markdown_and_save(tmp_path: Path) -> None:
    report = ReviewReport(
        target="local",
        effort="medium",
        verdict="comment",
        findings=[
            Finding(
                "F1",
                "suggestion",
                "high",
                "off-by-one",
                "when n is 0 the loop still runs",
                (Location("a.py", 3),),
                verified=True,
            )
        ],
    )
    md, js = save_report(report, tmp_path)
    assert md.exists() and js.exists()
    assert "off-by-one" in md.read_text(encoding="utf-8")
    assert json.loads(js.read_text(encoding="utf-8"))["verdict"] == "comment"


def test_roster_medium_excludes_high_only() -> None:
    medium_ids = {d.id for d in roster_for("medium")}
    high_ids = {d.id for d in roster_for("high")}
    assert "security" in medium_ids and "persona-adversarial" not in medium_ids
    assert "persona-adversarial" in high_ids and medium_ids < high_ids


def test_plan_pipeline_wires_live_tools_for_high() -> None:
    plan = plan_pipeline(effort="high", diff="x", paths=[], rules="", is_pr=False)
    assert plan["reverse_audit"] and plan["live_tools"] == [
        "agent-browser",
        "agent-device",
        "agent-tui",
    ]
    assert plan_pipeline(effort="medium", diff="x", paths=[], rules="", is_pr=False)["live_tools"] == [
        "agent-browser"
    ]


def test_assemble_dedupes_and_caps_medium_approve() -> None:
    blob = json.dumps(
        {
            "findings": [
                {
                    "severity": "critical",
                    "confidence": "high",
                    "summary": "same",
                    "failure_scenario": "when empty",
                    "locations": [{"path": "a.py", "start_line": 1}],
                }
            ]
        }
    )
    report = assemble_report(
        target="local",
        effort="medium",
        specialist_texts=[("a", blob), ("b", blob)],
    )
    assert len(report.findings) == 1
    assert cap_approve_at_comment("approve") == "comment"
    empty = assemble_report(target="local", effort="medium", specialist_texts=[])
    assert empty.verdict == "comment"  # approve capped


def test_parse_findings_blob_tolerates_prose() -> None:
    text = (
        'Here you go:\n{"findings":[{"severity":"suggestion","confidence":"medium",'
        '"summary":"s","failure_scenario":"f"}]}\n'
    )
    found = parse_findings_blob(text)
    assert len(found) == 1 and found[0].summary == "s"


def test_dedupe_keeps_higher_severity() -> None:
    a = Finding("1", "suggestion", "high", "same", "f", (Location("a.py"),))
    b = Finding("2", "critical", "medium", "same", "f", (Location("a.py"),))
    out = dedupe_findings([a, b])
    assert len(out) == 1 and out[0].severity == "critical"


def test_chunking_thresholds() -> None:
    small = "\n".join(f"+line{i}" for i in range(10))
    assert not needs_chunking(small)
    big = "\n".join(f"+line{i}" for i in range(600))
    assert needs_chunking(big) and len(chunk_diff(big)) >= 2


def test_live_should_run_matrix() -> None:
    assert not should_run_live(
        effort="low", tool="agent-browser", surface_in_scope=True, finding_needs_ui=True
    )
    assert should_run_live(
        effort="medium", tool="agent-browser", surface_in_scope=True, finding_needs_ui=False
    )
    assert not should_run_live(
        effort="medium", tool="agent-device", surface_in_scope=True, finding_needs_ui=True
    )
    assert should_run_live(effort="high", tool="agent-tui", surface_in_scope=False, finding_needs_ui=True)


def test_live_check_returns_three_tools() -> None:
    names = {t.tool for t in check_live_tools()}
    assert names == {"agent-browser", "agent-device", "agent-tui"}


async def test_review_tool_parse_and_capture(repo: Path) -> None:
    tool = ReviewTool(state_dir=repo / "state")
    ctx = ToolContext(worktree=repo)
    parsed = await tool.run({"op": "parse_args", "args": "--effort high"}, ctx)
    assert parsed.ok and '"effort": "high"' in parsed.output
    (repo / "a.py").write_text("x = 9\n", encoding="utf-8")
    cap = await tool.run({"op": "capture", "kind": "local"}, ctx)
    assert cap.ok and json.loads(cap.output)["empty"] is False
