---
name: create-visual-regression-tests
description: "Writes the visual regression tests a story's QA kickoff notes call for, following the visual-regression guideline (stabilised snapshots, per-state and per-viewport, human diff review). Point it at the kickoff notes. Test code only."
summary: Writes the visual regression tests a story's QA kickoff notes call for, following the visual-regression guideline.
---
# Create Visual Regression Tests

Writes the **visual regression** tests a story's QA kickoff notes call for, following the visual-regression
guideline. Point it at the kickoff notes; it finds the section, writes the planned snapshot coverage, and
reports.

## When to use

Invoke after `create-qa-kickoff-notes` has produced a plan, or when a story changes rendered UI. This skill
writes tests only — it does not change product code and never approves a diff.

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the visual
  section: which components/states/viewports, existing snapshots, gaps.
- **The guideline** — load the `qa-visual-regression` skill; if it is not available, read
  `docs/wiki/qa/visual-regression.md`. Follow it and cite its keyed rules
  (`visual-regression-01`…`visual-regression-10`).
- **The code and existing tests** — read the components/screens, the existing snapshot setup, and the visual
  tooling config.

## Process

1. Read the kickoff notes' visual section.
2. Load and follow the visual-regression guideline.
3. Read the components and the existing snapshot tooling; confirm stabilisation is in place (animations off,
   time frozen, IDs seeded, async awaited, third parties blocked).
4. Write the planned snapshots: each significant state separately, named explicitly, across the viewport matrix
   (at minimum 375 / 768 / 1280). Prefer component-level snapshots; page-level only for critical composed
   flows.
5. Discover the repo's test command and generate the snapshots. Do **not** approve any diff — leave them for
   human review.
6. Report: files/snapshots written, states and viewports covered vs the plan, rules applied (keyed),
   stabilisation applied, deviations, and the diffs awaiting review.

## Rules

- Write test code only. Never modify product code without explicit approval.
- Never auto-approve a diff; unresolved diffs block merge (`visual-regression-02`, `visual-regression-06`).
- Do not add snapshots to an unstable component — stabilise first or report why it is not ready.
- Cite the keyed rules you applied; a snapshot that violates one is a finding, not a pass.

## Visual guidance

- A diff is neither pass nor fail — it is a question: "was this change intentional?" A human answers it.
- Snapshot each state (default, hover, active, disabled, loading, error, empty, focused), not one per component.
- Baselines update only by explicit human approval on the default branch; configure viewports and
  stabilisation centrally, not per snapshot.
- Theme and dark mode are separate named snapshots where the product supports themes.
- Start with design-system components — they catch regressions upstream before they propagate to every screen.