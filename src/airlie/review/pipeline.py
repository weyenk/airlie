"""Effort pipeline helpers: aggregate specialist findings, verify shape, reverse-audit budget."""

from __future__ import annotations

import json
from typing import Any

from airlie.review.findings import (
    Finding,
    ReviewReport,
    Verdict,
    cap_approve_at_comment,
)
from airlie.review.roster import Dimension, build_agent_prompt, roster_for
from airlie.topology.studio_plan import extract_json


def plan_pipeline(
    *,
    effort: str,
    diff: str,
    paths: list[str],
    rules: str,
    is_pr: bool,
    tree: str = ".",
    diff_path: str = ".airlie-review/diff.patch",
) -> dict[str, Any]:
    """What the Chat `/review` skill should run for this effort."""
    dims = roster_for(effort, is_pr=is_pr)  # type: ignore[arg-type]
    agents = [
        {
            **dim.to_dict(),
            "task_prompt": build_agent_prompt(
                dim, diff=diff, rules=rules, paths=paths, tree=tree, diff_path=diff_path
            ),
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


def _findings_object(text: str) -> dict[str, Any] | None:
    """The first JSON object that actually carries a findings list."""
    decoder = json.JSONDecoder()
    pos = text.find("{")
    while pos >= 0:
        try:
            obj, _end = decoder.raw_decode(text[pos:])
        except json.JSONDecodeError:
            obj = extract_json(text[pos:])
        if isinstance(obj, dict) and "findings" in obj:
            return obj
        pos = text.find("{", pos + 1)
    return None


def parse_findings_blob(text: str, *, prefix: str = "") -> list[Finding]:
    """Read findings JSON from a specialist reply (tolerant of prose around the object)."""
    findings, _ok = parse_specialist(text, prefix=prefix)
    return findings


def parse_specialist(text: str, *, prefix: str = "") -> tuple[list[Finding], bool]:
    """Findings from one specialist reply, and whether the reply parsed as a findings object."""
    obj = _findings_object(text)
    if not isinstance(obj, dict) or "findings" not in obj:
        return [], False
    raw_findings = obj.get("findings")
    if not isinstance(raw_findings, list):
        return [], False
    out: list[Finding] = []
    dropped = 0
    for i, raw in enumerate(raw_findings, 1):
        if not isinstance(raw, dict):
            dropped += 1
            continue
        try:
            if prefix and not raw.get("id"):
                raw = {**raw, "id": f"{prefix}{i}"}
            out.append(Finding.from_dict(raw))
        except ValueError:
            dropped += 1
    if raw_findings and not out:
        return [], False
    return out, dropped == 0


def dedupe_findings(findings: list[Finding]) -> list[Finding]:
    """Drop near-duplicates: same summary+path, keep higher severity then confidence."""
    rank_sev = {"critical": 0, "suggestion": 1, "nice_to_have": 2}
    rank_conf = {"high": 0, "medium": 1, "low": 2}
    best: dict[str, Finding] = {}
    order: list[str] = []
    for finding in findings:
        loc = finding.locations[0] if finding.locations else None
        path = loc.path if loc else ""
        line = loc.start_line if loc and loc.start_line is not None else ""
        scenario = finding.failure_scenario.strip().lower()
        key = f"{finding.summary.strip().lower()}|{path}|{line}|{scenario}"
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
    parse_failures = 0
    for prefix, text in specialist_texts:
        parsed, ok = parse_specialist(text, prefix=f"{prefix}-")
        findings.extend(parsed)
        if not ok:
            parse_failures += 1
    findings = dedupe_findings(findings)
    rank_sev = {"critical": 0, "suggestion": 1, "nice_to_have": 2}
    rank_conf = {"high": 0, "medium": 1, "low": 2}
    findings = sorted(
        findings,
        key=lambda f: (rank_sev.get(f.severity, 9), rank_conf.get(f.confidence, 9)),
    )
    if effort == "low":
        findings = findings[:10]
    verdict = suggest_verdict(findings, effort=effort)
    note_bits = [notes.strip()] if notes.strip() else []
    if parse_failures:
        note_bits.append(
            f"{parse_failures} specialist reply(ies) did not parse as findings JSON; "
            "an empty finding list is not an approval."
        )
        if not findings and verdict == "approve":
            verdict = "comment" if effort != "low" else "none"
    report = ReviewReport(
        target=target,
        effort=effort,
        verdict=verdict,
        findings=findings,
        notes="\n".join(note_bits),
        live_evidence=list(live_evidence or []),
    )
    report.assign_ids()
    return report


def findings_json(findings: list[Finding]) -> str:
    return json.dumps([f.to_dict() for f in findings], indent=2)


def dimension_ids(dims: list[Dimension]) -> list[str]:
    return [d.id for d in dims]
