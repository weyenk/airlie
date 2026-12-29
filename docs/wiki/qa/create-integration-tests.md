---
name: create-integration-tests
description: "Writes the integration tests a story's QA kickoff notes call for, following the integration guideline (a real collaborator, controlled deps-of-deps). Checks first whether functional + contract already cover the risk. Point it at the kickoff notes. Test code only."
summary: Writes the integration tests a story's QA kickoff notes call for, after confirming the risk is not already covered.
---
# Create Integration Tests

Writes the **integration** tests a story's QA kickoff notes call for, following the integration guideline. The
guideline is emphatic that integration tests are often unnecessary — this skill checks that first. Point it at
the kickoff notes; it finds the integration section, writes the planned tests, and reports.

## When to use

Invoke after `create-qa-kickoff-notes` has produced a plan, or when a story's integration work is ready. This
skill writes tests only — it does not change product code.

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the
  integration section: required cases, file locations, existing coverage, gaps.
- **The guideline** — load the `qa-integration` skill; if it is not available, read
  `docs/wiki/qa/integration.md`. Follow it and cite its keyed rules (`integration-01`…`integration-10`).
- **The code and existing tests** — read the service under test, its collaborators, and any existing
  integration setup (docker-compose, testcontainers).

## Process

1. Read the kickoff notes' integration section.
2. **Apply `integration-01` first:** confirm that functional + contract coverage cannot already provide the
   confidence this test would add. If they can, say so, recommend contract coverage instead, and stop unless
   the developer explicitly overrides with a reason.
3. Load and follow the integration guideline.
4. Read the service under test and its collaborators; set up the real collaborator with its dependencies
   controlled (WireMock / testcontainers at the environment level).
5. Write the planned tests at the planned file locations. Cover the collaborator's error paths (404, 5xx,
   timeout, malformed schema, auth error). No real third-party calls.
6. Discover the repo's test command and run the new tests. Iterate until they pass, or report the failure.
7. Report: files written, cases covered vs the plan, rules applied (keyed), why integration was warranted (or
   not), deviations, test results.

## Rules

- Write test code only. Never modify product code without explicit approval.
- Never delete or skip an existing test to get green; quarantine with a reason instead.
- At least one real collaborator must run; do not stub the whole service.
- Broad integration tests run nightly, never on every PR — keep PR-scope tests narrow.
- Cite the keyed rules you applied; a test that violates one is a finding, not a pass.

## Integration guidance

- Calibrate breadth to risk: start narrow (your service + one real collaborator, deps-of-deps controlled);
  broaden only for cascading financial or regulated flows.
- Reset WireMock state between tests; start services once per run (`beforeAll`), not per test.
- Commit seed data and stable, human-readable test identities; reset mutable state in `afterAll`.
- Recorded WireMock mappings are committed, re-recorded rather than hand-edited, and Pact-backed for
  org-owned providers.