---
name: setup-studio
description: Configure which models Studio Stack uses per role. Detects the models Airlie serves and writes the studio-models skill. Use for /setup-studio, "configure Studio Stack models", or changing Studio Stack's model choices.
---

# Setup Studio Stack

Write the `studio-models` skill. Its body carries Studio Stack's per-role model choices.

## Steps

### 1. Detect available models

Use the model ids Airlie already serves for this chat: the thread model, the chat role's model, and the other role models in the running config. Never write a slug you have not confirmed is available. The aliases `inherit-parent` and `auto` are always valid.

### 2. Load current state

Load the `studio-models` skill. Treat its `# budget` line and role values as the current choices. A line whose role is not in step 5 is retired. Drop it.

### 3. Confirm the roles

Show every role with its value. Ask whether to accept as-is or change specific roles, offering the detected ids plus `inherit-parent` and `auto`.

Airlie's `task` tool picks a role, not a free model id. A role line names the model that role should use when the chat can choose one. When the chat cannot choose a model, say so and run the role on the chat model.

Panel roles (`arena runners`, `interrogate reviewers`, `arena cross-judge pool`) are advisory. Say that when showing them.

### 4. Validate

Every real id written must be one detected in step 1. `auto` and `inherit-parent` always pass. If a chosen id is not available, stop and ask again.

### 5. Write the rule

In a repository chat, write `skills/studio-stack/skills/studio-models/SKILL.md`. Keep `name: studio-models`, a `description`, `disable-model-invocation: true`, the `# defaults: 3` line, a `# budget` line, and one line per role. Overwrite the whole file so re-runs stay idempotent. In a plain chat, show the file and say a repository chat has to write it.

Shape:

```
---
name: studio-models
description: Studio Stack per-role model choices.
disable-model-invocation: true
---

# Studio Stack model configuration. One line per role. Delete a line to fall back to the skill default.
# `inherit-parent` or `auto`: the role runs on the parent chat model.
# defaults: 3
# budget: daily
vendors: <group1>, <group2>
feature, refactoring: inherit-parent
bug-fix: inherit-parent
perf-issue: inherit-parent
hillclimb: inherit-parent
judgment and prose: inherit-parent
arena runners: auto
arena cross-judge pool: auto
swarm workers: inherit-parent
interrogate reviewers: auto
```

### 6. Confirm

Tell the user the skill was written and that a new chat loads it. Re-running this skill updates it.

### 7. Offer a verification skill (optional)

If the project has no `verify-*` skill and no existing harness, offer once to generate one with `create-verification-skill`.

### 8. Offer a formal verification skill (optional)

If the project has no formal verification skill, offer once to generate one with `create-formal-verification-skill`.
