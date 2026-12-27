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

vendors: Qwen, NemoChonk, Muse
#   Qwen      -> Qwen4-*, Qwen3.8-*, Qwen3-*
#   NemoChonk -> NemoChonk-*
#   Muse      -> Muse-*

feature, refactoring: inherit-parent
bug-fix: Qwen3.8-Flash-Next-oQ3h-mtp
perf-issue: Qwen3.8-Flash-Next-oQ3h-mtp
hillclimb: Qwen3.8-Flash-Next-oQ3h-mtp
judgment and prose: NemoChonk-Nano-95B-A7B-Preview-oQ4e-mtp
swarm workers: Qwen3-4B-Instruct-2507-4bit
arena runners: Qwen4-35B-A3B-oQ4e-mtp, Muse-Glimmer-1.5-30B-oQ4e, NemoChonk-Nano-95B-A7B-Preview-oQ4e-mtp
arena cross-judge pool: NemoChonk-Nano-95B-A7B-Preview-oQ4e-mtp, Muse-Glimmer-1.5-30B-oQ4e
interrogate reviewers: Qwen3.8-Flash-Next-oQ3h-mtp, NemoChonk-Nano-95B-A7B-Preview-oQ4e-mtp, Muse-Glimmer-1.5-30B-oQ4e

## How Airlie runs these lines

The chat thread already has a model. `inherit-parent` and `auto` mean that model.
The `task` tool exists in plain chats too, and its `model` argument runs the task on any model the server allows — that is how a line named here is honoured. When the model named here is not one the server allows, run the role and say which model actually answered.
On a plain chat the subagent has no tools and only answers; the work still happens, just without a VM.

`Huihui-Qwen4-35B-A3B-abliterated-oQ3e-mtp` is for low-refusal chat only. Do not assign it to a Studio Stack role.
