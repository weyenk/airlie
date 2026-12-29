---
name: create-e2e-tests
description: "Writes the end-to-end tests a story's QA kickoff notes call for, following the e2e guideline (critical journeys only, no in-stack mocking, idempotent, no fixed waits). Pushes back on E2E for lower-layer concerns. Point it at the kickoff notes. Test code only."
summary: Writes the e2e tests a story's QA kickoff notes call for, following the e2e guideline.
---
# Create E2E Tests

Writes the **end-to-end** tests a story's QA kickoff notes call for, following the e2e guideline. E2E tests are
the most expensive tests in the pyramid, so this skill is deliberate about what earns a place — and pushes back
when a planned case belongs at a lower layer. Point it at the kickoff notes.

## When to use

Invoke after `create-qa-kickoff-notes` has produced a plan, or when a story's critical journey needs E2E
coverage. This skill writes tests only — it does not change product code.

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the e2e
  section: required cases, file locations, existing coverage, gaps.
- **The guideline** — load the `qa-e2e` skill; if it is not available, read `docs/wiki/qa/e2e.md`. Follow it
  and cite its keyed rules (`e2e-01`…`e2e-10`).
- **The code and existing tests** — read the journey, the existing E2E suite, and the environment setup.

## Process

1. Read the kickoff notes' e2e section.
2. **Apply `e2e-01` first:** confirm the journey cannot be verified reliably at a lower layer. If it can, say
   so and recommend the lower layer; do not add E2E coverage for a lower-layer concern unless the developer
   explicitly overrides with a reason.
3. Load and follow the e2e guideline.
4. Read the journey and the existing E2E suite; set up an idempotent, production-equivalent environment with
   seeded, isolated test accounts. Sandbox third-party and regulated APIs.
5. Write the planned tests: one journey per test, no fixed waits (wait on observable conditions), assert
   business outcomes, clean up state.
6. Discover the repo's test command and run the new tests. A new E2E test should run green five consecutive
   times before it is trusted (`e2e-09`).
7. Report: files written, cases covered vs the plan, rules applied (keyed), smoke-subset candidacy, deviations,
   test results.

## Rules

- Write test code only. Never modify product code without explicit approval.
- Never delete or skip an existing test to get green; quarantine with a reason instead.
- No mocking of in-stack services; third-party/regulated APIs are sandboxed, never live.
- If E2E is catching bugs lower layers should catch, report it as a finding against the lower layers.
- Cite the keyed rules you applied; a test that violates one is a finding, not a pass.

## E2E guidance

- Write E2E only for critical journeys (financial, reputational, regulatory, cross-service) that no lower layer
  can verify. Be ruthless — the ice-cream-cone antipattern is the failure mode.
- Idempotent setup and mandatory state cleanup; no inter-test dependencies.
- No `cy.wait(3000)`-style fixed waits; wait for network/element/state conditions.
- Maintain the smoke subset (5–15 tests, under 5 minutes) as the deploy gate; the full suite runs nightly.
- Flaky E2E is quarantined immediately with a 5-business-day SLA; three flakes without a root-cause fix means
  delete. Record video/screenshots — failures without recordings cannot be diagnosed.