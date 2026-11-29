"""Report dead modules and defs the symbol scanner cannot see, graded by how far nothing reaches them.

Two passes, ordered, because the first decides the second. A module nobody imports is the reason its
defs look fine: every name inside it is used by its own file, so a symbol scan reports nothing while
the whole file is unreachable. Pass 1 finds those files; pass 2 scans the defs in files that survived it.

Both passes are conservative — a file or name stays alive if anything suggests a use:
  - pass 1 reads import statements: absolute and relative ones, and importlib.import_module("..."), whose
    target only exists as a string. `src/` + `scripts/` and `tests/` are parsed as AST; configs and
    hub/web/ops are matched as import-shaped text. A docstring that merely *discusses* a module is printed
    beside the verdict as context, never counted as an importer;
  - pass 2 keeps a def alive for any mention outside its own file — a Name, attribute, keyword, or a word
    inside a string, which is what keeps FastAPI/Typer/MCP dispatch and shell strings honest — plus any
    non-definition use inside its own file, any decorator, and any mention under tests/, scripts/,
    config/, hub/, web/, ops/, or in Taskfile.yml.

Pass 1 grades its verdict rather than collapsing it. A module only its own test imports gets its own list,
with the tests named: a suite exercising a file is real, and it is not the same claim as "the app can reach
it". Five files are in that state today, and both collapse rules are wrong often enough to need the
distinction on screen — "a test counts" hides a feature that was never wired up, "a test does not count"
deletes code a green suite still covers. `tests/unit/data/**` is excluded from every pool: those recorded
story states hold briefs that quote whole source files, so they import and mention everything while
proving nothing. The exclusion names that path and no other, so a directory merely called `data` elsewhere
stays in the pools.

Exit code is 0 with no findings and 1 with any, from either pass. `task lint:dead` runs this plain, so
the non-zero exit fails the task the same way skylos' `--strict` does. 2 means the script's own self-check
failed, which is a bug in the scan rather than dead code in the tree.
"""

from __future__ import annotations

import ast
import re
import sys
from collections import defaultdict
from pathlib import Path

SRC = Path("src/airlie")
SOURCES = sorted(SRC.rglob("*.py"))
DISPATCH_HINT = re.compile(
    r"\b(fastapi|typer|mcp|\broutes?\b|endpoints?\b|cli\b|webhook|middleware|tool\b)\b", re.I
)

# Prose importer pools, matched as import-shaped text. `tests/` and `scripts/` are deliberately absent:
# they are parsed as AST instead, because a fixture that quotes a whole story brief contains lines like
# `from airlie.story.address import parse_address` inside a string, and a regex would credit that fixture
# with importing the module. (Tests read tests/unit/data/**/state.json into strings, and those briefs name
# and import modules they were only ever *describing*.) Configs and hub/web have no such quoting, so text is
# honest there.
_CODE_PATTERNS = (
    "config/**/*.yaml",
    "hub/**/*.ts",
    "web/src/**/*.ts",
    "web/src/**/*.vue",
    "ops/**/*",
)
_PROSE_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".ts", ".vue", ".toml", ".sh", ".json"}

# How many mentioning files to print per orphan — enough to show *why* a grep lies, not a dump.
_MAX_MENTIONS = 6

# Directories whose files quote whole briefs and task transcripts, so they name every module in the tree
# without importing any of it. They are context-free noise in the "also names it" list. The recorded story
# states are the whole reason this exists, and they are spelled as the path they actually are: a bare "data"
# would skip any directory of that name anywhere, which is a rule nothing here can justify.
_SKIP_MENTION_PARTS = ("tests/unit/data", ".superpowers", "vendor", "node_modules")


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


