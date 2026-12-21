"""Save Markdown + JSON review reports under the project state directory."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from airlie.review.findings import ReviewReport

_SAFE = re.compile(r"[^a-zA-Z0-9._-]+")


def reports_dir(state_dir: Path, *, repo_slug: str | None = None) -> Path:
    """`state_dir/reviews` or `state_dir/reviews/<repo_slug>` for same-repo reports."""
    root = state_dir.expanduser().resolve() / "reviews"
    if repo_slug:
        return root / _SAFE.sub("-", repo_slug).strip("-")[:80]
    return root


def save_report(
    report: ReviewReport,
    state_dir: Path,
    *,
    repo_slug: str | None = None,
    when: datetime | None = None,
) -> tuple[Path, Path]:
    """Write `<stamp>-<target>.md` and `.json`. Returns (markdown_path, json_path)."""
    report.assign_ids()
    stamp = (when or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    safe_target = _SAFE.sub("-", report.target).strip("-")[:80] or "review"
    directory = reports_dir(state_dir, repo_slug=repo_slug)
    directory.mkdir(parents=True, exist_ok=True)
    base = directory / f"{stamp}-{safe_target}"
    md_path = base.with_suffix(".md")
    json_path = base.with_suffix(".json")
    md_path.write_text(report.to_markdown(), encoding="utf-8")
    json_path.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return md_path, json_path
