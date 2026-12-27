# Add workflow YAML here and include config/workflows/*.yaml from airlie.yaml (empty glob is an error).
# Production ships the two image workflows (text-to-image, image-to-image), each a single `generate_image`
# tool WORK node; story/layer copies for tests live under tests/fixtures/workflows/. A workflow runs from
# the board (a card's `workflow:<name>` label), `task run`, the chat's `run_workflow` tool, or
# `POST /v1/workflows/<name>/run`.