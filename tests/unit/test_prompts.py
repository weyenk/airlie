"""The studio prompts and the QA skill library carry the frontmatter the router needs."""

from pathlib import Path

from airlie.skills import load_skills, split_frontmatter

ROOT = Path(__file__).resolve().parents[2]
NO_LOCAL = ROOT / "no-local-overrides.yaml"  # never the person's own airlie.local.yaml
ROUTABLE_STUDIO = {
    "architect",
    "product",
    "research",
    "docs",
    "security",
    "design",
    "ux",
}


def test_studio_prompts_have_summaries_and_the_right_routability() -> None:
    for name in ROUTABLE_STUDIO:
        meta, _ = split_frontmatter((ROOT / "prompts/roles" / f"{name}.md").read_text())
        assert meta.get("summary"), name
    for name in ("chief", "reviewer"):
        meta, _ = split_frontmatter((ROOT / "prompts/roles" / f"{name}.md").read_text())
        assert meta.get("routable") == "false", name


def test_qa_skill_library_has_the_guides_and_workflow_skills_with_summaries() -> None:
    skills = load_skills(ROOT / "docs/wiki/qa")
    assert {s.name for s in skills} == {
        # twelve tier guidelines
        "unit", "functional", "integration", "component", "contract", "e2e", "visual-regression",
        "mutation", "ai-skill", "accessibility", "performance", "security",
        # fourteen workflow skills
        "create-qa-kickoff-notes", "create-unit-tests", "create-functional-tests",
        "create-integration-tests", "create-contract-tests", "create-e2e-tests",
        "create-component-tests", "create-visual-regression-tests", "create-mutation-tests",
        "create-ai-skill-tests", "create-accessibility-tests", "create-performance-tests",
        "create-security-tests", "basic-kickoff-check",
    }  # fmt: skip


def test_the_chat_prompt_is_not_routable_and_says_replies_are_prose_never_json() -> None:
    meta, body = split_frontmatter((ROOT / "prompts/roles/chat.md").read_text())
    assert meta.get("summary") and meta.get("routable") == "false"
    assert "prose" in body and "Never reply with JSON" in body


def test_the_chat_prompt_tells_the_model_to_search_and_to_report_a_failed_search() -> None:
    """Plain Studio chat offers web_search; the prompt has to send the model at that tool, and has to
    forbid claiming a lookup (or claiming there is no web access) when the search itself failed."""
    _, body = split_frontmatter((ROOT / "prompts/roles/chat.md").read_text())
    lowered = body.lower()
    assert "`web_search`" in body and "`web_fetch`" in body
    assert "search the web" not in lowered  # the old prompt said chat could not
    assert "no web access" in lowered
    assert "search failed" in lowered or "the search failed" in lowered


def test_the_chat_prompt_gives_a_plain_chat_readonly_tools_and_a_repository_chat_its_reads() -> None:
    """A plain chat's tools are readonly. A repository chat may read and change its checkout, so the
    prompt must not tell that chat it cannot read the repository."""
    _, body = split_frontmatter((ROOT / "prompts/roles/chat.md").read_text())
    lowered = body.lower()
    assert "readonly tools" in lowered
    assert "`offer_repository`" in body
    assert "`web_search`" in body and "`web_fetch`" in body
    assert "`read_file`" in body and "`list_dir`" in body and "`grep`" in body
    assert "do not say you cannot read" in lowered
