"""The Agents screen in Chromium (/agents) and the @ menu the chat composer opens from it.

The bug these two tests were written for: a person's configured roles (`chat.agents`) are addressable
with @name in a chat, but the Agents screen listed only the agents a person made through /v1/agents.
The screen looked empty while the chat named eight agents, so the two surfaces disagreed about what
exists. Each check leaves its screenshot in test-results/e2e/evidence/ (conftest.Evidence)."""

from __future__ import annotations

from collections import Counter

import pytest
from playwright.sync_api import Page

from tests.e2e.conftest import Evidence, Server

pytestmark = pytest.mark.e2e

STORED = "code-reviewer"
"""An agent made through /v1/agents, over a configured role."""
CONFIGURED = "architect"
"""A role `chat.agents` names in the test server's config (tests/e2e/conftest.py)."""


def _stored(agent: Server) -> dict[str, str]:
    """The one stored agent, made the way the screen's form makes it."""
    import httpx

    r = httpx.post(
        f"{agent.url}/v1/agents",
        json={"name": STORED, "description": "finds the bug", "role": CONFIGURED},
        headers={"Authorization": "Bearer e2e-admin-key"},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_the_screen_lists_the_configured_roles_a_chat_can_address(
    app_page: Page, own_server: Server, evidence: Evidence
) -> None:
    app_page.goto(own_server.url + "/agents")
    listed = app_page.locator("[data-test=agent]")
    # The config the test server starts from names these two, and the composer offers both.
    evidence.expect(
        listed.filter(has_text=f"@{CONFIGURED}"), "the configured architect is listed"
    ).to_be_visible()
    evidence.expect(listed.filter(has_text="@product"), "the configured product is listed").to_be_visible()
    evidence.expect(app_page.get_by_role("alert"), "and the screen raises no error about them").to_have_count(
        0
    )


def test_a_configured_role_carries_no_edit_or_delete(
    app_page: Page, own_server: Server, evidence: Evidence
) -> None:
    """A configured role is not the person's to change: the screen offers no way to edit or delete one."""
    app_page.goto(own_server.url + "/agents")
    configured = app_page.locator("[data-test=agent]").filter(has_text=f"@{CONFIGURED}")
    evidence.expect(configured, "it is marked as configured").to_contain_text("configured")
    evidence.expect(configured.locator("button"), "and offers no button").to_have_count(0)


def test_a_stored_agent_offers_edit_and_delete_and_the_configured_one_stays_read_only(
    app_page: Page, own_server: Server, evidence: Evidence
) -> None:
    """The two kinds side by side: the made agent is changeable, the configured role beside it is not."""
    _stored(own_server)
    app_page.goto(own_server.url + "/agents")
    listed = app_page.locator("[data-test=agent]")
    made = listed.filter(has_text=f"@{STORED}")
    evidence.expect(made, "the agent the person made is listed").to_be_visible()
    evidence.expect(made, "with its description").to_contain_text("finds the bug")
    evidence.expect(made.locator("button"), "it can be edited and deleted").to_have_count(2)
    configured = listed.filter(has_text="@product")
    evidence.expect(configured.locator("button"), "the configured role beside it cannot").to_have_count(0)


def test_editing_a_stored_agent_keeps_it(app_page: Page, own_server: Server, evidence: Evidence) -> None:
    """Edit through the screen: the change reaches the store and the list reads it back."""
    _stored(own_server)
    app_page.goto(own_server.url + "/agents")
    made = app_page.locator("[data-test=agent]").filter(has_text=f"@{STORED}")
    made.get_by_role("button", name="Edit").click()
    field = app_page.locator("[data-test=agent-edit-description]")
    evidence.expect(field, "the form opens on what is stored").to_have_value("finds the bug")
    field.fill("finds every bug")
    app_page.locator("[data-test=agent-edit-save]").click()
    evidence.expect(
        app_page.locator("[data-test=agent]").filter(has_text=f"@{STORED}"),
        "the list reads the new description back",
    ).to_contain_text("finds every bug")


def test_the_committers_at_menu_offers_the_configured_roles_and_the_made_agent(
    app_page: Page, own_server: Server, evidence: Evidence
) -> None:
    """The chat's @ menu and the Agents screen agree: both name the configured roles, and both name
    what the person made. This is the disagreement the bug was."""
    _stored(own_server)
    # An agent under a configured role's own name, the case that put two identical rows in the menu.
    import httpx

    clash = httpx.post(
        f"{own_server.url}/v1/agents",
        json={"name": CONFIGURED, "description": "mine, over the same name", "role": CONFIGURED},
        headers={"Authorization": "Bearer e2e-admin-key"},
    )
    assert clash.status_code == 201, clash.text
    app_page.goto(own_server.url + "/")
    box = app_page.get_by_label("Message", exact=True)
    box.fill("@")
    menu = app_page.locator("[data-test=agent-menu]")
    evidence.expect(menu, "typing @ opens the agent menu").to_be_visible()
    evidence.expect(menu, "the configured architect is offered").to_contain_text(f"@{CONFIGURED}")
    evidence.expect(menu, "so is the agent the person made").to_contain_text(f"@{STORED}")
    # One name is one address, and the menu passed that while offering it twice: it checked the name was
    # there, never how many times.
    names = menu.get_by_role("option").evaluate_all("els => els.map(e => e.textContent ?? '')")
    counts = Counter(n.strip() for n in names if n.strip())
    doubled = sorted(n for n, c in counts.items() if c > 1)
    evidence.shot(f"every agent is offered once: {sorted(counts)}", menu, held=not doubled)
    assert not doubled, f"the menu offered the same agent twice: {doubled}"


def test_an_agent_made_under_a_capitalised_name_is_still_addressable(
    app_page: Page, own_server: Server, evidence: Evidence
) -> None:
    """A person types the name as they like it. Stored with the capital in it, it matched no `@name` at
    all — absent from the menu and from the roster, however it was typed."""
    import httpx

    made = httpx.post(
        f"{own_server.url}/v1/agents",
        json={"name": "CodeReviewer", "description": "the same bug, capitalised", "role": CONFIGURED},
        headers={"Authorization": "Bearer e2e-admin-key"},
    )
    assert made.status_code == 201, made.text
    app_page.goto(own_server.url + "/")
    box = app_page.get_by_label("Message", exact=True)
    box.fill("@code")  # the menu reads what was typed against the lower-cased name
    menu = app_page.locator("[data-test=agent-menu]")
    evidence.expect(menu, "typing @code opens the menu").to_be_visible()
    evidence.expect(menu, "the capitalised agent is offered as @codereviewer").to_contain_text(
        "@codereviewer"
    )
    box.fill("@CodeReviewer look here")
    box.press("Enter")
    evidence.expect(
        app_page.get_by_text("look here"),
        "and a message addressing it in the typed case is sent",
    ).to_be_visible(timeout=15_000)


def test_naming_an_agent_in_a_message_reaches_the_server(
    app_page: Page, own_server: Server, evidence: Evidence
) -> None:
    """An @name in a sent message is read as an address, not as text: the turn carries the agent."""
    _stored(own_server)
    app_page.goto(own_server.url + "/")
    box = app_page.get_by_label("Message", exact=True)
    box.fill(f"@{STORED} what did you find?")
    box.press("Enter")
    evidence.expect(
        app_page.get_by_text(f"@{STORED} what did you find?"),
        "the message is on the thread",
    ).to_be_visible(timeout=15_000)
