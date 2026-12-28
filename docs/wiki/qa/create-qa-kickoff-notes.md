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
   Cite the keyed rules behind each requirement so the plan is auditable.
4. **Place the tests.** Discover the repo's existing test layout and each tier's naming convention (e.g.
   `tests/<layer>/`, `*.functional.test.*`, `*.component.test.*`). Map every planned case to a concrete file
   path. "Everything in the correct location" is part of the deliverable.
5. **Find the gaps.** Note what existing tests already cover and what is missing, so the plan adds rather than
   duplicates.
6. **Write the notes.** Default location is `qa/kickoff-notes/<story-slug>.md` (create the directory if
   needed). Accept an explicit path the developer gives, or print the notes if they prefer not to commit them.

## Kickoff notes template

```markdown
# QA kickoff notes — <story slug>

_Date: <date> · Base: <base ref> · Branch: <branch> · Story source: <where the AC came from>_

## Story & acceptance criteria
<the criteria, quoted verbatim, each with its source>

## Delta summary
<base ref, files changed, behaviours introduced or changed — from the git delta>

## Mental model & risk areas
<what the change actually does; surfaces touched; risk areas and why they matter>

## Test plan
<one subsection per tier that applies; omit tiers that do not, with a one-line reason>

### <tier> — applies / not
- Required cases: <happy path, edge, error, auth, …>
- File locations: <concrete test file paths>
- Existing coverage: <what is already tested>
- Gaps: <what is missing and must be added>
- Rules: <keyed rule citations, e.g. functional-04, security-02>

## Explicitly not tested
<what is out of scope for this story and why — e.g. covered at a lower tier, no behaviour change>

## Coverage checklist
<the per-tier quick-reference items that apply to this story>
```

## Report

State the path written (or that the notes were printed) and give a one-paragraph summary: the surfaces touched,
the tiers that apply, the largest gap, and anything the developer must decide before tests are written.

## Rules

- Never invent acceptance criteria. If the story is ambiguous, ask — do not plan against a guess.
- Never assume a tracker, wiki or any specific tool. Take inputs from what the developer provides.
- Cite keyed rules for every requirement; an uncited requirement is an opinion, not a plan.
- The plan is a starting point, not a contract: it is refined as the code and the story become clear.