def import_spellings(path: Path, tree: ast.AST) -> set[str]:
    """Every module this file could import, spelled either as a dotted name or as a src-rooted path.

    Covers `import a.b.c`, `from a.b import c` (both `a.b` and `a.b.c` — c may be a submodule), the
    relative forms (`from . import x`, `from .sub import x`, resolved against this file's package), and
    `importlib.import_module("a.b.c")`. Alias spellings count too: `from .store import X as S` still
    names `.store`.
    """
    out: set[str] = set()

    def add_dotted(*names: str) -> None:
        out.update(n for n in names if n)

    def add_paths(*paths: Path) -> None:
        # Spelled from the package root down (`airlie.chat.pins` for src/airlie/chat/pins.py; src/ is
        # layout, not a package), so a relative import can only vouch for the file it resolves to. Spelling
        # it as a bare name would let every same-named module vouch for every other one.
        for p in paths:
            parts = list(p.parts)
            if parts and parts[0] == "src":
                parts = parts[1:]
            if p.suffix == ".py":
                parts[-1] = p.stem
            add_dotted(".".join(parts))

    pkg = path.parent  # this file's package directory, for level > 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add_dotted(alias.name)
        elif isinstance(node, ast.ImportFrom):
            home = pkg
            for _ in range(node.level - 1):
                home = home.parent
            if node.level:
                for alias in node.names:
                    # `from . import x`: x is either a sibling module or a subpackage.
                    add_paths(home / f"{alias.name}.py", home / alias.name)
                if node.module:
                    add_paths(home / node.module.replace(".", "/"))
            else:
                assert node.module is not None
                add_dotted(node.module)
                # `from a.b import c`: c may be a submodule of a.b.
                for alias in node.names:
                    add_dotted(f"{node.module}.{alias.name}")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in {"import_module", "load_module"}:
                first = node.args[0] if node.args else None
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    add_dotted(first.value)
    return out


def reaches(spelled: set[str], target: Path) -> bool:
    """Would these import spellings reach `target`?

    Spelling and target are both written from the package root down — `airlie.chat.pins` for
    src/airlie/chat/pins.py (`src/` is a layout directory, not a package, so it appears in no spelling;
    targets carry it only because rglob starts above it). A spelling reaches the target when it is the
    target's whole path, or a path *inside* it, which is how `from airlie.chat import pins` reaches
    chat/pins.py: import_spellings() already spells that leaf in full, so nothing here has to guess.

    Only whole paths count, and that is the point. Matching a bare last segment instead lets any same-named
    module vouch for any other: `from email.policy import ...` in a vendored tree made router/policy.py look
    imported, and `from networkx.algorithms import flow` did the same for six serve/flow_* files — 29 live
    modules reported as orphans.
    """
    parts = target.with_suffix("").parts[1:]
    if target.name == "__init__.py":
        parts = parts[:-1]
    dotted = ".".join(parts)
    return any(name == dotted or name.startswith(f"{dotted}.") for name in spelled)


# `from`/`import` lines and dynamic-import strings in the prose pools (configs, hub, web, ops, Taskfile).
# Only honest where nothing quotes source code: tests and scripts are parsed instead, see _CODE_PATTERNS.
_OUTSIDE_IMPORT = re.compile(r"(?:from|import)\s+([\w.]+)|import_module\(\s*[\"']([\w.]+)")


def text_import_spellings(text: str) -> set[str]:
    return {a or b for a, b in _OUTSIDE_IMPORT.findall(text)}


def mentioning_files(target: Path) -> list[str]:
    """Files that name this module's bare or dotted path anywhere, including prose. Context only: a
    docstring that discusses a module is not an importer, which is the mistake pass 1 exists to catch.
    Excludes the SDD working directory and test fixture state, which quote whole briefs and would otherwise
    bury the real mentions."""
    patterns = (rf"\b{re.escape(target.stem)}\b", rf"\b{re.escape('.'.join(target.with_suffix('').parts))}\b")
    hit = []
    for other in Path(".").rglob("*"):
        if not other.is_file() or other == target or ".git/" in other.as_posix():
            continue
        if other.suffix not in _PROSE_SUFFIXES:
            continue
        if _SKIP_MENTION_PARTS and any(s in other.as_posix() for s in _SKIP_MENTION_PARTS):
            continue
        if any(re.search(pat, other.read_text(encoding="utf-8", errors="replace")) for pat in patterns):
            hit.append(other.as_posix())
    return sorted(hit)[:_MAX_MENTIONS]


def _parsed(path: Path) -> ast.AST | None:
    """Parse a pool file, skipping one that does not parse. A scratch or generated file with a syntax
    error is not evidence about anyone's imports, and must not stop the scan."""
    try:
        return ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:
        return None


def _src_tree(path: Path) -> ast.AST | None:
    """`_parsed` for a file pass 1 scans as product source, remembered for the reader below. A source file
    that will not parse must not take the scan down with a traceback — that reads as dead code and is really
    the scanner dying — but it is no evidence about anyone's imports either, so it is not credited as an
    importer and it is not graded for defs. It stays in the pools as text, so it is still a file that exists
    and can be reported as an orphan on its own. Said out loud because the run is blind to its imports."""
    tree = _parsed(path)
    if tree is None:
        unparsed.append(path)
    return tree


