"""Report top-level defs in src/airlie whose name never appears as a *use* anywhere.

Reachability rules, all conservative (a name stays alive if anything suggests a use):
  - any Name/Attribute/keyword/string mention outside its own file (keeps FastAPI/Typer
    route bodies, class-based dispatch, and import aliases alive);
  - inside its own file, any use that is not its own `def`/`class` line — a call, a type
    annotation, a decorator argument, a registry entry;
  - a mention anywhere under tests/, scripts/, config/, hub/, web/, ops/, or in Taskfile.yml
    (a def only a test or a task touches is live);
  - dunder and single-underscore-prefixed names, and anything in a file whose module
    docstring names a dispatcher (FastAPI/Typer/MCP register their entry points by object).
The remaining names are printed with their kind and line so a human can decide.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from pathlib import Path

SRC = Path("src/airlie")
SOURCES = sorted(SRC.rglob("*.py"))
DISPATCH_HINT = re.compile(
    r"\b(fastapi|typer|mcp|\broutes?\b|endpoints?\b|cli\b|webhook|middleware|tool\b)\b", re.I
)


# Which attribute carries a referenced name for each node kind. getattr is safe here only because each
# kind is checked before its accessor; a chain of if/elif arms sharing one body trips SIM114.
_NAME_ATTR: dict[type[ast.AST], str] = {
    ast.Name: "id",
    ast.Attribute: "attr",
    ast.arg: "arg",
    ast.keyword: "arg",
}


def _references(node: ast.AST, name: str, dotted: re.Pattern[str]) -> bool:
    """Does this node mention `name`? Strings count, which keeps shell strings and getattr-style
    dispatch honest about what a bare symbol scan would otherwise call dead."""
    attr = _NAME_ATTR.get(type(node))
    if attr is not None:
        found: object = getattr(node, attr)
        return found == name
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(dotted.search(node.value))


def use_offsets(tree: ast.AST, name: str) -> list[tuple[int, int]]:
    """Positions of every *use* of `name`. A def's own name is not a use, so its own
    ClassDef/FunctionDef/AsyncFunctionDef node is skipped rather than counted as a reference."""
    dotted = re.compile(rf"\b{re.escape(name)}\b")
    skipped = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    out: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.stmt, ast.expr)) or isinstance(node, skipped):
            continue
        if _references(node, name, dotted):
            out.append((node.lineno, node.col_offset))
    return out


trees = {p: ast.parse(p.read_text(encoding="utf-8")) for p in SOURCES}
texts = {p: p.read_text(encoding="utf-8") for p in SOURCES}

# Reference pool outside src: tests, tasks, hub, web, configs.
outside = "\n".join(
    p.read_text(encoding="utf-8", errors="replace")
    for pat in (
        "tests/**/*.py",
        "scripts/**/*.py",
        "config/**/*.yaml",
        "hub/**/*.ts",
        "web/src/**/*.ts",
        "web/src/**/*.vue",
        "ops/**/*",
    )
    for p in Path(".").glob(pat)
    if p.is_file()
) + Path("Taskfile.yml").read_text(encoding="utf-8")

candidates: list[tuple[Path, int, str, str]] = []
for path in SOURCES:
    tree = trees[path]
    if DISPATCH_HINT.search(ast.get_docstring(tree) or ""):
        continue
    own_text = texts[path]
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        name = node.name
        if name.startswith("_") or name == "main":
            continue
        kind = "class" if isinstance(node, ast.ClassDef) else "def"
        # A decorator keeps it live (route/task/tool registration, abstractmethod, dataclass eq).
        if node.decorator_list:
            continue
        if re.search(rf"\b{re.escape(name)}\b", outside):
            continue
        if any(re.search(rf"\b{re.escape(name)}\b", texts[p]) for p in SOURCES if p != path):
            continue
        # Own file: any use besides the definition line itself.
        def_lines = {node.lineno} | {d.lineno for d in ast.walk(node) if hasattr(d, "lineno")}
        uses = [u for u in use_offsets(tree, name) if u[0] not in def_lines]
        if uses:
            continue
        candidates.append((path, node.lineno, kind, name))

by_file: dict[Path, list[str]] = defaultdict(list)
for path, lineno, kind, name in candidates:
    by_file[path].append(f"{kind} {name}:{lineno}")

print(f"{len(candidates)} unreferenced top-level defs in {len(by_file)} files\n")
for f in sorted(by_file, key=lambda k: -len(by_file[k])):
    print(f"{len(by_file[f]):3d}  {f}")
    print(f"      {', '.join(by_file[f])}")
