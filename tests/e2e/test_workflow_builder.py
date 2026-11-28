"""The workflow builder in Chromium: a story card's Workflow field opens the builder (`＋ Build new…`), a
WORK box from the palette with a freeform run validates, Save draft names it and returns to the card with the
draft chosen and the typed title kept; and the fixture story workflow drawn as a box per node. Each check
leaves its screenshot in test-results/e2e/evidence/ (conftest.Evidence).

The server is `workflows_server`: its own board (the test saves a draft), its config with the fixture workflow
files (story, layer) as airlie.yaml includes them."""

from __future__ import annotations

import re

import pytest
import yaml
from playwright.sync_api import Page

from tests.e2e.conftest import WORKFLOWS, Evidence, Server

pytestmark = pytest.mark.e2e

DESKTOP = {"width": 1280, "height": 900}
TITLE = "Fix the login loop"
STORY_RAW = yaml.safe_load((WORKFLOWS / "story.yaml").read_text())["workflows"]["story"]
STORY_NODES = list(STORY_RAW["nodes"])
"""The story workflow's nodes, as the fixture file names them."""
STORY_LINES = sum(len(wires) for wires in STORY_RAW.get("edges", {}).values())
"""The story workflow's lines: one per edges entry."""


def test_build_new_from_a_card_saves_a_draft_and_returns_with_it_chosen(
    app_page: Page, workflows_server: Server, evidence: Evidence
) -> None:
    app_page.set_viewport_size(DESKTOP)
    app_page.goto(workflows_server.url + "/board")
    app_page.get_by_role("button", name="Create").click()
    dialog = app_page.get_by_role("dialog")
    evidence.expect(dialog, "Create opens").to_be_visible()
    dialog.get_by_label("Title").fill(TITLE)
    workflow = dialog.locator("[data-workflow]")
    evidence.expect(workflow, "a story has a Workflow field").to_be_visible()
    workflow.select_option("__new__")
    evidence.expect(app_page, "Build new… opens the builder on an empty canvas").to_have_url(
        re.compile(r"/workflows/build/new\?card=")
    )

    app_page.locator("[data-palette-type=WORK]").click()
    box = app_page.locator("[data-box][data-kind=WORK]")
    evidence.expect(box, "a click on the palette's WORK adds a work box").to_have_count(1)
    evidence.expect(
        app_page.locator("[data-box-card]"), "the new box is selected, a small card shows"
    ).to_be_visible()
    app_page.locator("[data-workflow-edit]").click()
    settings = app_page.locator("[data-workflow-modal]")
    evidence.expect(settings, "the Workflow button opens the workflow's own fields").to_be_visible()
    settings.locator("[data-workflow-add=inputs]").fill("card")
    settings.locator("[data-workflow-add=inputs]").press("Enter")
    evidence.expect(
        settings.locator("[data-chip=card]"), "the card is an input the work node may read"
    ).to_be_visible()
    settings.locator("[data-workflow-done]").click()
    box.dblclick()
    modal = app_page.locator("[data-node-modal]")
    evidence.expect(modal, "a double-click opens the node's fields").to_be_visible()
    # A new WORK box starts as a run node (freeform while the catalog has no checks), and its card says Task.
    run = modal.locator("[data-input=run]")
    evidence.expect(run, "a new WORK box starts ready for a shell run").to_be_visible()
    evidence.expect(modal.locator("[data-node-kind]"), "the kind's word for a person is Task").to_have_text(
        "Task"
    )
    run.fill("true")
    # Inputs are rows now, not a checklist: Add input opens a draft row of two dropdowns — where the value
    # comes from, and which of those — so the card reaches the box by picking it rather than by ticking a box.
    editor = modal.locator("[data-inputs-editor]")
    evidence.expect(
        editor.locator('[data-input-row="card"]'), "the box reads nothing yet: its own card is not an input"
    ).to_have_count(0)
    editor.locator("[data-input-add]").click()
    draft = editor.locator("[data-input-draft]")
    evidence.expect(draft, "Add input opens a row being written").to_be_visible()
    evidence.expect(
        editor.locator("[data-input-draft-add]"), "with nothing picked yet there is nothing to add"
    ).to_be_disabled()
    draft.locator("[data-input-draft-source]").select_option("workflow")
    draft.locator("[data-input-draft-value]").select_option("card")
    draft.locator("[data-input-draft-add]").click()
    row = editor.locator('[data-input-row="card"]')
    evidence.expect(row, "the picked card is a row of its own").to_be_visible()
    evidence.expect(
        row.locator("[data-input-source]"), "the row says the workflow hands the card over"
    ).to_have_value("workflow")
    evidence.expect(row.locator("[data-input-value]"), "and names which of them it is").to_have_value("card")
    modal.locator("[data-node-done]").click()
    evidence.expect(modal, "Done closes the modal").to_have_count(0)
    evidence.expect(app_page.locator("[data-dirty]"), "the edit is unsaved").to_be_visible()

    app_page.locator("[data-validate]").click()
    evidence.expect(app_page.locator("[data-no-problems]"), "Validate finds no problems").to_be_visible()
    evidence.expect(app_page.locator("[data-problem]"), "and lists none").to_have_count(0)

    app_page.locator("[data-save]").click()
    save = app_page.locator("[data-save-dialog]")
    evidence.expect(save, "Save draft asks for a name").to_be_visible()
    save.locator("[data-save-name]").fill("mini")
    save.locator("[data-save-type]").fill("bug")
    save.locator("[data-save-confirm]").click()

    evidence.expect(app_page, "saving returns to the card").to_have_url(re.compile(r"/board\?create="))
    dialog = app_page.get_by_role("dialog")
    evidence.expect(dialog.get_by_label("Title"), "with the typed title kept").to_have_value(TITLE)
    workflow = dialog.locator("[data-workflow]")
    evidence.expect(workflow, "and the draft chosen").to_have_value("mini")
    evidence.expect(workflow.locator("option:checked"), "shown as a draft").to_have_text("mini (draft)")