unparsed: list[Path] = []
trees = {p: t for p in SOURCES if (t := _src_tree(p)) is not None}
texts = {p: p.read_text(encoding="utf-8", errors="replace") for p in SOURCES}

# Prose pool: configs, hub, web, ops, Taskfile. Matched as import-shaped text.
_prod_pool = "\n".join(
    texts.get(p) or p.read_text(encoding="utf-8", errors="replace")
    for pat in _CODE_PATTERNS
    for p in Path(".").glob(pat)
    if p.is_file()
) + Path("Taskfile.yml").read_text(encoding="utf-8")
_prod_spellings = text_import_spellings(_prod_pool)

# Parsed importer pools, graded: src + scripts is the product, tests is only a suite.
_product_files: dict[Path, ast.AST] = dict(trees)
for _p in Path("scripts").rglob("*.py"):
    if (_tree := _parsed(_p)) is not None:
        _product_files[_p] = _tree
product_spellings = {p: import_spellings(p, t) for p, t in _product_files.items()}

test_files: dict[Path, ast.AST] = {}
for _p in Path("tests").rglob("*.py"):
    if "data/" in _p.as_posix():
        continue
    if (_tree := _parsed(_p)) is not None:
        test_files[_p] = _tree
test_spellings = {p: import_spellings(p, t) for p, t in test_files.items()}

# Pass 2's mention pool: everything outside src again, as text. tests/unit/data/** is excluded — those are
# recorded story states whose briefs quote whole source files, so they mention every name in the tree.
_suite_text = "\n".join(
    texts.get(p) or p.read_text(encoding="utf-8", errors="replace")
    for p in list(Path("tests").rglob("*.py")) + list(Path("scripts").rglob("*.py"))
    if p.is_file() and "data/" not in p.as_posix()
)

# Pass 1 — modules nothing in the product reaches, in two grades. A test-only importer is reported, not
# silenced: `tests/` importing a module proves a suite exercises it, which is not the same claim as "the
# running app can reach it". That distinction is the whole decision in front of a reader, and an
# all-or-nothing rule hides it in whichever direction it leans.
orphans: list[Path] = []
test_only: list[tuple[Path, list[Path]]] = []
for path in SOURCES:
    if path.name == "__init__.py":
        continue
    if any(reaches(s, path) for p, s in product_spellings.items() if p != path):
        continue
    if reaches(_prod_spellings, path):
        continue
    hits = [p for p, s in test_spellings.items() if reaches(s, path)]
    if hits:
        test_only.append((path, hits))
    else:
        orphans.append(path)

_test_only_paths = {p for p, _ in test_only}

# Pass 2 — unreferenced top-level defs. Defs inside a module pass 1 already reported are skipped: counting
# them again would double-rate the same dead code and bury the file-level verdict under its own contents.
candidates: list[tuple[Path, int, str, str]] = []
for path in SOURCES:
    if path in orphans or path in _test_only_paths:
        continue
    if (tree := trees.get(path)) is None:
        continue  # its own defs cannot be graded without its AST; `_src_tree` already said so
    if DISPATCH_HINT.search(ast.get_docstring(tree) or ""):
        continue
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
        # A name any test, script, config or task file mentions is live. A bare mention is enough here — a
        # def only a shell string or a Taskfile names must survive — which is why this stays text rather
        # than becoming the import graph that pass 1 needs.
        if re.search(rf"\b{re.escape(name)}\b", _prod_pool + _suite_text):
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

print(
    f"{len(orphans)} modules in src/airlie nothing reaches"
    f"{' — no import in src/, scripts, tests, hub, web, configs or Taskfile.yml' if orphans else ' (none)'}\n"
)
for p in unparsed:
    print(f"   source did not parse, so its imports were not read this run: {p}")
for p in orphans:
    print(f"   {len(texts[p].splitlines()):4d}  {p}")
    for m in mentioning_files(p):
        print(f"          also names it: {m}")

print(
    f"\n{len(test_only)} modules only their tests import — a suite exercises them, the product does not"
    f"{' (listed; delete or wire up, they are not reachable from `airlie`)' if test_only else ' (none)'}\n"
)
for p, hits in test_only:
    print(f"   {len(texts[p].splitlines()):4d}  {p}")
    for t in hits[:_MAX_MENTIONS]:
        print(f"          exercised by: {t}")

