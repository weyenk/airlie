---
name: studio-models
description: Studio Stack per-role model choices for this Airlie install. Read this before Studio Stack picks a model or starts a subagent.
disable-model-invocation: true
user-invocable: false
---

# Studio Stack model configuration. One line per role. Delete a line to fall back to the skill default.
# `inherit-parent` or `auto`: the role runs on the parent chat model.
# defaults: 3
# budget: daily=Qwen4-35B-A3B-oQ4e-mtp (thinking high); hard=Qwen3.8-Flash-Next-oQ3h-mtp (thinking xhigh).
# Reasoning effort lives on the Airlie role, not on a single skill call.

vendors: Qwen, NemoChonk, Inkling
#   Qwen      -> Qwen4-*, Qwen3.8-*, Qwen3-*
#   NemoChonk -> NemoChonk-*
#   Inkling   -> Inkling-*

feature, refactoring: inherit-parent
bug-fix: Qwen3.8-Flash-Next-oQ3h-mtp
perf-issue: Qwen3.8-Flash-Next-oQ3h-mtp
hillclimb: Qwen3.8-Flash-Next-oQ3h-mtp
judgment and prose: NemoChonk-Nano-95B-A7B-Preview-oQ4e-mtp
swarm workers: Qwen3-4B-Instruct-2507-4bit
arena runners: Qwen4-35B-A3B-oQ4e-mtp, Inkling-2-Mini-oQ3h-mtp, NemoChonk-Nano-95B-A7B-Preview-oQ4e-mtp
arena cross-judge pool: NemoChonk-Nano-95B-A7B-Preview-oQ4e-mtp, Inkling-2-Mini-oQ3h-mtp
interrogate reviewers: Qwen3.8-Flash-Next-oQ3h-mtp, NemoChonk-Nano-95B-A7B-Preview-oQ4e-mtp, Inkling-2-Mini-oQ3h-mtp

## How Airlie runs these lines

The chat thread already has a model. `inherit-parent` and `auto` mean that model.
A repository chat's `task` tool picks an Airlie role (`architect`, `reviewer`, `product`, `security`), not a free model id. When the task tool cannot select the model named here, run that role and say which model actually answered.
A plain chat has no `task` tool. Do the work inline on the chat model.

`Huihui-Qwen4-35B-A3B-abliterated-oQ3e-mtp` is for low-refusal chat only. Do not assign it to a Studio Stack role.
