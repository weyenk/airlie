"""Skills: frontmatter summaries drive routing (stage A over roles, stage B over a role's skill library)."""

from pathlib import Path

import yaml

from airlie.config import RoleSpec, load_config
from airlie.skills import (
    load_skills,
    prompt_text,
    role_summary,
    routable_roles,
    skill_criteria,
    split_frontmatter,
)
from airlie.skills.pack import catalog, load_pack, skill_frontmatter


def test_split_frontmatter_returns_fields_and_body() -> None:
    meta, body = split_frontmatter("---\nsummary: Test strategy\nrole: qa\n---\n\n# qa\n\nText.\n")
    assert meta == {"summary": "Test strategy", "role": "qa"} and body == "# qa\n\nText.\n"
    assert split_frontmatter("# plain\n") == ({}, "# plain\n")


# ---- Agent Skills packs: real YAML, and a file that cannot serve is skipped, never fatal -----------------


def _pack(root: Path, name: str, frontmatter: str, body: str = "Body.\n") -> Path:
    d = root / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\n{frontmatter}---\n\n{body}")
    return d


def test_skill_frontmatter_reads_a_block_scalar_as_the_text_it_holds() -> None:
    """The flat reader next door returns '>' for this. A catalog entry of '>' is worse than no entry."""
    folded = "---\nname: x\ndescription: >\n  Extract PDF text.\n  Use for PDFs.\n---\n\nGo.\n"
    meta, body = skill_frontmatter(folded)
    assert meta["description"] == "Extract PDF text. Use for PDFs." and body == "Go.\n"
    meta, _ = skill_frontmatter("---\nname: x\ndescription: |\n  One.\n  Two.\n---\nGo.\n")
    assert meta["description"] == "One.\nTwo."


def test_skill_frontmatter_repairs_the_unquoted_colon_the_guide_names() -> None:
    """YAML rejects this outright; the guide's fallback quotes the value and parses again."""
    colon = "---\nname: x\ndescription: Use this skill when: the user asks about PDFs\n---\nB.\n"
    meta, _ = skill_frontmatter(colon)
    assert meta["description"] == "Use this skill when: the user asks about PDFs"


def test_skill_frontmatter_reads_shapes_the_flat_reader_gets_wrong() -> None:
    meta, _ = skill_frontmatter("---\r\nname: x\r\ndescription: Does a thing.\r\n---\r\nBody.\r\n")
    assert meta["description"] == "Does a thing."  # CRLF, which the flat reader does not parse at all
    meta, _ = skill_frontmatter(
        "---\nname: x\ndescription: d\nmetadata:\n  author: acme\n  version: '1.0'\n---\nBody.\n"
    )
    assert meta["description"] == "d" and "author" not in meta  # a nested map is not a top-level field


def test_skill_frontmatter_of_nothing_or_broken_yaml_is_an_empty_map() -> None:
    assert skill_frontmatter("# plain\n") == ({}, "# plain\n")
    whole = "---\nname: x\nBody.\n"  # no closing delimiter, so there is no frontmatter to read
    assert skill_frontmatter(whole) == ({}, whole)
    meta, body = skill_frontmatter("---\ndescription: [unclosed\n---\nBody.\n")
    assert meta == {} and body == "Body.\n"  # no fields, but the delimiters still say where the body starts


def test_load_pack_skips_a_file_that_cannot_serve_and_names_it(tmp_path: Path) -> None:
    _pack(tmp_path, "good", "name: good\ndescription: Use when good.\n")
    _pack(tmp_path, "bare", "name: bare\n")
    _pack(tmp_path, "quiet", "name: quiet\ndescription: d\ndisable-model-invocation: true\n")
    docs, problems = load_pack(tmp_path)
    assert [d.name for d in docs] == ["good", "quiet"]
    bare = tmp_path / "skills" / "bare" / "SKILL.md"
    assert problems == [f"{bare} has no description: in its frontmatter; skipped"]
    assert [d.model_invocable for d in docs] == [True, False]


def test_load_pack_of_a_tree_with_no_skills_directory_is_empty_not_an_error(tmp_path: Path) -> None:
    assert load_pack(tmp_path) == ([], [])


