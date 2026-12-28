---
name: create-unit-tests
description: "Writes the unit tests a story's QA kickoff notes call for, following the unit guideline (pure logic in isolation, mocked seams, FIRST). Point it at the kickoff notes. Test code only."
summary: Writes the unit tests a story's QA kickoff notes call for, following the unit guideline.
---
# Create Unit Tests

Writes the **unit** tests a story's QA kickoff notes call for, following the unit guideline. Point it at the
kickoff notes; it finds the unit section, writes the planned tests in the right places, and reports.

## When to use

Invoke after `create-qa-kickoff-notes` has produced a plan, or when a story's unit work is ready. This skill
writes tests only — it does not change product code.

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the unit
  section: required cases, file locations, existing coverage, gaps.
- **The guideline** — load the `qa-unit` skill; if it is not available, read `docs/wiki/qa/unit.md`. Follow it
  and cite its keyed rules (`unit-01`…`unit-12`) in the report.
- **The code and existing tests** — read the code under test and the existing unit tests to match the repo's
  layout, naming and runner.

## Process

1. Read the kickoff notes' unit section. If the story has no unit plan, say so and ask whether to proceed.
2. Load and follow the unit guideline.
3. Read the code under test and the existing unit tests.
4. Write the planned tests at the planned file locations, following the guideline. Where the guideline requires
   red-first, confirm each new test fails before the implementation is correct.
5. Discover the repo's test command (pyproject / Taskfile / package.json / Makefile / CI config) and run the
   new tests. Iterate until they pass, or report the failure with its output.
6. Report: files written, cases covered vs the plan, rules applied (keyed), deviations and why, test results.

## Rules

- Write test code only. Never modify product code without explicit approval.
- Never delete or skip an existing test to get green; quarantine with a reason instead.
- Stay inside the unit boundary. Infrastructure plumbing belongs at the integration layer — say so in the
  report rather than mis-layering it.
- Cite the keyed rules you applied; a test that violates one is a finding, not a pass.

## Unit guidance

- One unit in isolation. Mock at architectural seams (HTTP, databases, clocks, randomness); never mock what you
  own; prefer fakes over mocks; assert observable behaviour, not call interactions.
- Cover the happy path, every branch and guard, edge cases (empty, null, zero, boundary, max) and error
  conditions.
- FIRST: fast, independent, repeatable, self-validating, timely. Arrange–Act–Assert with visually distinct
  phases; no loops or conditionals in the assert.
- Coverage: 80% line+branch for net-new code, near-100% branch for critical logic; never decrease coverage on
  modified files.
- No weak matchers (`toBeTruthy`, `toBeDefined`) where a precise matcher exists; no committed skips without a
  ticket.