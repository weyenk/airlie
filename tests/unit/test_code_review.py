"""User-started `/review` package: args, capture, rules, findings, pipeline, live helpers."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from airlie.review.args import parse_args
from airlie.review.capture import CaptureError, capture_file, capture_local, capture_worktree_range
from airlie.review.chunking import chunk_diff, needs_chunking
from airlie.review.findings import Finding, Location, ReviewReport, cap_approve_at_comment
from airlie.review.live import (
    browser_session_hint,
    check_live_tools,
    should_run_live,
    studio_url,
    tui_session_hint,
)
from airlie.review.pipeline import (
    assemble_report,
    dedupe_findings,
    parse_findings_blob,
    parse_specialist,
    plan_pipeline,
)
from airlie.review.prepare import prepare_pr_worktree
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


def test_parse_args_pr_url_files_suffix_stays_a_pr() -> None:
    v = parse_args("https://github.com/acme/api/pull/7/files")
    assert v.target.kind == "pr-url" and v.target.number == 7


def test_parse_args_effort_without_value_warns() -> None:
    v = parse_args("src/app.py --effort")
    assert v.target.kind == "file"
    assert any("needs a value" in w for w in v.warnings)


def test_parse_args_effort_does_not_eat_a_file_path() -> None:
    v = parse_args("--effort src/app.py")
    assert v.target.kind == "file" and v.target.path == "src/app.py"
    assert any("unknown effort" in w for w in v.warnings)


def test_parse_args_unbalanced_quote_warns() -> None:
    v = parse_args('"src/app.py')
    assert any("unbalanced quote" in w for w in v.warnings)


def test_parse_args_mistyped_pr_number_is_not_a_silent_file() -> None:
    v = parse_args("42a")
    assert v.target.kind != "file"
    assert any("unrecognized" in w for w in v.warnings)


def test_parse_args_fix_floor_skips_ignored_pr_fix() -> None:
    v = parse_args("42 --effort low --fix")
    assert v.effort == "low"
    assert any("ignored" in w for w in v.warnings)


def test_capture_local_includes_untracked(repo: Path) -> None:
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "new.py").write_text("y = 1\n", encoding="utf-8")
    scope = capture_local(repo)
    assert not scope.empty and "a.py" in scope.paths and "new.py" in scope.paths
    assert "new file" in scope.diff or "+y = 1" in scope.diff


def test_capture_local_empty_when_clean(repo: Path) -> None:
    assert capture_local(repo).empty


def test_capture_raises_when_git_cannot_diff(tmp_path: Path) -> None:
    with pytest.raises(CaptureError):
        capture_local(tmp_path)


def test_capture_worktree_range_sees_the_second_commit(repo: Path) -> None:
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-m", "change")
    scope = capture_worktree_range(repo, base, "HEAD", label="pr:test")
    assert not scope.empty and "a.py" in scope.paths


def test_capture_file_untracked(repo: Path) -> None:
    (repo / "b.py").write_text("z = 0\n", encoding="utf-8")
    scope = capture_file(repo, "b.py")
    assert not scope.empty and scope.paths == ("b.py",)
    assert "@@ -0,0 +1,1 @@" in scope.diff


def test_capture_file_refuses_escape_and_secrets(repo: Path, tmp_path: Path) -> None:
    secret = tmp_path / "id_rsa"
    secret.write_text("secret\n", encoding="utf-8")
    with pytest.raises(CaptureError):
        capture_file(repo, "../id_rsa")
    (repo / ".env").write_text("TOKEN=1\n", encoding="utf-8")
    with pytest.raises(CaptureError):
        capture_file(repo, ".env")


def test_capture_local_skips_secret_and_huge_untracked(repo: Path) -> None:
    (repo / ".env").write_text("TOKEN=1\n", encoding="utf-8")
    (repo / "huge.bin").write_bytes(b"x" * (300 * 1024))
    (repo / "ok.py").write_text("z = 1\n", encoding="utf-8")
    scope = capture_local(repo)
    assert "ok.py" in scope.paths
    assert "TOKEN=1" not in scope.diff
    assert "huge.bin" not in scope.diff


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


def test_load_rules_from_base_ref(repo: Path) -> None:
    (repo / "AGENTS.md").write_text("## Code Review\n\nFrom base.\n", encoding="utf-8")
    _git(repo, "add", "AGENTS.md")
    _git(repo, "commit", "-m", "rules")
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    (repo / "AGENTS.md").write_text("## Code Review\n\nRewritten.\n", encoding="utf-8")
    rules = load_rules(repo, base_ref=base)
    assert "From base" in rules.text and "Rewritten" not in rules.text


def test_code_review_section_keeps_fenced_hashes(repo: Path) -> None:
    (repo / "AGENTS.md").write_text(
        "## Code Review\n\nKeep this.\n\n```\n## not a heading\n```\n\nStill rules.\n\n## Other\n\nno\n",
        encoding="utf-8",
    )
    text = load_rules(repo).text
    assert "Keep this" in text and "Still rules" in text
    assert "## Other" not in text


def test_finding_requires_failure_scenario() -> None:
    with pytest.raises(ValueError, match="failure_scenario"):
        Finding.from_dict({"severity": "critical", "confidence": "high", "summary": "x"})


def test_finding_accepts_string_line_numbers() -> None:
    finding = Finding.from_dict(
        {
            "severity": "suggestion",
            "confidence": "high",
            "summary": "line",
            "failure_scenario": "when asked",
            "locations": [{"path": "a.py", "start_line": "12"}],
        }
    )
    assert finding.locations[0].start_line == 12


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
    assert md.suffix == ".md" and js.suffix == ".json"
    assert "off-by-one" in md.read_text(encoding="utf-8")
    assert json.loads(js.read_text(encoding="utf-8"))["verdict"] == "comment"
    dotted, _ = save_report(report, tmp_path, repo_slug="..")
    assert "reviews" in dotted.parts and dotted.parent.name != tmp_path.name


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


def test_parse_findings_skips_a_leading_unrelated_object() -> None:
    text = (
        '{"note":"ignore"}\n{"findings":[{"severity":"suggestion","confidence":"medium",'
        '"summary":"kept","failure_scenario":"when asked"}]}'
    )
    found = parse_findings_blob(text)
    assert len(found) == 1 and found[0].summary == "kept"


def test_low_effort_keeps_the_critical_when_truncating() -> None:
    blobs = []
    for i in range(11):
        blobs.append(
            (
                f"s{i}",
                json.dumps(
                    {
                        "findings": [
                            {
                                "severity": "nice_to_have",
                                "confidence": "low",
                                "summary": f"n{i}",
                                "failure_scenario": "later",
                            }
                        ]
                    }
                ),
            )
        )
    blobs.append(
        (
            "crit",
            json.dumps(
                {
                    "findings": [
                        {
                            "severity": "critical",
                            "confidence": "high",
                            "summary": "boom",
                            "failure_scenario": "now",
                        }
                    ]
                }
            ),
        )
    )
    report = assemble_report(target="local", effort="low", specialist_texts=blobs)
    assert len(report.findings) == 10
    assert any(f.severity == "critical" for f in report.findings)


def test_unparsed_specialist_does_not_approve() -> None:
    findings, ok = parse_specialist("no json here")
    assert findings == [] and ok is False
    report = assemble_report(target="local", effort="high", specialist_texts=[("a", "no json here")])
    assert report.verdict != "approve"
    assert "did not parse" in report.notes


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


def test_live_hint_quotes_untrusted_values() -> None:
    hint = browser_session_hint(session="a; rm -rf /", url="http://127.0.0.1:8080; id")
    assert "--session 'a; rm -rf /'" in hint
    assert "open 'http://127.0.0.1:8080; id'" in hint
    assert "--session a; rm -rf /" not in hint
    assert "AGENT_BROWSER_SOCKET_DIR=/tmp/ab" in hint
    tui = tui_session_hint(command="/bin/echo airlie-review-tui", session="r")
    assert "-- /bin/echo airlie-review-tui" in tui
    injected = tui_session_hint(command="echo 'a; id'", session="r; id")
    assert "--session 'r; id'" in injected
    assert "-- echo 'a; id'" in injected


def test_browser_live_url_stays_on_this_studio() -> None:
    serve = "http://127.0.0.1:8092"
    assert studio_url("", serve) == serve
    assert studio_url("http://127.0.0.1:8080", serve) == serve
    assert studio_url("http://localhost:8080/", serve) == serve
    assert studio_url("file:///etc/passwd", serve) == serve
    assert studio_url("https://example.com/app", serve) == "https://example.com/app"


async def test_assemble_keeps_captured_live_evidence(repo: Path) -> None:
    tool = ReviewTool(state_dir=repo / "state", session_tree=True, repo_slug="acme/api")
    ctx = ToolContext(worktree=repo)
    tool._live = [
        {
            "tool": "agent-browser",
            "status": "captured",
            "detail": 'heading "Sign in"\nbutton "Use this device"',
        }
    ]
    assembled = await tool.run(
        {
            "specialists": [{"id": "a", "text": '{"findings":[]}'}],
            "live_evidence": [{"tool": "agent-browser", "status": "failed", "detail": "guessed port"}],
            "effort": "high",
        },
        ctx,
    )
    assert assembled.ok
    evidence = json.loads(assembled.output)["live_evidence"]
    assert evidence[0]["status"] == "captured" and "Sign in" in evidence[0]["detail"]


def test_plan_prompts_stay_small_for_a_large_diff() -> None:
    diff = "\n".join(f"+line {i} " + ("x" * 80) for i in range(800))
    plan = plan_pipeline(effort="high", diff=diff, paths=["a.py"], rules="", is_pr=True)
    blob = json.dumps(plan)
    assert diff not in blob
    assert all(".airlie-review/diff.patch" in a["task_prompt"] for a in plan["agents"])
    assert len(blob) < len(diff)


async def test_review_tool_parse_and_capture(repo: Path) -> None:
    tool = ReviewTool(state_dir=repo / "state", session_tree=True, repo_slug="acme/api")
    ctx = ToolContext(worktree=repo)
    parsed = await tool.run({"op": "parse_args", "args": "--effort high"}, ctx)
    assert parsed.ok and '"effort": "high"' in parsed.output
    numbered = await tool.run({"op": "parse_args", "args": "7"}, ctx)
    assert numbered.ok and '"repo": "api"' in numbered.output
    (repo / "a.py").write_text("x = 9\n", encoding="utf-8")
    cap = await tool.run({"op": "capture", "kind": "local"}, ctx)
    captured = json.loads(cap.output)
    assert cap.ok and captured["empty"] is False
    assert "diff" not in captured and captured["diff_path"].endswith("diff.patch")
    assert (repo / ".airlie-review" / "diff.patch").read_text(encoding="utf-8")
    plan = await tool.run({"op": "plan", "effort": "high", "is_pr": False}, ctx)
    planned = json.loads(plan.output)
    assert plan.ok and planned["agents"]
    prompt = planned["agents"][0]["task_prompt"]
    assert ".airlie-review/diff.patch" in prompt
    assert "```\n" not in prompt or captured["diff_chars"] <= 4000
    numbered = await tool.run({"op": "parse_args", "args": "9"}, ctx)
    assert numbered.ok
    reused = await tool.run({"op": "plan"}, ctx)
    assert reused.ok and json.loads(reused.output)["effort"] == "high"
    saved = await tool.run(
        {
            "op": "save_report",
            "findings": [],
            "verdict": "comment",
            "state_dir": "/tmp/should-not-write-here",
        },
        ctx,
    )
    assert saved.ok
    saved_paths = json.loads(saved.output)
    assert str(repo / "state") in saved_paths["markdown"]
    assert not Path("/tmp/should-not-write-here").exists()


def test_prepare_pr_worktree_isolates_a_fetched_head(repo: Path, tmp_path: Path) -> None:
    _git(repo, "checkout", "-b", "feature")
    (repo / "a.py").write_text("x = 3\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-m", "feature")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    _git(repo, "checkout", "-")
    # Local stand-in for GitHub's pull/<n>/head: fetch that commit into a bare cache and detach a worktree.
    cache = tmp_path / "cache.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(repo), str(cache)], check=True, capture_output=True)
    subprocess.run(
        ["git", "fetch", "-q", str(repo), f"{head}:refs/airlie/review/pr-1"],
        cwd=cache,
        check=True,
        capture_output=True,
    )
    dest = tmp_path / "wt"
    subprocess.run(
        ["git", "worktree", "add", "-q", "--detach", str(dest), head],
        cwd=cache,
        check=True,
        capture_output=True,
    )
    assert (dest / "a.py").read_text(encoding="utf-8") == "x = 3\n"
    assert (repo / "a.py").read_text(encoding="utf-8") == "x = 1\n"
    assert callable(prepare_pr_worktree)


async def test_boxed_capture_reads_the_session_tree(repo: Path) -> None:
    from airlie.boxes.local import LocalBox

    box = LocalBox("review-capture", workdir=repo)
    await box.create("img", cpus=1, memory_gb=1, disk_gb=1)
    (repo / "a.py").write_text("x = 4\n", encoding="utf-8")
    tool = ReviewTool(state_dir=repo / "state", session_tree=True, repo_slug="acme/api")
    ctx = ToolContext(worktree=Path("/home/admin/work"), box=box)
    cap = await tool.run({"op": "capture", "kind": "local"}, ctx)
    assert cap.ok
    captured = json.loads(cap.output)
    assert captured["empty"] is False and "a.py" in captured["paths"]
    escaped = await tool.run({"op": "capture", "kind": "file", "path": "../outside.txt"}, ctx)
    assert not escaped.ok and "escapes" in escaped.output


async def test_plain_chat_refuses_local_review(repo: Path) -> None:
    tool = ReviewTool(state_dir=repo / "state", session_tree=False)
    ctx = ToolContext(worktree=repo)
    parsed = await tool.run({"op": "parse_args", "args": ""}, ctx)
    assert not parsed.ok and "plain chat" in parsed.output
    cap = await tool.run({"op": "capture", "kind": "local"}, ctx)
    assert not cap.ok
