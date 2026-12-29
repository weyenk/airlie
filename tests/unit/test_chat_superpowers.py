"""The vendored superpowers library: skills, siblings, the bootstrap, and the manifest check."""

import hashlib
import logging
from pathlib import Path

import pytest

from airlie.chat.superpowers import MANIFEST, SuperpowersLibrary, check_library, main, verify_manifest

ROOT = Path(__file__).resolve().parents[2]


def _skill(root: Path, name: str, description: str | None, body: str = "Body.\n") -> Path:
    d = root / "skills" / name
    d.mkdir(parents=True)
    front = (
        f"---\nname: {name}\ndescription: {description}\n---\n"
        if description is not None
        else "---\nname: x\n---\n"
    )
    (d / "SKILL.md").write_text(front + "\n" + body)
    return d


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    _skill(tmp_path, "zeta", "Use when zeta.")
    d = _skill(tmp_path, "alpha", "Use when alpha.", "Alpha body.\n")
    (d / "prompt.md").write_text("sibling text\n")
    (d / "sub").mkdir()
    (d / "sub" / "deep.md").write_text("deep\n")
    _skill(tmp_path, "using-superpowers", "Use when starting.", "Start here.\n")
    (tmp_path / "airlie-tools.md").write_text("# airlie tool mapping\n| a | b |\n")
    return tmp_path


def _manifest(root: Path) -> None:
    lines = [
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(root).as_posix()}"
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.name != MANIFEST
    ]
    (root / MANIFEST).write_text("\n".join(lines) + "\n")


def test_skills_are_listed_with_their_descriptions(tree: Path) -> None:
    lib = SuperpowersLibrary(tree)
    docs = lib.skills()
    assert [d.name for d in docs] == ["alpha", "using-superpowers", "zeta"]
    alpha = docs[0]
    assert alpha.description == "Use when alpha." and alpha.text == "Alpha body.\n"
    assert alpha.dir == tree / "skills" / "alpha"
    assert (
        lib.listing()
        == "- alpha: Use when alpha.\n- using-superpowers: Use when starting.\n- zeta: Use when zeta."
    )


def test_a_skill_without_a_description_is_skipped_and_named(tree: Path) -> None:
    """A description is what the catalog shows, so a skill without one cannot be disclosed. It is skipped and
    named in the diagnostics, never raised: the rest of the tree still serves."""
    _skill(tree, "bare", None)
    library = SuperpowersLibrary(tree)
    assert [d.name for d in library.skills()] == ["alpha", "using-superpowers", "zeta"]
    assert library.problems() == [
        f"{tree / 'skills' / 'bare' / 'SKILL.md'} has no description: in its frontmatter; skipped"
    ]


def test_a_broken_skill_does_not_cost_the_chat_its_whole_skill_surface(tree: Path, caplog) -> None:
    (tree / "skills" / "zeta" / "SKILL.md").write_text("---\nname: zeta\n---\nno description\n")
    _manifest(tree)  # the tree is byte-for-byte what was pinned; one file simply cannot serve
    with caplog.at_level(logging.WARNING):
        assert check_library(tree) is None
    assert "zeta/SKILL.md has no description" in caplog.text


def test_get_returns_a_skill_and_an_unknown_one_names_the_known_ones(tree: Path) -> None:
    lib = SuperpowersLibrary(tree)
    assert lib.get("zeta").name == "zeta"
    with pytest.raises(KeyError) as e:
        lib.get("nope")
    assert "nope" in str(e.value) and "alpha, using-superpowers, zeta" in str(e.value)


def test_bootstrap_is_using_superpowers_then_the_airlie_mapping(tree: Path) -> None:
    assert SuperpowersLibrary(tree).bootstrap() == (
        "# using-superpowers\n\nStart here.\n\n# How the skills' actions map to airlie's tools\n\n"
        "# airlie tool mapping\n| a | b |\n"
    )


def test_a_skipped_bootstrap_skill_omits_its_section_and_the_tree_still_serves(tree: Path) -> None:
    """One bad file among eighty-four is a smaller loss than a chat that answers nothing: a bootstrap skill
    that cannot serve has its section omitted, and the mapping and the rest of the catalog still serve."""
    (tree / "skills" / "using-superpowers" / "SKILL.md").write_text(
        "---\nname: using-superpowers\n---\nno description\n"
    )
    _manifest(tree)  # the tree is byte-for-byte what was pinned; this one file simply cannot serve
    assert check_library(tree) is None

    bootstrap = SuperpowersLibrary(tree).bootstrap()
    assert "# using-superpowers" not in bootstrap
    assert "# How the skills' actions map to airlie's tools" in bootstrap
    assert "- alpha:" in SuperpowersLibrary(tree).listing()


def test_a_skill_that_breaks_after_startup_is_skipped_and_named_once(tree: Path, caplog) -> None:
    """The scan names a file that cannot serve in the log, once per problem text: a skill that breaks
    mid-session does not silently vanish from the catalog, and repeated scans do not spam the log."""
    library = SuperpowersLibrary(tree)
    assert [d.name for d in library.skills()] == ["alpha", "using-superpowers", "zeta"]  # first scan cached

    (tree / "skills" / "zeta" / "SKILL.md").write_text("---\nname: zeta\n---\nno description\n")

    with caplog.at_level(logging.WARNING):
        docs = library.skills()
        again = library.skills()  # an unchanged tree: the cache serves and the log stays quiet
    assert [d.name for d in docs] == ["alpha", "using-superpowers"]
    assert caplog.text.count("zeta/SKILL.md has no description") == 1


