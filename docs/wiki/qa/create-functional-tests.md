---
name: create-functional-tests
description: "Writes the functional tests a story's QA kickoff notes call for, following the functional guideline (full vertical slice through the real entry point, external deps doubled). Point it at the kickoff notes. Test code only."
summary: Writes the functional tests a story's QA kickoff notes call for, following the functional guideline.
---
# Create Functional Tests

Writes the **functional** tests a story's QA kickoff notes call for, following the functional guideline. Point
it at the kickoff notes; it finds the functional section, writes the planned tests in the right places, and
reports.

## When to use

Invoke after `create-qa-kickoff-notes` has produced a plan, or when a story's functional work is ready. This
skill writes tests only — it does not change product code.

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the
  functional section: required cases, file locations, existing coverage, gaps.
- **The guideline** — load the `qa-functional` skill; if it is not available, read `docs/wiki/qa/functional.md`.
  Follow it and cite its keyed rules (`functional-01`…`functional-12`) in the report.
- **The code and existing tests** — read the code under test, any OpenAPI/spec, and the existing functional
  tests to match the repo's layout, naming and runner.

## Process

1. Read the kickoff notes' functional section. If the story has no functional plan, say so and ask whether to
   proceed.
2. Load and follow the functional guideline.
3. Read the code under test, the spec (if any), and the existing functional tests.
4. Write the planned tests at the planned file locations, driving the **real entry point** (inject / exported
   handler / message handler). Where the guideline requires red-first, confirm each new test fails before the
   fake is configured correctly.
5. Discover the repo's test command and run the new tests. Iterate until they pass, or report the failure with
   its output.
6. Report: files written, cases covered vs the plan, rules applied (keyed), deviations and why, test results.

## Rules

- Write test code only. Never modify product code without explicit approval.
- Never delete or skip an existing test to get green; quarantine with a reason instead.
- No real network calls in a functional test. If a case needs a live dependency, it belongs at integration —
  say so in the report.
- Cite the keyed rules you applied; a test that violates one is a finding, not a pass.

## Functional guidance

- Everything inside the module boundary is real; everything across a network, process or service boundary is a
  controlled double. Reset all fakes and stubs in `afterEach`.
- Derive scope from the OpenAPI/spec where one exists: every path + method and every documented response code.
- Cover the happy path, input validation, auth (401/403), not-found (404), conflict (409) and at least one
  dependency-failure path per endpoint.
- Assert the response body, not just the status code — a 200 with the wrong body is a bug.
- Keep the suite fast (target under 60 seconds); profile away any hidden real I/O.