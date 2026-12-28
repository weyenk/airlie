---
name: create-accessibility-tests
description: "Writes the accessibility tests a story's QA kickoff notes call for, following the accessibility guideline (WCAG 2.2 AA, axe plus manual keyboard and screen-reader verification, role/label queries). Point it at the kickoff notes. Test code only."
summary: Writes the accessibility tests a story's QA kickoff notes call for, following the accessibility guideline.
---
# Create Accessibility Tests

Writes the **accessibility** tests a story's QA kickoff notes call for, following the accessibility guideline.
Point it at the kickoff notes; it finds the accessibility section, writes the planned coverage, and reports.

## When to use

Invoke after `create-qa-kickoff-notes` has produced a plan, or when a story adds or changes UI. This skill
writes tests only — it does not change product code.

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the
  accessibility section: components/screens, states, existing a11y coverage, gaps.
- **The guideline** — load the `qa-accessibility` skill; if it is not available, read
  `docs/wiki/qa/accessibility.md`. Follow it and cite its keyed rules
  (`accessibility-01`…`accessibility-12`).
- **The code and existing tests** — read the components/screens and any existing axe setup.

## Process

1. Read the kickoff notes' accessibility section.
2. Load and follow the accessibility guideline. WCAG 2.2 Level AA is the default bar unless the story names
   another.
3. Read the components and the existing a11y tooling.
4. Write the planned tests: axe scans on key components/screens, role/accessible-name queries, keyboard
   operability, focus management, contrast, announcements for async changes, and `prefers-reduced-motion`.
   Cover loading, error and empty states plus the happy path.
5. Where automated tools cannot judge (focus order quality, announcement clarity, meaning), record a manual
   keyboard / screen-reader pass as a required step — automation is a floor, not a ceiling.
6. Discover the repo's test command and run the new tests. Iterate until they pass, or report the failure.
7. Report: files written, cases covered vs the plan, rules applied (keyed), manual-verification steps required,
   deviations, test results.

## Rules

- Write test code only. Never modify product code without explicit approval.
- Never delete or skip an existing a11y test to get green; quarantine with a reason instead.
- Never trust an axe scan alone — pair it with manual verification on critical flows.
- Cite the keyed rules you applied; a test that violates one is a finding, not a pass.

## Accessibility guidance

- Native semantic HTML first; ARIA only where HTML falls short, and then complete and valid (the first rule of
  ARIA).
- Query the way an assistive technology does — `getByRole` / `getByLabelText` — so semantics are asserted
  implicitly.
- Every interactive element reachable and operable by keyboard with a visible focus indicator; focus moves into
  dialogs, is trapped while open, and is restored on close.
- Contrast 4.5:1 (text) / 3:1 (large text and essential graphics); never encode meaning in colour alone.
- An accessibility regression is a bug: quarantine and fix it like any other defect.