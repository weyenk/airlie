---
name: setup-benny
description: Explain how Benny's triage and repro skills run in Airlie. Use when asked to install Benny or change its routing.
disable-model-invocation: true
---

# Setup Benny

Benny's triage and repro skills are in this pack as `triage-issue-reports` and `reproduce-and-fix-issues`.

Airlie has no host automation runner. Do not create automations, webhooks, or background bots. When the person asks for triage or a repro, load the matching skill and do that work in the current chat.

Keep secrets out of skill files. A repository chat may write a project routing map under `skills/benny/` when the person asks for one.
