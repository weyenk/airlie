---
name: create-mutation-tests
description: "Runs mutation testing on a story's changed scope, triages surviving mutants, and strengthens the unit tests that let Critical/High survivors escape. Follows the mutation guideline. Product-code changes to kill mutants need explicit approval."
summary: Runs mutation testing, triages survivors, and strengthens tests for Critical/High mutants.
---
# Create Mutation Tests

Runs **mutation testing** over a story's changed scope, triages the surviving mutants, and strengthens the unit
tests that let dangerous mutants escape. Mutation testing is a unit-test *quality* signal: it does not replace
other layers, it proves the unit suite would catch realistic bugs. Point it at the kickoff notes.

## When to use

Invoke after unit tests exist for a story's changed code, or as a pre-merge gate on a critical module. The unit
suite must be green before a run (`mutation-01`).

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the mutation
  section: scope, run target, tool.
- **The guideline** — load the `qa-mutation` skill; if it is not available, read `docs/wiki/qa/mutation.md`.
  Follow it and cite its keyed rules (`mutation-01`…`mutation-10`).
- **The scope** — the changed files (`git diff <base>...HEAD`) unless the developer names a wider scope.

## Process

1. Confirm the unit suite is green. If it is red, stop — mutation results on a failing suite are meaningless.
2. Load and follow the mutation guideline.
3. Choose the tool the repo already configures (Stryker / PIT / mutmut / Stryker.NET); do not introduce a
   second framework (`mutation-03`). Scope = changed files by default (`mutation-02`).
4. Run the mutation tool over the scope. Apply the exclude patterns from §6 (generated code, DTOs, logging,
   boilerplate, vendored, config), each with a one-line rationale.
5. Triage every survivor Critical / High / Medium / Low using the §7 rubric.
6. Strengthen the unit tests for **Critical and High** survivors (test code only). Product-code changes to kill
   a mutant require explicit approval (`mutation-08`). Re-run to confirm the score improved and survivors were
   killed (`mutation-09`).
7. Report: scope, tool, mutation score (killed/total), the triaged survivor table, tests strengthened, ignores
   with rationale, and any Critical/High deferral needing exception approval.

## Rules

- Strengthen test code first; never change product code to kill a mutant without explicit approval.
- Never ignore a survivor without documentation; never ignore Critical or High without exception approval.
- Prioritise Critical → High → Medium; skip Low unless explicitly requested.
- Cite the keyed rules you applied; an undocumented ignore is a finding, not a pass.

## Mutation guidance

- Critical modules (auth, pricing, payments) require ≥ 70% mutation score; PR-scope runs are report-only in v1.
- A survivor is a mutant the tests did not kill — usually a weak assertion. Critical/High survivors must be
  addressed before merge.
- Use the §7 triage report template so the result is auditable.
- Track the score trend over time; investigate a regression greater than 5 points week-over-week.