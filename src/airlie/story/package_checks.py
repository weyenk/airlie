"""What the architect is told when a layer's package comes back.

The mechanical readiness checks this module used to run are gone. Placing a package in a scratch worktree,
running the gate's ruff steps over it, parsing its test text with `ast`, and proving each covered test is
new (or a declared guard) and red on the base went with `story/pipeline.py`, the driver the 2026-11-21
engine swap (d264d04c) deleted; the four-kind engine answers that step with a WORK node's own gate evidence
and never drove a package checker. `PackageChecker`, its twelve helpers, `as_checked` and `AS_CHECKED_CHARS`
were deleted here as unreachable — `git log -S"PackageChecker("` names the commit that removed their last
caller, and the finding texts only they rendered (`PROOF_MISMATCH`, `NOT_NEW`, `TOO_LARGE`, `NO_METHOD`,
`FILE_EXISTS`, `FILE_MISSING`, `NO_MODULE`, `NO_NAME`, `SWEEP_LIMIT`, `PROOF_GUARD`, `ROOTS`, `_PARAMS`)
went with them.

What survives is the retry's reply text, which `airlie triage` still builds for Muse and
`package_feedback_said` still renders: nothing here checks a package, it only says what a check found. The
`placed` branch still calls `package_json` and the `previous` branch still expects the text `as_checked`
used to produce, so both keep their contract; a rebuild of the check adds its finding kinds to
`layer_checks.FINDING_KINDS` and its steering ids to the hub, and this module needs no change."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict

from airlie.story.layer_checks import Finding, Said, listed_findings
from airlie.story.package import Package


def package_feedback_said(
    findings: Sequence[Finding], previous: str = "", *, placed: Package | None = None
) -> tuple[str, tuple[str, ...]]:
    """What the architect is told when its package comes back, and the hub ids in it, in order: the caller
    that sends it emits a `steer` event for each. `checks-found`, a line per finding (with
    `passes-before-code-choice` and `loose-match` where they apply), then, with `previous` (the package as
    checked, `as_checked`), `package-as-checked` and it, then `package-fix`.

    With `placed` (a package written with the file tools, the tool-written packages design, 2026-11-06) its
    test files are put back in the next try's checkout as checked, so they are named, not pasted:
    `package-files-placed`, their paths and its JSON object (`package_json`), then `package-fix-tools`."""
    said = Said()
    lines = listed_findings(findings, said)
    if placed is not None:
        paths = "\n".join(f"- {p}" for p in sorted(placed.tests))
        lines += [said("package-files-placed"), paths, package_json(placed)]
        return "\n".join([*lines, said("package-fix-tools")]), tuple(said.ids)
    if previous:
        lines += [said("package-as-checked"), previous]
    return "\n".join([*lines, said("package-fix")]), tuple(said.ids)


def package_json(package: Package) -> str:
    """The package's ```json object as the contract asks for it, its guards kept (2026-11-06)."""
    obj = {
        "type": "package",
        "files": [asdict(f) for f in package.files],
        "interfaces": [asdict(i) for i in package.interfaces],
        "steps": list(package.steps),
        "covers": {k: list(v) for k, v in package.covers.items()},
        **({"guards": dict(package.guards)} if package.guards else {}),  # kept on a retry (2026-11-06)
        "done_when": package.done_when,
    }
    return f"```json\n{json.dumps(obj, indent=1, ensure_ascii=False)}\n```"
