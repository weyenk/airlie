# QA skill library

The QA guidelines and workflow skills the `architect` role loads (`config/roles.yaml` → `skills: docs/wiki/qa`)
and the studio router folds into a subtask's brief. One file per skill; the `summary:` frontmatter line is what
the router sees (stage B), the body is the guideline or workflow the role follows.

Two kinds of file live here:

- **Tier guidelines** (12) — the testing standard for one layer or test type: `unit`, `functional`,
  `integration`, `contract`, `e2e`, `component`, `visual-regression`, `mutation`, `ai-skill`, `accessibility`,
  `performance`, `security`. Each carries a link-based table of contents, a **Keyed rules** index, and a
  `version:` plus changelog.
- **Workflow skills** (14) — the QA process itself: `create-qa-kickoff-notes` (the test plan), twelve
  `create-<tier>-tests` writers, and `basic-kickoff-check` (the alignment check with pushback and escalation).
  They are tool-agnostic: no issue tracker or wiki is assumed.

## Standards

Every skill here is authored to the Agent Skills specification and best practices —
[agentskills.io/specification](https://agentskills.io/specification) and
[agentskills.io/skill-creation/best-practices](https://agentskills.io/skill-creation/best-practices) — which
are this repo's standard for skill authoring unless a file states otherwise. In practice: every file carries a
valid `name` and `description` (what it does and when to reach for it), bodies stay under 500 lines with the
detail loaded progressively through explicit pointers rather than inline, instructions give defaults and
procedures instead of menus and declarations, and each guideline's gotchas are its keyed rules.

Deliberate deviations, stated here so they are not "fixed" away:

- **Flat files, not `<name>/SKILL.md` directories.** airlie's `load_skills` globs `*.md` in this directory;
  the Qwen Code mirrors below are the deployed skill directories, and each file's `name` matches its mirror's.
- **`summary:` is an airlie key, not a spec field.** The studio router reads `summary:` (stage B); the spec
  knows only `name`/`description`. The `version:` + `## Changelog` discipline is this library's own.
- **The nine vendored tiers keep their ai-mode text.** They are portable reference documents with their
  provenance recorded below; only frontmatter, links and changelog entries have been touched here. The three
  2026-12-28 tiers and the workflow skills are authored to the best practices from the start.

## Keyed rules

Every guideline has a **Keyed rules** table near the top. Each rule has a stable key (`unit-01`,
`functional-04`, `accessibility-02`, …) and a one-line statement; the row names the section that elaborates it.
Keys are never reused and never renumbered — a new rule takes the next free number, a retired rule keeps its key
marked *(deprecated)*. `basic-kickoff-check` and the `create-*-tests` skills cite these keys, so every
requirement and every finding is auditable back to the standard.

## Versioning

Each guideline carries a semver `version:` in its frontmatter and a `## Changelog` at the end. Adding rules is a
minor bump; rewording is a patch; removing or renumbering a key is a major bump. The nine original tiers are
v1.1.1 (keyed-rule index added 2026-12-28 over the vendored v1.0.0, then the agentskills.io frontmatter and
link pass); `accessibility`, `performance` and `security` are v1.0.1 (authored 2026-12-28, same-day
frontmatter pass).

## Provenance

- The nine original tiers (`unit` … `ai-skill`) were vendored from ai-mode on 2026-10-13.
- `accessibility`, `performance` and `security` were authored 2026-12-28, backed by verified standards and
  literature — WCAG 2.2 / WAI-ARIA 1.2 (Kalbag, Pickering, axe-core); Grigorik, Souders and the web.dev Core
  Web Vitals; OWASP WSTG / ASVS, Stuttard & Pinto, Shostack and Anderson.
- The workflow skills were authored 2026-12-28.

## Qwen Code mirrors

The same content is installed as Qwen Code skills so the flow works outside airlie too. Every mirror is a byte
copy of its source file here — the sources carry the `name`/`description` the mirrors need:

- Tier guidelines → `~/.qwen/skills/qa-<tier>/SKILL.md`
- Workflow skills → `~/.qwen/skills/<name>/SKILL.md`

Regeneration is a copy (`cp docs/wiki/qa/<file>.md ~/.qwen/skills/<mirror-dir>/SKILL.md`). When a file changes
here, regenerate its mirror and `diff` it so the two cannot drift.