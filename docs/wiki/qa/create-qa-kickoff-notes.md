---
name: create-qa-kickoff-notes
description: "Creates the QA kickoff notes (test plan) for a story from its acceptance criteria, the docs the team keeps, and the delta between main and the branch. Tool-agnostic — no issue tracker or wiki is assumed. Use before writing any tests."
summary: Creates the QA kickoff notes (test plan) for a story from acceptance criteria, docs and the delta.
---
# Create QA Kickoff Notes

Produces the **QA kickoff notes** for a story — the test plan every `create-*-tests` skill consumes and
`basic-kickoff-check` compares the delivery against. It is tool-agnostic: it assumes no issue tracker and no
wiki. The story and its acceptance criteria come from whatever the developer provides (pasted text, a file, a
URL); the documentation comes from the repo or a path the developer names; the delta comes from git.

## When to use

Invoke at the start of a story, before any tests are written. If the kickoff notes already exist and the story
has not changed, update them rather than starting over.

## Inputs — ask for anything missing

1. **Story + acceptance criteria.** Pasted text, a file path, or a URL the developer points at. Never assume a
   tracker; never fetch a private system without being pointed at it. Quote the criteria verbatim and record
   their source.
2. **Documentation.** Repo paths the developer names (README, `docs/`, specs, ADRs, a design note), or
   documentation you discover and cite. If the team keeps product notes somewhere, ask where — do not guess.
