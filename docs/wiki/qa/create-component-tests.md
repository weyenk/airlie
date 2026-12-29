---
name: create-component-tests
description: "Writes the component tests a story's QA kickoff notes call for, following the component guideline (test like a user, role/label queries, msw at the network boundary). Point it at the kickoff notes. Test code only."
summary: Writes the component tests a story's QA kickoff notes call for, following the component guideline.
---
# Create Component Tests

Writes the **component** tests a story's QA kickoff notes call for, following the component guideline. Point it
at the kickoff notes; it finds the component section, writes the planned tests, and reports.

## When to use

Invoke after `create-qa-kickoff-notes` has produced a plan, or when a story's UI component work is ready. This
skill writes tests only — it does not change product code.

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the component
  section: required cases, file locations, existing coverage, gaps.
- **The guideline** — load the `qa-component` skill; if it is not available, read `docs/wiki/qa/component.md`.
  Follow it and cite its keyed rules (`component-01`…`component-10`). For accessibility assertions, also follow
  `docs/wiki/qa/accessibility.md`.
- **The code and existing tests** — read the component, its providers, and the existing component tests.

## Process

1. Read the kickoff notes' component section.
2. Load and follow the component guideline.
3. Read the component and the existing component tests; set up the shared `Providers` wrapper and msw handlers.
4. Write the planned tests at the planned file locations: query by role and accessible name, interact via
   `userEvent`, assert what the user experiences. Cover loading, error and empty states plus the happy path.
   Add an axe assertion on key screens and forms.
5. Discover the repo's test command and run the new tests. Iterate until they pass, or report the failure.
6. Report: files written, cases covered vs the plan, rules applied (keyed), deviations, test results.

## Rules

- Write test code only. Never modify product code without explicit approval.
- Never delete or skip an existing test to get green; quarantine with a reason instead.
- No assertions on internal state, CSS classes or component display names.
- Mock at the network boundary (msw), not at the hook or client boundary; reset handlers in `afterEach`.
- Cite the keyed rules you applied; a test that violates one is a finding, not a pass.

## Component guidance

- Test like a user: the more the test resembles real use, the more confidence it gives. Use the
  highest-priority query that uniquely identifies the element; `getByTestId` is a last resort.
- No `setTimeout` or `sleep`; use `findBy*` / `waitFor` and await `userEvent`.
- Render the smallest subtree that includes the feature; share a `Providers` wrapper rather than wiring context
  per test.
- Snapshot tests only for small, meaningful structures — inline and reviewed; never as a matcher substitute.
- Keep the suite fast: several hundred component tests should still run in under two minutes.