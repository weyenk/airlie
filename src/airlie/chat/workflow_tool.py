"""The `run_workflow` chat tool: runs a named airlie workflow (the YAML under `config/workflows/`) with its
declared inputs and returns its outputs. This is how a chat calls a workflow — the model names one and gives
its inputs; the workflow's tool nodes (`generate_image`) run with the person's own uploads and ownership, so
a picture a workflow renders is stored as theirs and the adapter can send it. A deployment with no workflows
in `cfg.workflows` never offers the tool."""

from __future__ import annotations

import uuid
from typing import Any

from airlie.config.schema import AirlieConfig
from airlie.engine.protocol import Engine
from airlie.serve.uploads import UploadStore
from airlie.tools.image_gen import GenerateImage
from airlie.tools.protocol import ToolContext, ToolResult
from airlie.tools.registry import ToolRegistry
from airlie.workflow.trigger import start_workflow


class RunWorkflow:
    name = "run_workflow"
    description = (
        "Run a named airlie workflow and get its outputs back. Use it when the work is a whole workflow "
        "(text-to-image, image-to-image) rather than a single step: name the workflow and give the inputs "
        "it declares. A rendered picture arrives as a photo or link on its own — your reply only "
        "describes it."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "the workflow's name, e.g. text-to-image"},
            "inputs": {
                "type": "object",
                "description": 'the workflow\'s declared inputs, e.g. {"prompt": "a viking portrait"} or '
                '{"prompt": "make it a watercolor", "reference": "<upload id>"}',
            },
        },
        "required": ["name", "inputs"],
    }

    def __init__(
        self,
        cfg: AirlieConfig,
        uploads: UploadStore,
        owner: str,
        engine: Engine,
        state_dir: Any,
    ) -> None:
        self._cfg = cfg
        self._uploads = uploads
        self._owner = owner
        self._engine = engine
        self._state_dir = state_dir

    @property
    def usable(self) -> bool:
        """A deployment with no workflows never offers the tool."""
        return bool(self._cfg.workflows)

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = str(args.get("name") or "").strip()
        spec = self._cfg.workflows.get(name)
        if spec is None:
            known = ", ".join(sorted(self._cfg.workflows)) or "(none)"
            return ToolResult(False, f"error: no workflow named {name!r}; the workflows are {known}")
        inputs = args.get("inputs")
        if not isinstance(inputs, dict):
            return ToolResult(False, "error: inputs must be an object of the workflow's declared inputs")
        missing = [i for i in spec.inputs if not str(inputs.get(i, "")).strip()]
        if missing:
            return ToolResult(False, f"error: workflow {name!r} needs these inputs: {', '.join(missing)}")
        workdir = self._state_dir / "runs" / f"workflow-{name}-{uuid.uuid4().hex}"
        workdir.mkdir(parents=True, exist_ok=True)
        registry = ToolRegistry(
            [GenerateImage(self._cfg, self._uploads, self._owner)],
            ToolContext(worktree=workdir, role="workflow"),
        )
        try:
            result = await start_workflow(
                name,
                cfg=self._cfg,
                engine=self._engine,
                workdir=workdir,
                card=inputs,
                tools=registry,
                owner=self._owner,
            )
        except Exception as e:  # a workflow's failure is data the model can read, not a crash
            return ToolResult(False, f"error: workflow {name!r} failed: {e}")
        lines = [f"workflow {name} finished (ended at {result.ended})."]
        for key, value in result.outputs.items():
            lines.append(f"{key} = {value}")
        return ToolResult(True, "\n".join(lines))