def test_load_pack_skips_a_file_it_cannot_read_and_names_it(tmp_path: Path) -> None:
    _pack(tmp_path, "good", "name: good\ndescription: Use when good.\n")
    unreadable = tmp_path / "skills" / "binary"
    unreadable.mkdir(parents=True)
    (unreadable / "SKILL.md").write_bytes(b"\xff\xfe not text")
    docs, problems = load_pack(tmp_path)
    assert [d.name for d in docs] == ["good"]
    assert len(problems) == 1 and "binary/SKILL.md" in problems[0] and "skipped" in problems[0]


def test_catalog_hides_a_disabled_skill_outright(tmp_path: Path) -> None:
    _pack(tmp_path, "shown", "name: shown\ndescription: Use when shown.\n")
    _pack(tmp_path, "hidden", "name: hidden\ndescription: Use when hidden.\ndisable-model-invocation: true\n")
    docs, _ = load_pack(tmp_path)
    assert catalog(docs) == "- shown: Use when shown."


def test_prompt_text_strips_frontmatter(tmp_path: Path) -> None:
    p = tmp_path / "qa.md"
    p.write_text("---\nsummary: s\n---\n# qa\n")
    assert prompt_text(p) == "# qa\n"


def test_role_summary_prefers_frontmatter_over_config(tmp_path: Path) -> None:
    p = tmp_path / "qa.md"
    p.write_text("---\nsummary: from file\n---\n# qa\n")
    assert role_summary(RoleSpec(prompt=p, model="m", summary="from config")) == "from file"
    q = tmp_path / "docs.md"
    q.write_text("# docs\n")
    assert role_summary(RoleSpec(prompt=q, model="m", summary="from config")) == "from config"
    assert role_summary(RoleSpec(prompt=q, model="m")) is None


def test_routable_roles_need_a_summary(tmp_path: Path) -> None:
    for name, text in {
        "coder": "---\nsummary: Implement code\n---\n# coder\n",
        "qa": "---\nsummary: Tests\n---\n# qa\n",
        "chief": "---\nsummary: The chief\n---\n# chief\n",
        "summarizer": "# summarizer\n",
        "judge": "# judge\n",
        "aggregator": "# aggregator\n",
    }.items():
        (tmp_path / f"{name}.md").write_text(text)
    names = ("architect", "qa", "chief", "summarizer", "judge", "aggregator")
    data = {
        "version": 1,
        "engines": {"main": {"kind": "http", "base_url": "http://x/v1", "models": ["m"]}},
        "models": {"m": {}},
        "roles": {n: {"prompt": f"{n}.md", "model": "m"} for n in names},
    }
    (tmp_path / "airlie.yaml").write_text(yaml.safe_dump(data))
    cfg = load_config(tmp_path / "airlie.yaml")
    assert routable_roles(cfg, exclude={"chief"}) == {"architect": "Implement code", "qa": "Tests"}


def test_load_skills_reads_summaries_and_skips_files_without(tmp_path: Path) -> None:
    (tmp_path / "unit.md").write_text("---\nsummary: Pure functions in isolation\n---\n# Unit\nBody\n")
    (tmp_path / "e2e.md").write_text("---\nsummary: Full journeys\n---\n# E2E\n")
    (tmp_path / "README.md").write_text("# index, no summary\n")
    skills = load_skills(tmp_path)
    assert [s.name for s in skills] == ["e2e", "unit"]
    assert skills[1].summary == "Pure functions in isolation" and skills[1].text.startswith("# Unit")
    assert skill_criteria(skills) == {"e2e": "Full journeys", "unit": "Pure functions in isolation"}


def test_routable_false_in_frontmatter_excludes_the_role(tmp_path: Path) -> None:
    (tmp_path / "chief.md").write_text("---\nsummary: the chief\nroutable: false\n---\n# chief\n")
    (tmp_path / "architect.md").write_text("---\nsummary: Implement code\n---\n# coder\n")
    for n in ("summarizer", "judge", "aggregator"):
        (tmp_path / f"{n}.md").write_text(f"# {n}\n")
    data = {
        "version": 1,
        "engines": {"main": {"kind": "http", "base_url": "http://x/v1", "models": ["m"]}},
        "models": {"m": {}},
        "roles": {
            n: {"prompt": f"{n}.md", "model": "m"}
            for n in ("chief", "architect", "summarizer", "judge", "aggregator")
        },
    }
    (tmp_path / "airlie.yaml").write_text(yaml.safe_dump(data))
    assert routable_roles(load_config(tmp_path / "airlie.yaml")) == {"architect": "Implement code"}