print(f"\n{len(candidates)} unreferenced top-level defs in {len(by_file)} files (orphans excluded)\n")
for f in sorted(by_file, key=lambda k: -len(by_file[k])):
    print(f"{len(by_file[f]):3d}  {f}")
    print(f"      {', '.join(by_file[f])}")

# Self-check on the matcher. Both mistakes this pass can make are silent and point opposite ways: a rule
# too loose reports nothing dead (the first run did exactly that, and read as a clean tree), a rule too
# strict calls live modules orphans (the second reported 29 of them). Only fixtures can tell the two apart,
# so they cover both directions — including the two real spellings in this repo that any shortcut gets
# wrong, `email.policy` and `networkx.algorithms.flow`.
#
# A fixture whose target no longer exists cannot fail: `reaches` is about spellings, not files, so an absent
# path matches no spelling and every `want True` case there passes for nothing while the `want False` ones
# judge a module that is gone. asking.py, this block's old subject, was deleted by `29313f01` and left six
# such fixtures behind — green, and blind. So the targets are checked before the fixtures are trusted, and a
# vacuous control is treated as worse than none.
pins = SRC / "chat/pins.py"
flow_parts = SRC / "serve/flow_parts.py"
_fixtures: list[tuple[set[str], Path, bool, str]] = [
    ({"airlie.chat.pins"}, pins, True, "absolute import of the module"),
    ({"airlie.chat"}, pins, False, "a bare parent package import names no leaf"),
    ({"airlie"}, pins, False, "the root package names no leaf"),
    ({"airlie.chat.pins"}, pins, True, "leaf of `from airlie.chat import pins`"),
    ({"airlie.chat.pins.get"}, pins, True, "`from airlie.chat.pins import get` also spells pins"),
    ({"airlie.workflows"}, SRC / "story/workflows.py", False, "right leaf, wrong parents"),
    ({"airlie.story.workflows.catalog"}, SRC / "story/workflows.py", True, "a child module"),
    ({"airlie.tools.confine"}, SRC / "tools/confine.py", True, "leaf of `from airlie.tools import confine`"),
    ({"airlie.tools"}, SRC / "tools/confine.py", False, "the package alone names no leaf"),
    # A package is reached by its own `__init__.py`, spelled without the file: `import airlie.update` runs
    # that file, so the package is a module like any other.
    ({"airlie.update"}, SRC / "update/__init__.py", True, "a package by its dir"),
    ({"airlie.update.store"}, SRC / "update/__init__.py", True, "a child module reaches the package too"),
    ({"email.policy"}, SRC / "router/policy.py", False, "same leaf, other package"),
    ({"networkx.algorithms.flow"}, SRC / "serve/flow.py", False, "same leaf, vendored tree"),
    # serve is split into flow.py and flow_parts.py, and each must reach its own file only.
    ({"airlie.serve.flow_parts"}, flow_parts, True, "positive control: split modules"),
    # `airlie.serve.flow` names the leaf serve/flow.py, and must not vouch for a *different* same-prefixed
    # module: this is how `from email.policy import …` stopped crediting router/policy.py.
    ({"airlie.serve.flow"}, flow_parts, False, "a sibling with the same prefix is not this module"),
]

for _target in {f[1] for f in _fixtures}:
    if not _target.exists():
        print(f"\nself-check FAILED: a fixture's target is not in the tree — {_target}")
        sys.exit(2)

for _spelled, _target, _want, _why in _fixtures:
    _got = reaches(_spelled, _target)
    if _got != _want:
        print(f"\nself-check FAILED: {_why}: {_spelled} vs {_target} -> {_got}, wanted {_want}")
        sys.exit(2)

# And the pass itself, on the same rule it applies: any module the pools cannot reach has to appear in one
# of the two lists. This is the check the old scan failed — it missed asking.py, satisfied_check.py and
# testing_conventions.py, all three deleted during this plan, every def inside them hidden by the fact that
# its own file used them.
_live: dict[Path, set[Path]] = {p: set() for p in SOURCES}
for _importer, _spellings in {**product_spellings, **test_spellings}.items():
    for _candidate in SOURCES:
        if _candidate != _importer and reaches(_spellings, _candidate):
            _live[_candidate].add(_importer)
for _t in SOURCES:
    if _t.name == "__init__.py" or _live[_t] or reaches(_prod_spellings, _t):
        continue
    if _t not in orphans and _t not in _test_only_paths:
        print(f"\nself-check FAILED: pass 1 missed a module nothing imports — {_t}")
        sys.exit(2)

sys.exit(1 if (orphans or test_only or candidates) else 0)
