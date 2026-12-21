"""Effort pipeline helpers: aggregate specialist findings, verify shape, reverse-audit budget."""

from __future__ import annotations

import json
import re
from typing import Any

from airlie.review.findings import (
    Finding,
    ReviewReport,
    Verdict,
    cap_approve_at_comment,
)
from airlie.review.roster import Dimension, build_agent_prompt, roster_for
from airlie.topology.studio_plan import extract_json

_FINDING_KEY = re.compile(r'"findings"\s*:')


def plan_pipeline(
    *,
    effort: str,
    diff: str,
    paths: list[str],
    rules: str,
    is_pr: bool,
) -> dict[str, Any]:
    """What the Chat `/review` skill should run for this effort."""
    dims = roster_for(effort, is_pr=is_pr)  # type: ignore[arg-type]
    agents = [
        {
            **dim.to_dict(),
            "task_prompt": build_agent_prompt(dim, diff=diff, rules=rules, paths=paths),
        }
        for dim in dims
    ]
    return {
        "effort": effort,
        "agents": agents,
        "verify": effort in ("medium", "high"),
        "reverse_audit": effort == "high",
        "reverse_audit_dry_rounds": 2,
        "reverse_audit_cap": 3,
        "build_test": effort in ("medium", "high"),
        "live_evidence": effort in ("medium", "high"),
        "live_tools": ["agent-browser"]
        if effort == "medium"
        else ["agent-browser", "agent-device", "agent-tui"],
        "approve_capped_at_comment": effort == "medium",
        "max_findings_low": 10 if effort == "low" else None,
    }


def parse_findings_blob(text: str, *, prefix: str = "") -> list[Finding]:
    """Read findings JSON from a specialist reply (tolerant of prose around the object)."""
    obj = extract_json(text) if text.strip().startswith("{") else None
    if obj is None:
        pos = text.rfind("{")
        while pos >= 0:
            if _FINDING_KEY.search(text[pos : pos + 200]):
                obj = extract_json(text[pos:])
                if obj is not None and "findings" in obj:
                    break
            pos = text.rfind("{", 0, pos)
        else:
            obj = None
    if not isinstance(obj, dict):
        return []
    out: list[Finding] = []
    for i, raw in enumerate(obj.get("findings") or [], 1):
        if not isinstance(raw, dict):
            continue
        try:
            if prefix and not raw.get("id"):
                raw = {**raw, "id": f"{prefix}{i}"}
            out.append(Finding.from_dict(raw))
        except ValueError:
            continue
    return out


def dedupe_findings(findings: list[Finding]) -> list[Finding]:
    """Drop near-duplicates: same summary+path, keep higher severity then confidence."""
    rank_sev = {"critical": 0, "suggestion": 1, "nice_to_have": 2}
    rank_conf = {"high": 0, "medium": 1, "low": 2}
    best: dict[str, Finding] = {}
    order: list[str] = []
    for finding in findings:
        path = finding.locations[0].path if finding.locations else ""
        key = f"{finding.summary.strip().lower()}|{path}"
        prev = best.get(key)
        if prev is None:
            best[key] = finding
            order.append(key)
            continue
        if (rank_sev[finding.severity], rank_conf[finding.confidence]) < (
            rank_sev[prev.severity],
            rank_conf[prev.confidence],
        ):
            best[key] = finding
    return [best[k] for k in order]


def suggest_verdict(findings: list[Finding], *, effort: str) -> Verdict:
    if effort == "low":
        return "none"
    blockers = [f for f in findings if f.severity == "critical" and f.confidence != "low"]
    if blockers:
        verdict: Verdict = "request_changes"
    elif findings:
        verdict = "comment"
    else:
        verdict = "approve"
    if effort == "medium":
        return cap_approve_at_comment(verdict)
    return verdict


def assemble_report(
    *,
    target: str,
    effort: str,
    specialist_texts: list[tuple[str, str]],
    notes: str = "",
    live_evidence: list[dict[str, Any]] | None = None,
) -> ReviewReport:
    findings: list[Finding] = []
    for prefix, text in specialist_texts:
        findings.extend(parse_findings_blob(text, prefix=f"{prefix}-"))
    findings = dedupe_findings(findings)
    if effort == "low":
        findings = findings[:10]
    report = ReviewReport(
        target=target,
        effort=effort,
        verdict=suggest_verdict(findings, effort=effort),
        findings=findings,
        notes=notes,
        live_evidence=list(live_evidence or []),
    )
    report.assign_ids()
    return report


def findings_json(findings: list[Finding]) -> str:
    return json.dumps([f.to_dict() for f in findings], indent=2)


def dimension_ids(dims: list[Dimension]) -> list[str]:
    return [d.id for d in dims]
