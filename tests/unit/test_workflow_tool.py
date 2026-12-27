"""The `run_workflow` chat tool's gates: a deployment with no workflows never offers it, and a call naming
an unknown workflow or missing inputs is an error the model can read — before any run is started."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from airlie.chat.workflow_tool import RunWorkflow
from airlie.tools.protocol import ToolContext
from airlie.workflow.spec import WorkflowSpec


def _cfg(workflows: dict[str, WorkflowSpec]) -> SimpleNamespace:
    return SimpleNamespace(workflows=workflows)


def _gen_spec(inputs: list[str]) -> WorkflowSpec:
    return WorkflowSpec(
        title="gen",
        inputs=inputs,
        nodes={
            "render": {
                "kind": "WORK",
                "tool": "generate_image",
                "args": {"prompt": "{prompt}"},
                "outputs": {"image": "text"},
            }
        },
        outputs=["image"],
    )


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(worktree=tmp_path)


def test_a_deployment_with_no_workflows_never_offers_the_tool() -> None:
    assert RunWorkflow(_cfg({}), None, "u-1", None, Path("/tmp")).usable is False


def test_a_deployment_with_a_workflow_offers_it(tmp_path: Path) -> None:
    tool = RunWorkflow(_cfg({"text-to-image": _gen_spec(["prompt"])}), None, "u-1", None, tmp_path)
    assert tool.usable is True


def test_naming_a_workflow_that_is_not_there_lists_what_there_is(tmp_path: Path) -> None:
    tool = RunWorkflow(_cfg({"text-to-image": _gen_spec(["prompt"])}), None, "u-1", None, tmp_path)
    result = asyncio.run(tool.run({"name": "nope", "inputs": {}}, _ctx(tmp_path)))
    assert result.ok is False and "text-to-image" in result.output


def test_missing_inputs_are_named(tmp_path: Path) -> None:
    cfg = _cfg({"image-to-image": _gen_spec(["prompt", "reference"])})
    tool = RunWorkflow(cfg, None, "u-1", None, tmp_path)
    result = asyncio.run(tool.run({"name": "image-to-image", "inputs": {"prompt": "x"}}, _ctx(tmp_path)))
    assert result.ok is False and "reference" in result.output


def test_inputs_must_be_an_object(tmp_path: Path) -> None:
    tool = RunWorkflow(_cfg({"text-to-image": _gen_spec(["prompt"])}), None, "u-1", None, tmp_path)
    result = asyncio.run(tool.run({"name": "text-to-image", "inputs": "a cat"}, _ctx(tmp_path)))
    assert result.ok is False and "object" in result.output
