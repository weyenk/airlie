---
name: deslop
description: "Remove AI-generated code slop and clean up code style before commit. Use when studio-mode says before commit → deslop, or when asked to /deslop a branch diff."
---

# Remove AI code slop

Ported from an upstream kit `deslop` for this Studio Stack install. Check the diff against the default base branch (`main` / `master` / repo trunk) and remove AI-generated slop introduced in the branch.

## Focus Areas

- Extra comments that are unnecessary or inconsistent with local style
- Defensive checks or try/catch blocks that are abnormal for trusted code paths
- Casts to `any` used only to bypass type issues
- Deeply nested code that should be simplified with early returns
- Other patterns inconsistent with the file and surrounding codebase

## Guardrails

- Keep behavior unchanged unless fixing a clear bug.
- Prefer minimal, focused edits over broad rewrites.
- Keep the final summary concise (1-3 sentences).

After deslop, studio-mode still runs **no-comments** before review. Use **unslop** for prose, not for code.
