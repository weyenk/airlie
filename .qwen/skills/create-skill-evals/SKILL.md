---
name: create-skill-evals
description: "Authors and runs eval-driven iterations for a SKILL.md-driven skill: test cases in evals/evals.json, with-skill vs baseline runs, assertions, evidence-backed grading, benchmark deltas, human review, and generalized skill fixes. Grounded in the agentskills.io evaluating-skills guide."
summary: Runs eval-driven iteration for a skill — evals.json, baseline runs, assertions, grading, benchmarks, feedback, improvement loop.
---
# Create Skill Evals

Answers whether a skill produces good outputs **reliably** — across varied prompts, in edge cases, and better
than no skill at all — using eval-driven iteration. Point it at the skill under test (e.g. one of the
`skills/studio-stack/skills/*/SKILL.md` skills, or a pasted SKILL.md); it authors the test cases, runs the
with/without comparison, grades, aggregates, and turns the signals into skill improvements.

## When to use

Invoke when a skill (a SKILL.md-driven capability) needs its output quality measured or improved: after
writing or editing a SKILL.md, when output seems to work on one prompt but you suspect it is unreliable, or
when comparing a new skill version against an old one. This skill runs the eval loop; changing the SKILL.md
itself is a separate, eval-gated step.

## Inputs

- **The skill under test** — a path to its directory (or a pasted SKILL.md), else ask. Read it before doing
  anything else.
- **Grounding source** — read `references/evaluating-skills.md` next to this SKILL.md (transcribed from
  https://agentskills.io/skill-creation/evaluating-skills on 2026-12-28). It is the authoritative eval
  methodology; where this file and it disagree, the grounding doc wins and the discrepancy is reported.
- **Existing state** — an existing `evals/evals.json`, a previous workspace (`iteration-N/` dirs), or a
  previous skill version to use as baseline.
- **An engine** — `task bench:skill-eval` runs through the Engine seam, so the run role's model must be
  served by a configured engine (airlie hosts no inference). Defaults: run role `architect`, judge role
  `judge`; override with `--role` / `--judge-role`.

## The framework

Airlie implements the methodology as `task bench:skill-eval -- <skill-dir>` (`src/airlie/bench/skill_eval.py`,
documented in `docs/bench/README.md`, *Skill evals*): it scaffolds the workspace
(`docs/bench/skill-evals/<skill>/iteration-N/`, `--workspace` to move it), runs every eval twice through the
Engine seam — `with_skill` (the whole SKILL.md as the system prompt) and `without_skill` (baseline) — as a
single completion each, writes `outputs/reply.md`, `request.json` (the transcript) and `timing.json` per arm,
grades assertions with an LLM judge into `grading.json` (the framework computes the summary and fails a PASS
that quotes no evidence), and aggregates `benchmark.json` (per-config means and the with/without delta).
`--no-grade` runs only, `--no-run --iteration N` grades an existing iteration, `--force` redoes, arms that
already have a reply are skipped so an iteration resumes. What the framework does NOT do — authoring cases
and assertions, pattern analysis, human review, skill edits — is yours.

## Process

1. **Design test cases.** Write `evals/evals.json` inside the skill directory: `skill_name` plus 2–3 evals,
   each with a realistic `prompt`, a human-readable `expected_output`, and optional `files`. Vary phrasing,
   detail and formality; include at least one edge case (malformed input, unusual request, ambiguous
   instruction). Start small — do not over-invest before the first round.
2. **Run the first iteration.** `task bench:skill-eval -- <skill-dir> --no-grade` — the framework creates
   `iteration-1/`, runs both arms in clean single-shot contexts, and captures timing. Read the replies
   before writing any assertions.
3. **Write assertions after seeing the first outputs.** Add objective, verifiable checks per eval to
   `evals/evals.json`. Skip assertions for qualities only a human can judge.
4. **Grade and aggregate.** `task bench:skill-eval -- <skill-dir> --no-run --iteration 1` — the judge grades
   every assertion against the actual output with quoted evidence, and `benchmark.json` gets the means and
   the delta. Focus on raw pass counts and delta in early iterations; stddev only matters with multiple
   runs per eval.
5. **Analyze patterns.** Remove/replace assertions that always pass in both configurations; investigate
   assertions that always fail in both; study where the skill wins; tighten instructions when runs are
   inconsistent; read the `request.json` transcripts for time/token outliers. Also review the assertions
   themselves — too easy, too hard, or unverifiable ones get fixed next iteration. For mechanical checks
   (valid JSON, row counts, file existence) write a small verification script and run it beside the judge.
6. **Human review.** Present outputs alongside grades; record specific, actionable feedback per eval in
   `feedback.json` at the iteration root (empty string = looked fine) — the framework echoes it in the next
   render.
7. **Iterate.** Feed failed assertions + human feedback + transcripts + the current SKILL.md to the model
   and have it propose changes that generalize (no narrow patches), keep the skill lean, explain the why,
   and bundle helper scripts that runs keep reinventing into `scripts/`. Apply, rerun with
   `task bench:skill-eval -- <skill-dir>` (a fresh `iteration-N+1/`), grade, review with a human. Repeat.
   For old-vs-new version comparison, snapshot the previous version (`cp -r <skill-dir> <workspace>/skill-snapshot/`)
   and run the framework against the snapshot directory — its `with_skill` arm *is* the old version.

**Stop** when results satisfy the user, feedback is consistently empty, or iterations stop improving
meaningfully.

## Rules

- Clean context per run — never let development state leak into an eval.
- Every PASS carries concrete evidence; no benefit of the doubt.
- Assertions only for objectively checkable qualities; style/feel belongs to human review.
- Never delete or weaken an assertion to get green — fix it with a reason, or quarantine it.
- Baseline discipline: when improving a skill, snapshot the previous version before editing and run against
  the snapshot.
- Skill edits are a separate step from eval authoring, and each edit must carry eval results from a fresh
  iteration.

## Guidance

- Evals are designed to catch failure modes, not to demonstrate success — resist easy-to-pass inputs.
- Realistic prompts beat vague ones: real users mention paths, names, and personal context.
- A skill that triples tokens for a large quality gain is a different trade-off than one that is both better
  and cheaper — report the delta, not just the pass rate.
- Blind version comparison (judge scores both outputs without knowing which is which) complements assertion
  grading for holistic quality.
- The framework runs each arm as a single completion: tool-using skills are graded on what the model
  *would do*, not on executed artifacts. That is fine for comparing versions and prose-shaped skills — say
  so in the report when the skill under test needs real tools, rather than presenting the numbers as a
  harness run.
- Repo companion: for airlie skills, `docs/wiki/qa/ai-skill.md` is the authoritative QA guideline — its
  keyed rules govern the eval *content*: typed structural/content/semantic/safety criteria (ai-skill-03),
  safety evals always present for write-capable skills (ai-skill-08), pass-rate targets and 2–3 runs per
  case (ai-skill-05), red-first workflow (ai-skill-07). The grounding source governs the iteration
  *process*. One divergence is deliberate and documented: ai-skill-02's `evals/evals.json` carries
  description/input/typed criteria, while this framework reads the agentskills.io schema
  (prompt/expected_output/files/assertions) — same file, the framework's keys follow the grounding doc.
  The repo's eval-authoring skill is `docs/wiki/qa/create-ai-skill-tests.md`.