def test_repeated_scans_do_not_reparse_an_unchanged_pack(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat turn reads the pack through several doors in one turn; the cached snapshot parses it once."""
    from airlie.chat import pack_library

    calls: list[Path] = []
    real = pack_library.load_pack

    def counting(root: Path):
        calls.append(root)
        return real(root)

    monkeypatch.setattr(pack_library, "load_pack", counting)
    library = SuperpowersLibrary(tree)

    library.skills()
    library.problems()
    library.listing()
    library.get("alpha")
    library.bootstrap()

    assert calls == [tree]  # one parse per unchanged snapshot, however many doors read it


def test_read_sibling_returns_a_file_in_the_skill_directory(tree: Path) -> None:
    lib = SuperpowersLibrary(tree)
    assert lib.read_sibling("alpha", "prompt.md") == "sibling text\n"
    assert lib.read_sibling("alpha", "sub/deep.md") == "deep\n"
    assert lib.read_sibling("alpha", "sub/../prompt.md") == "sibling text\n"


def test_read_sibling_refuses_a_dotdot_escape(tree: Path) -> None:
    (tree / "skills" / "secret.txt").write_text("no")
    with pytest.raises(ValueError, match="leaves the alpha skill directory"):
        SuperpowersLibrary(tree).read_sibling("alpha", "../secret.txt")


def test_read_sibling_refuses_an_absolute_path(tree: Path) -> None:
    with pytest.raises(ValueError, match="absolute"):
        SuperpowersLibrary(tree).read_sibling("alpha", str(tree / "skills" / "alpha" / "prompt.md"))


def test_read_sibling_refuses_a_symlink_out_of_the_directory(tree: Path) -> None:
    outside = tree / "outside.txt"
    outside.write_text("no")
    (tree / "skills" / "alpha" / "link.md").symlink_to(outside)
    with pytest.raises(ValueError, match="leaves the alpha skill directory"):
        SuperpowersLibrary(tree).read_sibling("alpha", "link.md")


def test_read_sibling_of_a_missing_file_or_a_directory_is_not_found(tree: Path) -> None:
    lib = SuperpowersLibrary(tree)
    with pytest.raises(FileNotFoundError, match="alpha has no file 'gone.md'"):
        lib.read_sibling("alpha", "gone.md")
    with pytest.raises(FileNotFoundError):
        lib.read_sibling("alpha", "sub")
    with pytest.raises(KeyError):
        lib.read_sibling("nope", "x")


def test_verify_manifest_reports_a_changed_a_missing_and_an_extra_file(tree: Path) -> None:
    _manifest(tree)
    assert verify_manifest(tree) == []
    (tree / "airlie-tools.md").write_text("edited\n")
    (tree / "skills" / "alpha" / "prompt.md").unlink()
    (tree / "skills" / "alpha" / "extra.md").write_text("x")
    assert verify_manifest(tree) == [
        "changed: airlie-tools.md",
        "missing: skills/alpha/prompt.md",
        "not in the manifest: skills/alpha/extra.md",
    ]


def test_main_prints_problems_and_exits_one_or_zero(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _manifest(tree)
    assert main([str(tree)]) == 0 and capsys.readouterr().out == ""
    (tree / "extra.md").write_text("x")
    assert main([str(tree)]) == 1 and capsys.readouterr().out == "not in the manifest: extra.md\n"
    assert main([]) == 2
    assert capsys.readouterr().err == "usage: python -m airlie.chat.superpowers <vendor/superpowers>\n"


def test_a_manifest_path_may_hold_two_spaces(tree: Path) -> None:
    (tree / "two  spaces.md").write_text("x")
    _manifest(tree)
    assert verify_manifest(tree) == []


def test_the_committed_vendor_tree_matches_its_manifest() -> None:
    assert verify_manifest(ROOT / "vendor" / "superpowers") == []


def test_the_committed_bootstrap_is_under_2000_tokens() -> None:
    text = SuperpowersLibrary(ROOT / "vendor" / "superpowers").bootstrap()
    assert "airlie's tools" in text and len(text) / 4 <= 2000, len(text) / 4


def test_check_library_passes_a_sound_tree(tree: Path) -> None:
    _manifest(tree)
    assert check_library(tree) is None


def test_check_library_names_a_changed_file(tree: Path) -> None:
    _manifest(tree)
    (tree / "skills" / "alpha" / "SKILL.md").write_text("---\ndescription: x\n---\nedited\n")
    reason = check_library(tree)
    assert reason is not None and "changed: skills/alpha/SKILL.md" in reason and str(tree) in reason


def test_check_library_reports_a_missing_manifest(tree: Path) -> None:
    reason = check_library(tree)
    assert reason is not None and "cannot be read: FileNotFoundError: " in reason and MANIFEST in reason


def test_a_disabled_skill_is_hidden_from_the_catalog_but_still_runs_by_name(tree: Path) -> None:
    (tree / "skills" / "alpha" / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: Use when alpha.\ndisable-model-invocation: true\n---\nAlpha body.\n"
    )
    library = SuperpowersLibrary(tree)
    assert "- alpha:" not in library.listing()  # hidden outright, not listed and then refused
    assert library.get("alpha").name == "alpha"  # the person can still name it


def test_check_library_names_the_first_five_problems_one_after_the_other(tree: Path) -> None:
    _manifest(tree)
    for n in range(6):
        (tree / f"extra{n}.md").write_text("x\n")  # six files the manifest does not list

    reason = check_library(tree)

    assert reason is not None
    assert reason.endswith(": " + "; ".join(f"not in the manifest: extra{n}.md" for n in range(5)))
