"""Studio Stack loads beside superpowers and keeps the old brand names out of the pack."""

import re
from pathlib import Path

from airlie.chat.studio_stack import ChatLibrary, StudioStackLibrary, check_studio_stack, open_chat_library
from airlie.chat.superpowers import SuperpowersLibrary
from airlie.config import load_config

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "skills" / "studio-stack"
BRAND = re.compile(
    r"(?i:pstack|poteto|potato|lauren tan)|\bCursor\b|cursor\.com|api2\.cursor|\.cursor-plugin|Qwen Code"
)


def test_the_shipped_pack_loads_and_lists_studio_mode() -> None:
    assert check_studio_stack(PACK) is None
    library = StudioStackLibrary(PACK)
    names = {doc.name for doc in library.skills()}
    expected = {"studio-mode", "studio-help", "setup-studio", "studio-models", "principle-prove-it-works"}
    assert expected <= names
    listing = library.listing()
    assert "- setup-studio:" in listing  # no disable-model-invocation: the catalog discloses it
    assert "- studio-mode:" not in listing  # it opted out, so the catalog hides it outright
    assert library.get("studio-mode").name == "studio-mode"  # the person can still run it by name
    assert "principle-prove-it-works" not in listing  # it opted out too, so the catalog hides it as well
    assert library.get("principle-prove-it-works").name == "principle-prove-it-works"
    assert "Studio Stack is opt-in" in library.bootstrap()
    mode = library.get("studio-mode")
    assert "Studio Mode" in mode.text
    assert library.read_sibling("studio-mode", "playbooks/bug-fix.md").startswith("### Bug fix")


def test_the_shipped_pack_has_no_old_brand_marks() -> None:
    hits: list[str] = []
    for path in PACK.rglob("*"):
        if not path.is_file() or path.name == "LICENSE":
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if BRAND.search(line):
                hits.append(f"{path.relative_to(PACK)}:{n}")
    assert hits == []


def test_chat_library_serves_both_packs() -> None:
    library = ChatLibrary(
        SuperpowersLibrary(ROOT / "vendor" / "superpowers"),
        StudioStackLibrary(PACK),
    )
    names = {doc.name for doc in library.skills()}
    assert "brainstorming" in names and "studio-mode" in names
    assert library.get("studio-mode").name == "studio-mode"
    assert "## Studio Stack" in library.listing()
    assert library.bootstrap().startswith("# using-superpowers")


def test_the_repo_config_opens_studio_stack() -> None:
    cfg = load_config(ROOT / "airlie.yaml", ROOT / "no-such-local.yaml")
    assert cfg.chat.studio_stack.enabled is True
    library, error = open_chat_library(cfg)
    assert error is None and library is not None
    assert library.get("studio-mode").name == "studio-mode"
    assert library.get("brainstorming").name == "brainstorming"


def test_a_pack_with_nothing_to_disclose_adds_no_section(tmp_path: Path) -> None:
    """An empty pack must not leave a bare '## Studio Stack' heading over nothing in the prompt."""
    empty = tmp_path / "empty-pack"
    (empty / "skills").mkdir(parents=True)
    (empty / "airlie-tools.md").write_text("# mapping\n")
    library = ChatLibrary(SuperpowersLibrary(ROOT / "vendor" / "superpowers"), StudioStackLibrary(empty))
    assert library.listing().endswith(library.superpowers.listing())
    assert "## Studio Stack" not in library.listing()
    assert "# studio-stack" not in library.bootstrap()  # nor a bootstrap for skills that do not exist
    assert library.bootstrap().startswith("# using-superpowers")


def test_an_empty_studio_stack_pack_is_skipped_not_fatal(tmp_path: Path) -> None:
    """A pack with no loadable skills — no tools file either — is skipped at check time: there is nothing
    to bootstrap, and reading the tools file for it must not be fatal."""
    empty = tmp_path / "empty-pack"
    (empty / "skills").mkdir(parents=True)
    assert check_studio_stack(empty) is None


def test_an_all_hidden_superpowers_pack_adds_no_blank_lines_to_the_listing(tmp_path: Path) -> None:
    pack = tmp_path / "superpowers"
    d = pack / "skills" / "quiet"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: quiet\ndescription: Use when quiet.\ndisable-model-invocation: true\n---\nBody.\n"
    )
    library = ChatLibrary(SuperpowersLibrary(pack), StudioStackLibrary(PACK))

    assert library.listing().startswith("## Studio Stack")


def test_a_missing_studio_pack_does_not_block_superpowers(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "airlie.yaml", ROOT / "no-such-local.yaml")
    cfg.chat.studio_stack.path = tmp_path / "missing"
    library, error = open_chat_library(cfg)
    assert error is None and library is not None
    assert library.get("brainstorming").name == "brainstorming"
