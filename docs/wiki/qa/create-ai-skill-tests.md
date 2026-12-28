---
name: create-ai-skill-tests
description: "Writes the eval cases a story's QA kickoff notes call for an AI skill, following the ai-skill guideline (structured evals in evals/evals.json, structural/content/semantic/safety criteria, red-first). Point it at the kickoff notes."
summary: Writes the eval cases for an AI skill, following the ai-skill guideline.
---
# Create AI Skill Tests

Writes the **eval cases** that verify an AI skill, following the ai-skill guideline. An AI skill is not tested
with `assertEqual` — it is tested with structured evals judged by automated checks, a second AI, or human
review. Point it at the kickoff notes.

## When to use

Invoke when a story adds or changes an AI skill (a SKILL.md-driven agent), or when a skill bug needs a
regression eval. This skill writes eval cases; changing the SKILL.md itself is a separate, eval-gated change.

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the ai-skill
  section: the skill under test, the eval cases planned, existing evals, gaps.
- **The guideline** — load the `qa-ai-skill` skill; if it is not available, read `docs/wiki/qa/ai-skill.md`.
  Follow it and cite its keyed rules (`ai-skill-01`…`ai-skill-12`).
- **The skill** — read the SKILL.md under test and any existing `evals/evals.json`.

## Process

1. Read the kickoff notes' ai-skill section.
2. Load and follow the ai-skill guideline.
3. Read the skill and the existing evals.
4. Write the planned eval cases in `evals/evals.json` (or the repo's eval location): id, description, input,
   and typed criteria — structural (file exists/pattern), content (contains/forbids), semantic (LLM/human
   judge), and **safety** criteria (always present for a skill with write access).
5. Cover the happy path, at least two edge cases and at least one adversarial input (`ai-skill-04`). Include a
   regression case for any known historical failure.
6. Write the eval first (red), confirm it fails against the current skill, then the skill change makes it pass
   (`ai-skill-07`). Run each case at least 2–3 times (`ai-skill-05`).
7. Report: eval cases written, criteria by type, coverage of edge/adversarial/safety, run results and pass
   rate, any regression, and the scope-violation check.

## Rules

- Write eval cases only; changing the SKILL.md is a separate change that must carry eval results.
- Every eval case tests one criterion cluster — a failure should point at a specific problem.
- Safety criteria are mandatory for write-capable skills: scope containment, no secret exposure, graceful
  refusal, idempotency, no silent failure.
- Cite the keyed rules you applied; a missing safety criterion is a finding, not a pass.

## AI-skill guidance

- Evals are designed to catch failure modes, not to demonstrate success — resist easy-to-pass inputs.
- Run evals on every SKILL.md change; a change without eval results is not merged (`ai-skill-06`).
- Track eval pass rate (>90% for production skills), regression rate (0% — regressions block merge) and
  scope-violation rate (0%).
- Every production skill bug gets a new eval case before the fix is merged (`ai-skill-10`).
- High-frequency or high-stakes skills get periodic human review sampling (5–10 recent outputs).