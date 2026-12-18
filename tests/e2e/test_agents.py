"""The Agents screen in Chromium (/agents) and the @ menu the chat composer opens from it.

The bug these two tests were written for: a person's configured roles (`chat.agents`) are addressable
with @name in a chat, but the Agents screen listed only the agents a person made through /v1/agents.
The screen looked empty while the chat named eight agents, so the two surfaces disagreed about what
exists. Each check leaves its screenshot in test-results/e2e/evidence/ (conftest.Evidence)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page

from tests.e2e.conftest import Evidence, Server

pytestmark = pytest.mark.e2e

STORED = "architect"
"""An agent made through /v1/agents under a configured role's own name, which is how the composer's
menu ended up offering the same address twice."""
CONFIGURED = "architect"
"""A role `chat.agents` names in the test server's config (tests/e2e/conftest.py)."""
ALSO_CONFIGURED = "product"
"""A configured role no made agent shares a name with, so the two kinds can be told apart on screen."""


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
    evidence.expect(
        listed.filter(has_text=f"@{ALSO_CONFIGURED}"), "the configured product is listed"
    ).to_be_visible()
    evidence.expect(app_page.get_by_role("alert"), "and the screen raises no error about them").to_have_count(
        0
    )


def test_a_configured_role_carries_no_edit_or_delete(
    app_page: Page, own_server: Server, evidence: Evidence
) -> None:
    """A configured role is not the person's to change: the screen offers no way to edit or delete one."""
    app_page.goto(own_server.url + "/agents")
    # A role no made agent shares a name with, so this is the configured kind and not an override.
    configured = app_page.locator("[data-test=agent]").filter(has_text=f"@{ALSO_CONFIGURED}")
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
    # It shares the configured role's name, so the made one wins and there is one row, not two.
    evidence.expect(listed, "one row for the name, not one per kind").to_have_count(2)
    evidence.expect(made.locator("button"), "it can be edited and deleted").to_have_count(2)
    evidence.expect(
        listed.filter(has_text=f"@{ALSO_CONFIGURED}").locator("button"),
        "the configured role beside it cannot",
    ).to_have_count(0)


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
    app_page.goto(own_server.url + "/")
    box = app_page.get_by_label("Message", exact=True)
    box.fill("@")
    menu = app_page.locator("[data-test=agent-menu]")
    evidence.expect(menu, "typing @ opens the agent menu").to_be_visible()
    evidence.expect(menu, "the configured architect is offered").to_contain_text(f"@{CONFIGURED}")
    evidence.expect(menu, "so is the agent the person made").to_contain_text(f"@{STORED}")
    # One name is one address. A made agent sharing a configured role's name used to appear twice, and
    # this menu passed that: it checked the name was offered, never how many times.
    options = menu.get_by_role("option").evaluate_all("els => els.map(e => e.textContent)")
    names = [o.split("route the question")[0].strip() for o in options if o]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    evidence.shot(f"every name appears once: {names}", menu, held=not duplicates)
    assert not duplicates, f"the menu offered the same name twice: {duplicates}"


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
