import pathlib
import textwrap

p = pathlib.Path(".worktrees/deployment-updates/docs/updates-plan.md")
L = p.read_text(
for s in textwrap.wrap(L[n], 74) or [""]:
    print(n + 1, "|", s)
