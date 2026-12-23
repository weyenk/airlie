"""Canonical findings for user-started `/review` (not the Studio build reviewer schema)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal

Severity = Literal["critical", "suggestion", "nice_to_have"]
Confidence = Literal["high", "medium", "low"]
Verdict = Literal["approve", "request_changes", "comment", "none"]

SEVERITIES: tuple[Severity, ...] = ("critical", "suggestion", "nice_to_have")
CONFIDENCES: tuple[Confidence, ...] = ("high", "medium", "low")
VERDICTS: tuple[Verdict, ...] = ("approve", "request_changes", "comment", "none")


@dataclass(frozen=True)
class Location:
    path: str
    start_line: int | None = None
    end_line: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(frozen=True)
class Finding:
    id: str
    severity: Severity
    confidence: Confidence
    summary: str
    failure_scenario: str
    locations: tuple[Location, ...] = ()
    evidence: str = ""
    verified: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "severity": self.severity,
            "confidence": self.confidence,
            "summary": self.summary,
            "failure_scenario": self.failure_scenario,
            "locations": [loc.to_dict() for loc in self.locations],
            "evidence": self.evidence,
            "verified": self.verified,
        }

    @classmethod
    def from_dict(cls, raw: object) -> Finding:
        if not isinstance(raw, dict):
            raise ValueError("finding must be an object")
        severity = str(raw.get("severity", "")).lower().replace(" ", "_")
        if severity == "nice-to-have":
            severity = "nice_to_have"
        confidence = str(raw.get("confidence", "medium")).lower()
        if severity not in SEVERITIES:
            raise ValueError(f"severity must be one of {', '.join(SEVERITIES)}")
        if confidence not in CONFIDENCES:
            raise ValueError(f"confidence must be one of {', '.join(CONFIDENCES)}")
        summary = str(raw.get("summary") or "").strip()
        scenario = str(raw.get("failure_scenario") or raw.get("failureScenario") or "").strip()
        if not summary:
            raise ValueError("finding needs a summary")
        if not scenario:
            raise ValueError("finding needs a failure_scenario")
        locations: list[Location] = []
        for loc in raw.get("locations") or []:
            if not isinstance(loc, dict):
                continue
            path = str(loc.get("path") or loc.get("file") or "").strip()
            if not path:
                continue
            start = loc.get("start_line", loc.get("line"))
            end = loc.get("end_line")
            locations.append(Location(path, _as_line(start), _as_line(end)))
        return cls(
            id=str(raw.get("id") or ""),
            severity=severity,
            confidence=confidence,
            summary=summary,
            failure_scenario=scenario,
            locations=tuple(locations),
            evidence=str(raw.get("evidence") or ""),
            verified=bool(raw.get("verified", False)),
        )


def _as_line(value: object) -> int | None:
    """A line number from model JSON: ints, and digit strings models often emit."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


@dataclass
class ReviewReport:
    """A saved review: Markdown for people, JSON for scripts."""

    target: str
    effort: str
    verdict: Verdict
    findings: list[Finding] = field(default_factory=list)
    notes: str = ""
    live_evidence: list[dict[str, Any]] = field(default_factory=list)

    def assign_ids(self) -> None:
        """Fill empty finding ids as F1, F2, … in report order."""
        numbered: list[Finding] = []
        for i, finding in enumerate(self.findings, 1):
            fid = finding.id or f"F{i}"
            numbered.append(replace(finding, id=fid))
        self.findings = numbered

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "effort": self.effort,
            "verdict": self.verdict,
            "findings": [f.to_dict() for f in self.findings],
            "notes": self.notes,
            "live_evidence": list(self.live_evidence),
        }

    def to_markdown(self) -> str:
        lines = [
            f"# Code review: {self.target}",
            "",
            f"- Effort: `{self.effort}`",
            f"- Verdict: **{self.verdict}**",
            "",
        ]
        if not self.findings:
            lines.append("No findings.")
        else:
            lines.append("## Findings")
            lines.append("")
            for finding in self.findings:
                loc = ""
                if finding.locations:
                    bits = []
                    for loc_item in finding.locations:
                        if loc_item.start_line is not None:
                            bits.append(f"{loc_item.path}:{loc_item.start_line}")
                        else:
                            bits.append(loc_item.path)
                    loc = f" ({', '.join(bits)})"
                lines.append(f"### {finding.id}: {finding.summary}{loc}")
                lines.append("")
                lines.append(
                    f"- Severity: `{finding.severity}` · Confidence: `{finding.confidence}`"
                    f"{' · verified' if finding.verified else ''}"
                )
                lines.append(f"- Failure scenario: {finding.failure_scenario}")
                if finding.evidence:
                    lines.append(f"- Evidence: {finding.evidence}")
                lines.append("")
        if self.live_evidence:
            lines.append("## Live evidence")
            lines.append("")
            for item in self.live_evidence:
                tool = item.get("tool", "?")
                status = item.get("status", "?")
                detail = str(item.get("detail", ""))
                if "\n" in detail:
                    lines.append(f"- `{tool}`: {status}")
                    lines.append("")
                    lines.append("```")
                    lines.append(detail.strip())
                    lines.append("```")
                else:
                    lines.append(f"- `{tool}`: {status}" + (f" — {detail}" if detail else ""))
            lines.append("")
        if self.notes.strip():
            lines.append("## Notes")
            lines.append("")
            lines.append(self.notes.strip())
            lines.append("")
        lines.append("Review complete.")
        lines.append("")
        return "\n".join(lines)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ReviewReport:
        verdict = str(raw.get("verdict") or "none").lower()
        if verdict not in VERDICTS:
            raise ValueError(f"verdict must be one of {', '.join(VERDICTS)}")
        findings = [Finding.from_dict(f) for f in raw.get("findings") or []]
        report = cls(
            target=str(raw.get("target") or ""),
            effort=str(raw.get("effort") or ""),
            verdict=verdict,
            findings=findings,
            notes=str(raw.get("notes") or ""),
            live_evidence=[dict(x) for x in raw.get("live_evidence") or [] if isinstance(x, dict)],
        )
        report.assign_ids()
        return report


def cap_approve_at_comment(verdict: Verdict) -> Verdict:
    """Medium effort never posts Approve; Chat presentation caps Approve at Comment."""
    return "comment" if verdict == "approve" else verdict
