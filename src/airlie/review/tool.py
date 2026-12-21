"""Chat `review` tool: deterministic helpers for the `/review` skill."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from airlie.review.args import parse_args
from airlie.review.capture import capture_file, capture_local, capture_worktree_range
from airlie.review.chunking import chunk_diff, needs_chunking
from airlie.review.findings import Finding, ReviewReport, Verdict
from airlie.review.live import (
    LiveTool,
    browser_session_hint,
    check_live_tools,
    device_session_hint,
    should_run_live,
    skip_record,
    tui_session_hint,
)
from airlie.review.pipeline import assemble_report, plan_pipeline
from airlie.review.report import save_report
from airlie.review.rules import load_rules
from airlie.tools.protocol import ToolContext, ToolResult

OPS = (
    "parse_args",
    "capture",
    "load_rules",
    "plan",
    "assemble",
    "save_report",
    "live_check",
    "live_hint",
)


class ReviewTool:
    """Deterministic `/review` helpers. The Chat skill orchestrates; this tool does not invent findings."""

    name = "review"
    description = (
        "Code-review helpers for the /review slash command: parse arguments, capture a local or file diff "
        "from this session tree, load project rules, plan the effort roster, assemble a report, save it, "
        "and check live-evidence CLIs (agent-browser, agent-device, agent-tui). "
        "Findings still come from specialist task agents — this tool does not invent them."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "op": {
                "type": "string",
                "enum": list(OPS),
                "description": "which helper to run",
            },
            "args": {
                "type": "string",
                "description": "for parse_args: the text after /review",
            },
            "path": {
                "type": "string",
                "description": "for capture of a file, or live_hint app/command",
            },
            "kind": {
                "type": "string",
                "description": "capture kind: local | file | pr (pr needs base)",
            },
            "base": {"type": "string", "description": "git base ref for PR capture or rules"},
            "head": {"type": "string", "description": "git head ref for PR capture (default HEAD)"},
            "label": {"type": "string", "description": "label for a PR capture"},
            "effort": {"type": "string", "description": "low|medium|high"},
            "diff": {"type": "string", "description": "diff text for plan/assemble"},
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "changed paths for plan",
            },
            "rules": {"type": "string", "description": "project rules text for plan"},
            "is_pr": {"type": "boolean"},
            "target": {"type": "string", "description": "report target label"},
            "specialists": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "text": {"type": "string"},
                    },
                    "required": ["id", "text"],
                },
                "description": "assemble: specialist reply texts",
            },
            "findings": {
                "type": "array",
                "items": {"type": "object"},
                "description": "save_report: findings objects",
            },
            "verdict": {"type": "string"},
            "notes": {"type": "string"},
            "live_evidence": {"type": "array", "items": {"type": "object"}},
            "state_dir": {
                "type": "string",
                "description": "where to save reports (default: ~/.local/state/airlie)",
            },
            "repo_slug": {"type": "string"},
            "tool": {
                "type": "string",
                "description": "live_hint: agent-browser | agent-device | agent-tui",
            },
            "url": {"type": "string"},
            "session": {"type": "string"},
            "surface_in_scope": {"type": "boolean"},
            "finding_needs_ui": {"type": "boolean"},
        },
        "required": ["op"],
    }

    def __init__(self, *, state_dir: Path | None = None, repo_slug: str | None = None) -> None:
        self._state_dir = state_dir
        self._repo_slug = repo_slug

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        op = str(args.get("op") or "")
        try:
            if op == "parse_args":
                return self._ok(parse_args(str(args.get("args") or "")).to_dict())
            if op == "capture":
                return self._capture(args, ctx)
            if op == "load_rules":
                base = args.get("base")
                rules = load_rules(ctx.worktree, base_ref=str(base) if base else None)
                return self._ok(rules.to_dict())
            if op == "plan":
                return self._plan(args)
            if op == "assemble":
                return self._assemble(args)
            if op == "save_report":
                return self._save(args)
            if op == "live_check":
                return self._ok({"tools": [t.to_dict() for t in check_live_tools()]})
            if op == "live_hint":
                return self._live_hint(args)
            return ToolResult(False, f"error: unknown op {op!r}; use one of {', '.join(OPS)}")
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
            return ToolResult(False, f"error: {e}")

    def _capture(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        kind = str(args.get("kind") or "local")
        # Capture uses host git; boxed paths that are not on the host must use the git tool instead.
        if ctx.box is not None and not Path(ctx.worktree).exists():
            return ToolResult(
                False,
                "error: capture cannot read the box worktree from the host; "
                "use the git tool to collect the diff, then review.assemble",
            )
        if kind == "local":
            scope = capture_local(ctx.worktree)
        elif kind == "file":
            path = str(args.get("path") or "")
            if not path:
                return ToolResult(False, "error: capture kind=file needs path")
            scope = capture_file(ctx.worktree, path)
        elif kind == "pr":
            base = str(args.get("base") or "")
            if not base:
                return ToolResult(False, "error: capture kind=pr needs base")
            head = str(args.get("head") or "HEAD")
            label = str(args.get("label") or f"pr:{base}...{head}")
            scope = capture_worktree_range(ctx.worktree, base, head, label=label)
        else:
            return ToolResult(False, f"error: unknown capture kind {kind!r}")
        payload = scope.to_dict()
        if scope.empty:
            payload["stop"] = "nothing to review: empty diff"
        if needs_chunking(scope.diff):
            payload["chunks"] = [
                {"index": c.index, "start_line": c.start_line, "end_line": c.end_line, "chars": len(c.text)}
                for c in chunk_diff(scope.diff)
            ]
        return self._ok(payload)

    def _plan(self, args: dict[str, Any]) -> ToolResult:
        effort = str(args.get("effort") or "medium")
        diff = str(args.get("diff") or "")
        paths = [str(p) for p in (args.get("paths") or [])]
        rules = str(args.get("rules") or "")
        is_pr = bool(args.get("is_pr", False))
        plan = plan_pipeline(effort=effort, diff=diff, paths=paths, rules=rules, is_pr=is_pr)
        return self._ok(plan)

    def _assemble(self, args: dict[str, Any]) -> ToolResult:
        specialists = args.get("specialists") or []
        pairs: list[tuple[str, str]] = []
        for row in specialists:
            if isinstance(row, dict):
                pairs.append((str(row.get("id") or "F"), str(row.get("text") or "")))
        report = assemble_report(
            target=str(args.get("target") or "review"),
            effort=str(args.get("effort") or "medium"),
            specialist_texts=pairs,
            notes=str(args.get("notes") or ""),
            live_evidence=[dict(x) for x in (args.get("live_evidence") or []) if isinstance(x, dict)],
        )
        return self._ok(report.to_dict())

    def _save(self, args: dict[str, Any]) -> ToolResult:
        findings_raw = args.get("findings")
        if findings_raw is None and args.get("specialists"):
            report = assemble_report(
                target=str(args.get("target") or "review"),
                effort=str(args.get("effort") or "medium"),
                specialist_texts=[
                    (str(r.get("id") or "F"), str(r.get("text") or ""))
                    for r in args["specialists"]
                    if isinstance(r, dict)
                ],
                notes=str(args.get("notes") or ""),
                live_evidence=[dict(x) for x in (args.get("live_evidence") or []) if isinstance(x, dict)],
            )
        else:
            findings = [Finding.from_dict(f) for f in (findings_raw or [])]
            verdict_raw = str(args.get("verdict") or "none")
            report = ReviewReport(
                target=str(args.get("target") or "review"),
                effort=str(args.get("effort") or "medium"),
                verdict=cast(Verdict, verdict_raw),
                findings=findings,
                notes=str(args.get("notes") or ""),
                live_evidence=[dict(x) for x in (args.get("live_evidence") or []) if isinstance(x, dict)],
            )
        state = Path(str(args.get("state_dir") or self._state_dir or Path.home() / ".local/state/airlie"))
        slug = str(args.get("repo_slug") or self._repo_slug or "") or None
        md, js = save_report(report, state, repo_slug=slug)
        return self._ok({"markdown": str(md), "json": str(js), "report": report.to_dict()})

    def _live_hint(self, args: dict[str, Any]) -> ToolResult:
        tool_raw = str(args.get("tool") or "agent-browser")
        effort = str(args.get("effort") or "high")
        surface = bool(args.get("surface_in_scope", False))
        needs = bool(args.get("finding_needs_ui", False))
        if tool_raw not in ("agent-browser", "agent-device", "agent-tui"):
            return ToolResult(False, f"error: unknown live tool {tool_raw!r}")
        tool = cast(LiveTool, tool_raw)
        if not should_run_live(effort=effort, tool=tool, surface_in_scope=surface, finding_needs_ui=needs):
            return self._ok(skip_record(tool, "not in scope for this effort/surface"))
        statuses = {t.tool: t for t in check_live_tools()}
        st = statuses.get(tool)
        if st is not None and not st.installed:
            return self._ok(skip_record(tool, st.detail))
        if tool == "agent-browser":
            hint = browser_session_hint(
                session=str(args.get("session") or "airlie-review"),
                url=str(args.get("url") or "http://127.0.0.1:8080"),
            )
        elif tool == "agent-device":
            hint = device_session_hint(app=str(args.get("path") or args.get("url") or "app"))
        else:
            hint = tui_session_hint(command=str(args.get("path") or "your-tui-command"))
        return self._ok({"tool": tool, "status": "ready", "hint": hint})

    @staticmethod
    def _ok(payload: dict[str, Any]) -> ToolResult:
        return ToolResult(True, json.dumps(payload, indent=2))