3. **The delta.** Run `git diff <base>...HEAD --stat` and `git log <base>..HEAD --oneline` to see what changed
   (`base` = `main`/`master`, or the developer's stated base). Read the changed code to build a mental model.
   If there is no branch or work yet, plan from the story and docs alone and say so.

## Process

1. **Gather.** Collect the three inputs above. Quote the acceptance criteria verbatim with their source.
2. **Build the mental model.** Read the changed code. Note the surfaces touched (HTTP routes, UI components,
   CLI, data/store, AI prompts/skills, integrations) and the risk areas (auth, money, PII, migrations,
   third-party calls, concurrency).
3. **Apply the QA guidelines.** Load the tier guidelines (`docs/wiki/qa/*.md`, or the `qa-*` skills). For each
   of the twelve tiers — unit, functional, integration, contract, e2e, component, visual-regression, mutation,
   accessibility, performance, security, ai-skill — decide whether it applies and, if so, what it must cover.
   Cite the keyed rules behind each requirement (e.g. `functional-04`, `security-02`) so the plan is auditable.
   Read the linked guideline file only when you need detail beyond the template's table; never fetch
   guidelines from an external wiki or tracker — the airlie tiers live in `docs/wiki/qa/`. There is no
   separate backend-acceptance or mobile/detox tier in this repo: a service behaviour is functional (through
   the real entry point), a UI behaviour is component or e2e.
4. **Place the tests.** Map every planned case to the airlie layout below; discover the neighbouring files
   first and match their naming. "Everything in the correct location" is part of the deliverable.

   | Tier | Location | Runner |
   |------|----------|--------|
   | unit | `tests/unit/test_*.py` | `task test:unit` (CI budget: `AIRLIE_TEST_BUDGET_MS=1000`) |
   | functional | `tests/functional/test_*.py` | `task test:functional` |
   | contract | `tests/contract/test_*.py` | `task test:contract` |
   | integration | `tests/integration/test_*.py` | `task test:integration` — justify per `integration-01` |
   | e2e | `tests/e2e/test_*.py` (pytest-playwright, Chromium) | `task test:e2e` — critical journeys only, per `e2e-01` |
   | component | `web/src/**/*.test.ts` (vitest, colocated with the component) | `task web:gate` |
   | visual-regression | no dedicated runner — e2e evidence/screenshots only; do not invent one | `task test:e2e` |
   | mutation | enrolment via `task mutate:changed` / `task mutate:local` | `task mutate:changed` |
   | ai-skill | `evals/**` | the eval harness the story names |
   | accessibility, performance, security | the layer they verify (component/e2e, unit/functional) | as above |
5. **Find the gaps.** Note what existing tests already cover and what is missing, so the plan adds rather than
   duplicates.
6. **Write the notes.** Default location is `qa/kickoff-notes/<story-slug>.md` (create the directory if
   needed). Accept an explicit path the developer gives, or print the notes if they prefer not to commit them.

## Kickoff notes template

Write the notes in this shape, filling every section. Delete guideline/skill rows and per-tier subsections
for tiers not recommended for this story; never leave a placeholder, a `[…]` bracket, or a tier you have
not decided on. Gherkin is a planning aid only — this repo has no `.feature` runner, so each scenario
becomes a pytest or vitest case at the mapped location.

```markdown
# QA kickoff notes — <story slug>

_Date: <date> · Base: <base ref> · Branch: <branch> · Story source: <where the AC came from, verbatim source>_

## Linked materials
- **Project context**: <specs/requirements; standards are cited in the table below, not fetched>
- **Acceptance criteria**: <quoted verbatim, each with its source — never paraphrased or invented>
- **Designs**: <links and design context — screens/states to cover in automation; "none" if backend-only>
- **Repo / existing tests**: <repo path; files found and what they already cover>

## Testing context
- **Done criteria**: the AGENTS.md gate, in order from the repo root — `uv sync --frozen` ·
  `uv run ruff check .` · `uv run ruff format --check .` · `uv run mypy` ·
  `AIRLIE_TEST_BUDGET_MS=1000 uv run pytest -q -n auto --maxprocesses 8` · `task web:gate`;
  plus `task test:quarantine` if any test is quarantined. Name the layer stages the story needs
  (`task test:unit|functional|contract|integration|e2e`) — the default pytest run excludes `live`/`e2e`.
- **Layers**: <recommended tiers from the table below, mapped to `tests/<layer>/` / `web/src/**/*.test.ts`>
- **Mocking**: <dependency strategy — functional: real entry point, external deps doubled; unit: fakes at
  architectural seams; e2e: no in-stack mocking, per `e2e-02`>

## Guidelines & skills (by test type)

| Test type | airlie guideline | Skill (this repo) |
|-----------|------------------|-------------------|
| Unit | `docs/wiki/qa/unit.md` | **create-unit-tests** |
| Functional | `docs/wiki/qa/functional.md` | **create-functional-tests** |
| Contract | `docs/wiki/qa/contract.md` | **create-contract-tests** |
| Integration | `docs/wiki/qa/integration.md` | **create-integration-tests** |
| E2E | `docs/wiki/qa/e2e.md` | **create-e2e-tests** |
| Component | `docs/wiki/qa/component.md` | **create-component-tests** |
| Visual regression | `docs/wiki/qa/visual-regression.md` | **create-visual-regression-tests** |
| Mutation | `docs/wiki/qa/mutation.md` | **create-mutation-tests** |
| AI skill / prompt | `docs/wiki/qa/ai-skill.md` | **create-ai-skill-tests** |
| Accessibility | `docs/wiki/qa/accessibility.md` | **create-accessibility-tests** |
| Performance | `docs/wiki/qa/performance.md` | **create-performance-tests** |
| Security | `docs/wiki/qa/security.md` | **create-security-tests** |
| Pre-push alignment | `docs/wiki/qa/basic-kickoff-check.md` | **basic-kickoff-check** |

Cite a keyed rule (e.g. `functional-04`, `security-02`) wherever a specific rule drives a recommendation.

## Test cases (Gherkin)

    Feature: <feature>
      @AC-1
      Scenario: <behaviour>
        Given <state>
        When <action>
        Then <observable outcome>

- **Maps to test layers**: <one line per layer — which scenarios become which test files>

## Test plan

### <tier> — applies
- Guideline / skill: <`docs/wiki/qa/<tier>.md` / **create-<tier>-tests**>
- Required cases: <happy path, edge, error, auth, …>
- File locations: <concrete test file paths>
- Existing coverage: <what is already tested>
- Gaps: <what is missing and must be added>
- Rules: <keyed rule citations, e.g. functional-04, security-02>

<one subsection per applicable tier, in the order above>

## Test coverage matrix

| AC # | Existing coverage | Needed (new or update) | Test type & location |
|------|-------------------|------------------------|----------------------|
| 1 | <file — what it covers, or "None"> | <scenario `@AC-1`> | <tier> — <concrete path> |

- **CI done when**: <matrix rows green in the gate above; manual exceptions executed once before merge, if any>

## Automated testing
- **Test types**: <one line, with guideline + skill per type>
- **New / updated files**: <specific paths — not generic patterns>
- **Pipeline**: <gate and layer stages to run, e.g. `AIRLIE_TEST_BUDGET_MS=1000 uv run pytest …`, `task test:e2e`, `task web:gate`>
- **Unit budget**: new unit tests under the 1000 ms CI budget, or quarantined in `tests/unit/quarantine.toml`
  with a `slow:` / `flaky:` / `clock:` reason — never silently slow.
- **Out of scope**: <e.g. "Integration — not high enough risk for this story">

## Manual tests (exceptions only)

<Omit this section if everything is automated.>

### <Test name> (AC #N)
- **Preconditions**: …
- **Steps**: 1. … 2. …
- **Expected result**: …

## Pitfalls / risks
- <2–5 story-specific bullets>
```

## Delta summary & mental model

Before writing the notes, record in your working notes (not necessarily in the file): the base ref, files
changed, and behaviours introduced or changed from the git delta, and the mental model — surfaces touched
(HTTP routes, UI components, CLI, data/store, prompts/skills, integrations) and risk areas (auth, PII,
migrations, third-party calls, concurrency). Fold the risk areas into **Testing context** and **Pitfalls /
risks**; fold the delta into **Repo / existing tests**.

## Report

State the path written (or that the notes were printed) and give a one-paragraph summary: the surfaces touched,
the tiers that apply, the largest gap, and anything the developer must decide before tests are written.

## Rules

- Never invent acceptance criteria. If the story is ambiguous, ask — do not plan against a guess.
- Never assume a tracker, wiki or any specific tool. Take inputs from what the developer provides.
- Airlie only: cite `docs/wiki/qa/` guidelines and the `create-*-tests` skills above — never ProdEng,
  Confluence, Detox, or a separate acceptance tier (backend acceptance is functional, UI is component/e2e),
  and never a `.feature` runner this repo does not have.
- Cite keyed rules for every requirement; an uncited requirement is an opinion, not a plan.
- The plan is a starting point, not a contract: it is refined as the code and the story become clear.