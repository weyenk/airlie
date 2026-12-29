---
name: basic-kickoff-check
description: "Three-way alignment check — what the story asked for, what the QA kickoff notes planned, and what the delivery actually contains. Every finding cites a keyed rule with evidence; the developer may push back but must supply evidence; unresolved findings escalate to a QA human. Tool-agnostic."
summary: Checks story ↔ kickoff notes ↔ delivery alignment, with evidence-backed pushback and escalation.
---
# Basic Kickoff Check

A three-way alignment check: **what the story asked for** ↔ **what the kickoff notes planned** ↔ **what the
delivery actually contains**. It is built for pushback — every finding cites a keyed rule and carries evidence,
and a developer may challenge a finding, but must supply evidence to do so. Unresolved disagreements escalate
to a QA human rather than being argued forever.

## When to use

Invoke against a branch or PR once tests are written, to confirm the delivery matches the story and the plan.
Also useful mid-story to catch drift early.

## Inputs

1. **Story + acceptance criteria** — pasted text, a file path, or a URL. Never assume a tracker.
2. **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask.
3. **The delivery** — `git diff <base>...HEAD` and the PR description, or the branch/PR the developer points
   at. Read the tests that were actually added or changed.

## Process

1. **Build the three views.**
   - *Ask:* the acceptance criteria, quoted.
   - *Plan:* the kickoff notes' test plan, per tier.
   - *Delivery:* the diff — files changed, tests added/modified, behaviours introduced.
2. **Compare them.** A finding is any misalignment:
   - an acceptance criterion with no corresponding test (plan or delivery);
   - a planned test that was never written;
   - a delivered test that matches no criterion and no plan entry (scope creep, or an undocumented decision);
   - a coverage gap against the plan (a required case missing);
   - a mis-layered test (the right behaviour tested at the wrong tier);
   - a guideline rule the delivered tests violate.
3. **State each finding** with:
   - the misalignment, in one sentence;
   - the **keyed rule(s)** from `docs/wiki/qa/` (or the `qa-*` skills) that back it, **quoted verbatim**;
   - the **evidence** — `file:line`, test name, or diff hunk;
   - a **severity** — blocker / major / minor.
4. **Pushback protocol.**
   - A developer may challenge any finding. To do so they must **supply evidence** — a file, a test run, a
     spec, a screenshot, a command output. A challenge without evidence is not accepted; say so and hold the
     finding.
   - Re-argue the finding using the cited rule and the developer's new evidence. **You get two turns.**
   - If the developer's evidence resolves the finding, mark it **resolved-with-evidence** and move on.
   - If you concede, mark it **conceded** and record a skill-refinement suggestion (the rule or the check was
     wrong or unclear).
   - If disagreement persists after your second turn, emit an **escalation packet** (below). Do not keep
     arguing; do not drop the finding.
5. **Verdict.** `aligned` / `aligned-with-findings` / `not-aligned`, with the evidence trail.

## Escalation packet

When a finding is still disputed after two turns, output a plain-markdown packet a QA human can post anywhere
(no tracker assumed):

```markdown
## QA escalation — <story slug>
- **Finding:** <the misalignment, one sentence>
- **Rule cited:** <key> — "<the rule, quoted verbatim>"
- **Developer's position + evidence:** <what they claim and what they pointed to>
- **QA bot's position + evidence:** <what the check found and the evidence behind it>
- **Open question:** <the one thing a human must decide>
- **Ask:** refine this skill (file a ticket) **or** confirm the test is required (explain the rule to the developer)
```

## Report

Give the verdict, then a findings table — `finding · rule · evidence · severity · status` — then any escalation
packets in full. Keep the trail auditable: a reader should be able to see, for each finding, the rule, both
sides' evidence, and how it ended.

## Rules

- Cite a keyed rule and quote it for every finding. An uncited finding is an opinion, not a check result.
- Require evidence for pushback; never drop a finding because it was disputed without evidence.
- Two turns per finding, then escalate. Do not loop.
- Never modify code or tests during a check — this skill reports; it does not fix.
- A conceded finding is a signal to refine the skill, not a loss: record it.