def test_the_story_workflow_is_drawn_a_box_per_node(
    app_page: Page, workflows_server: Server, evidence: Evidence
) -> None:
    app_page.set_viewport_size(DESKTOP)
    app_page.goto(workflows_server.url + "/workflows/build/story")
    canvas = app_page.locator("[data-canvas]")
    evidence.expect(canvas.locator("[data-box]"), f"a box per story node ({len(STORY_NODES)})").to_have_count(
        len(STORY_NODES)
    )
    for node in ("intake", "amigos", "skip_build"):
        evidence.expect(canvas.locator(f"[data-box][data-node={node}]"), f"{node} is a box").to_be_visible()
    kind = app_page.locator("[data-workflow-type]")
    evidence.expect(kind, "the workflow's type shows").to_have_text("story")
    evidence.expect(
        canvas.locator("[data-port=out][data-node=base]"), "base shows its output port"
    ).to_be_visible()
    evidence.expect(canvas.locator("[data-edge]"), f"a line per edge ({STORY_LINES})").to_have_count(
        STORY_LINES
    )
    evidence.expect(
        canvas.locator("[data-edge-label][data-label-fits=true]").first,
        "a label the room takes is drawn above its line",
    ).to_be_visible()
    line = "[data-edge-hit][data-from=to_build][data-to=skip_build]"
    evidence.expect(canvas.locator(line), "the complementary not-to_build line is drawn").to_be_visible()
    pane = app_page.locator("[data-canvas-pane]")
    wide = pane.evaluate("el => el.scrollWidth > el.clientWidth")
    assert wide, "the story is wider than the pane"
    evidence.shot("the story is wider than the pane: it scrolls, its scrollbar drawn")
    evidence.expect(
        app_page.locator("[data-canvas-more]"), "the pane fades at its right edge: more is off-screen"
    ).to_be_visible()
    last = canvas.locator("[data-box][data-node=amigos]")
    last.scroll_into_view_if_needed()
    evidence.expect(last, "the amigos box is reached by scrolling").to_be_in_viewport()
