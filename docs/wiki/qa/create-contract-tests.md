---
name: create-contract-tests
description: "Writes the consumer-driven contract tests a story's QA kickoff notes call for, following the contract guideline (Pact mock provider, consumer drives the contract). Point it at the kickoff notes. Test code only."
summary: Writes the contract tests a story's QA kickoff notes call for, following the contract guideline.
---
# Create Contract Tests

Writes the **contract** tests a story's QA kickoff notes call for, following the contract guideline. Point it
at the kickoff notes; it finds the contract section, writes the planned tests, and reports.

## When to use

Invoke after `create-qa-kickoff-notes` has produced a plan, or when a story adds or changes a service
boundary. This skill writes tests only — it does not change product code.

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the contract
  section: required cases, file locations, existing coverage, gaps.
- **The guideline** — load the `qa-contract` skill; if it is not available, read `docs/wiki/qa/contract.md`.
  Follow it and cite its keyed rules (`contract-01`…`contract-10`).
- **The code and existing tests** — read the consumer client code, the provider's spec, and any existing pact
  setup.

## Process

1. Read the kickoff notes' contract section.
2. Load and follow the contract guideline.
3. Read the consumer client and the provider contract/spec.
4. Write the consumer tests against the **Pact mock provider** (no live service communication): contract only
   the fields the consumer uses; `like()` matchers for volatile values; descriptive provider states; one
   interaction per documented error status code.
5. Where a fake is used at the functional or component layer for this boundary, align its shape to the contract.
6. Discover the repo's test command and run the new tests. Iterate until they pass, or report the failure.
7. Report: files written, cases covered vs the plan, rules applied (keyed), deviations, test results, and any
   provider-verification or Can-I-Deploy gate that must be wired.

## Rules

- Write test code only. Never modify product code without explicit approval.
- Never delete or skip an existing test to get green; quarantine with a reason instead.
- No live service communication during a contract test — the mock provider only.
- Do not contract fields the consumer never reads; do not test provider business logic or performance.
- Cite the keyed rules you applied; a test that violates one is a finding, not a pass.

## Contract guidance

- The consumer drives the contract: record the interactions the consumer actually needs, then let provider
  verification confirm the real service satisfies them.
- Provider states must be implementable English ("an order with ID ord-001 exists"), not opaque labels.
- Publish pact files to the broker tagged with branch/environment; retain them for deployed versions.
- **Can I Deploy** is a mandatory gate before deploying to any environment — flag it if it is not present.
- A failed provider verification is a breaking change: coordinate with consumers before merging.