# Provider Adapters Plan

**Date:** 2026-12-16
**Goal:** Vendor OpenCode's provider protocol adapters into airlie so it works great regardless of which model/provider serves the workload — text chat, image generation, video generation, speech synthesis, transcription, and embeddings.

**Source:** [OpenCode protocols](https://github.com/anomalyco/opencode/tree/dev/packages/ai/src/protocols) — 55 TypeScript files built on Effect/Schema. We extract the provider-specific *knowledge* (field names, SSE quirks, tool-call encoding, thinking variants, cache policies) and encode it in Python that fits airlie's existing engine patterns.

## What we get

| Capability | What it means |
|---|---|
| **Multi-provider chat** | Roles use models from Alibaba, Google, Cohere, Mistral, Zai, Venice, OpenRouter, xAI — each with their exact field names, thinking controls, tool-call quirks handled automatically |
| **Image generation** | Workflow nodes/tools generate images via Alibaba, MiniMax, xAI, Google, Meta, OpenAI, Cloudflare |
| **Video generation** | Same for video: MiniMax, Seedance, xAI, Google, OpenRouter |
| **Speech synthesis** | Text-to-speech via ElevenLabs, Deepgram, Cartesia, OpenAI, Google, xAI |
| **Transcription** | Speech-to-text via the same providers |
| **Embeddings** | OpenAI, Google, Google Vertex |

A role says "generate" and airlie handles the wire format, auth, streaming, error classification, tool-call encoding, thinking/reasoning variants, and cache policies for whichever provider serves that model. Swap providers by changing config, not code.

## Architecture

Current state:
```
src/airlie/engine/
  protocol.py      # Engine Protocol (the seam)
  http_engine.py   # HTTPEngine — two dialects: openai, anthropic
  anthropic.py     # Anthropic translation
  dialect.py       # Dialect = Literal["openai", "anthropic"]
  routed.py        # RoutedEngine — routes roles to engines by model
  types.py         # GenRequest, GenResult, Message, TokenEvent, ToolCall
```

Target state:
```
src/airlie/engine/
  protocol.py            # Engine Protocol + ProviderAdapter Protocol
  http_engine.py         # HTTPEngine — extended dialect dispatch
  anthropic.py           # exists
  gemini.py              # NEW: Gemini generateContent translation
  cohere.py              # NEW: Cohere v2 chat translation
  mistral.py             # NEW: Mistral chat translation
  bedrock.py             # NEW: AWS Bedrock Converse
  dialect.py             # Extended Dialect type
  providers/             # NEW: per-provider field mappings on top of base dialects
    alibaba.py           # OpenAI-compat: enable_thinking, thinking_budget, search, etc.
    zai.py               # OpenAI-compat: tool_stream, do_sample, thinking.type
    venice.py            # OpenAI-compat: Venice extensions
    openrouter.py        # OpenAI-compat: reasoning.* replay, routing headers, cost
    xai.py               # OpenAI-compat: xAI chat extensions
    cloudflare.py        # Cloudflare decisions
    google_decisions.py  # Google decisions

src/airlie/media/        # NEW: media generation seam (image, video, speech, transcription, embeddings)
  protocol.py            # MediaEngine Protocol
  types.py               # ImageRequest, ImageResult, VideoRequest, etc.
  image.py               # ImageEngine base
  video.py               # VideoEngine base (async job model)
  speech.py              # SpeechEngine base
  transcription.py       # TranscriptionEngine base
  embeddings.py          # EmbeddingsEngine base
  providers/
    alibaba.py           # Alibaba image
    minimax_image.py     # MiniMax image
    minimax_video.py     # MiniMax video (async job)
    xai_image.py         # xAI image
    xai_video.py         # xAI video
    xai_speech.py        # xAI speech
    openai_image.py      # OpenAI image (DALL-E / GPT-image)
    openai_speech.py     # OpenAI speech
    openai_transcription.py
    openai_embeddings.py
    google_image.py      # Google Imagen
    google_speech.py
    google_transcription.py
    google_embeddings.py
    google_vertex_embeddings.py
    meta_image.py        # Meta image
    cloudflare_image.py  # Cloudflare Workers AI image
    elevenlabs_speech.py
    elevenlabs_transcription.py
    deepgram_speech.py
    deepgram_transcription.py
    cartesia_speech.py
    assemblyai_transcription.py
    seedance_video.py
    openrouter_video.py
    google_video.py
```

Config extension:
```yaml
engines:
  workflow:
    kind: http
    format: openai
    base_url: ${AIRLIE_WORKFLOW_BASE_URL}
    models: [...]
  alibaba-qwen:
    kind: http
    format: openai           # base dialect
    provider: alibaba        # NEW: extension layer on top
    base_url: https://dashscope.aliyuncs.com/compatible-mode/v1
    models: [qwen-max, qwen-plus]

media_engines:               # NEW section
  alibaba-image:
    kind: http
    provider: alibaba
    base_url: https://dashscope.aliyuncs.com
    models: [wanx-v1]
```

## PR Breakdown — 22 PRs

Each PR is self-contained, shippable, and testable on its own. PR 0 is the only prerequisite.

---

### Phase 0: Foundation

#### PR 0: Provider protocol seam + config schema
- Extend `EngineFormat` from `Literal["openai", "anthropic"]` to include new dialects
- Add `provider` field to `EngineSpec` (optional, selects extension layer)
- Add `ProviderAdapter` protocol in `engine/protocol.py` — the seam for provider-specific field translation
- Wire `RoutedEngine` / `HTTPEngine` to pick adapters by provider
- Config schema validation for the new fields
- **Files:** `engine/protocol.py`, `engine/dialect.py`, `engine/http_engine.py`, `config/schema.py`
- **Size:** ~150 lines Python
- **Depends on:** nothing (this is the skeleton)

---

### Phase 1: OpenAI-compatible chat extensions (5 PRs, all independent of each other)

Each is a single provider file + config + tests. They extend the existing OpenAI dialect with provider-specific fields extracted from OpenCode's adapters.

#### PR 1: Alibaba (Qwen/DashScope)
- `engine/providers/alibaba.py`
- Fields: `enable_thinking`, `thinking_budget`, `preserve_thinking`, `clear_thinking`, `enable_search`, `search_options`, `repetition_penalty`, `parallel_tool_calls`, `top_k`
- Source: OpenCode `alibaba-chat.ts` (3.6 KB)
- **Size:** ~80 lines Python
- **Depends on:** PR 0

#### PR 2: Zai (GLM)
- `engine/providers/zai.py`
- Fields: `thinking.type` (enabled/disabled), `tool_stream` (model-version-gated: GLM-4.6+), `do_sample`, `response_format`, `request_id`, `user_id`
- Source: OpenCode `zai-chat.ts` (2.6 KB)
- **Size:** ~60 lines Python
- **Depends on:** PR 0

#### PR 3: Venice
- `engine/providers/venice.py`
- Venice's OpenAI-compat extensions (larger adapter, more quirks)
- Source: OpenCode `venice-chat.ts` (12.7 KB)
- **Size:** ~100 lines Python
- **Depends on:** PR 0

#### PR 4: OpenRouter
- `engine/providers/openrouter.py`
- `reasoning.*` detail replay (OpenRouter's `reasoning.text`/`reasoning.summary`/`reasoning.encrypted` entries), provider routing headers, cost reporting via `ReportedBilling`
- Source: OpenCode `open-responses.ts` + OpenRouter bits in `shared.ts`
- **Size:** ~120 lines Python
- **Depends on:** PR 0

#### PR 5: xAI (Grok)
- `engine/providers/xai.py`
- xAI's chat extensions
- Source: OpenCode `xai-responses.ts`
- **Size:** ~60 lines Python
- **Depends on:** PR 0

---

### Phase 2: Non-OpenAI chat dialects (3 PRs, independent of each other)

Bigger — completely different wire formats, not just field additions.

#### PR 6: Google Gemini
- `engine/gemini.py`
- Full translation: `generateContent` REST, `contents`/`parts` message shape, `functionCall`/`functionResponse` tool encoding, `thoughtSignature` replay, thinking levels (`minimal`/`low`/`medium`/`high`), `inlineData` for images, model-version-gated `functionCall.id` omission
- Source: OpenCode `gemini.ts` — the biggest single adapter
- **Size:** ~300 lines Python
- **Depends on:** PR 0

#### PR 7: Cohere
- `engine/cohere.py`
- Cohere v2 chat: different SSE events (`message-start`, `content-start`, `content-delta`), different message shapes, `tool_plan`, thinking blocks, `TokenCounts` usage
- Source: OpenCode `cohere-chat.ts` (13.8 KB)
- **Size:** ~200 lines Python
- **Depends on:** PR 0

#### PR 8: Mistral
- `engine/mistral.py`
- Mistral's chat format (largest adapter in OpenCode, lots of edge cases)
- Source: OpenCode `mistral-chat.ts` (27 KB)
- **Size:** ~250 lines Python
- **Depends on:** PR 0

---

### Phase 3: Image generation (3 PRs)

New seam: `MediaEngine` protocol alongside `Engine`.

#### PR 9: Media protocol seam
- `src/airlie/media/protocol.py` — `MediaEngine` Protocol with `generate_image`, `poll_status`, `download_result`
- `src/airlie/media/types.py` — `ImageRequest`, `ImageResult`, `VideoRequest`, `VideoResult`
- Config schema: `media_engines` section
- Tool surface: `generate_image` tool that roles can call
- **Size:** ~200 lines Python
- **Depends on:** nothing (parallel to Phase 1/2)

#### PR 10: Image providers — Alibaba, MiniMax, xAI
- `media/providers/alibaba.py` — `/services/aigc/multimodal-generation/generation`, `output.choices[].message.content[].image`
- `media/providers/minimax_image.py` — async job model with status polling
- `media/providers/xai_image.py` — xAI image generation
- Source: OpenCode `alibaba-images.ts`, `minimax-images.ts`, `xai-images.ts`
- **Size:** ~150 lines Python total
- **Depends on:** PR 9

#### PR 11: Image providers — OpenAI, Google, Meta, Cloudflare
- `media/providers/openai_image.py` — DALL-E / GPT-image
- `media/providers/google_image.py` — Imagen via `generateContent`
- `media/providers/meta_image.py` — Meta image generation
- `media/providers/cloudflare_image.py` — Cloudflare Workers AI image
- Source: OpenCode `openai-images.ts`, `google-images.ts`, `meta-images.ts`, `cloudflare-workers-ai-images.ts`
- **Size:** ~150 lines Python total
- **Depends on:** PR 9

---

### Phase 4: Video generation (2 PRs)

#### PR 12: Video providers — MiniMax, Seedance
- `media/providers/minimax_video.py` — async job: submit → poll `STATUS_PATH` → download; `task_id` token model
- `media/providers/seedance.py` — Seedance video
- Source: OpenCode `minimax-video.ts` (10.8 KB), `seedance-video.ts` (11.7 KB)
- **Size:** ~200 lines Python total
- **Depends on:** PR 9

#### PR 13: Video providers — xAI, OpenRouter, Google
- `media/providers/xai_video.py`
- `media/providers/openrouter_video.py`
- `media/providers/google_video.py` (via `google-interactions-video.ts`)
- Source: OpenCode `xai-video.ts`, `openrouter-video.ts`, `google-interactions-video.ts`
- **Size:** ~200 lines Python total
- **Depends on:** PR 9

---

### Phase 5: Speech & transcription (3 PRs)

#### PR 14: Speech providers — ElevenLabs, Deepgram, Cartesia
- `media/providers/elevenlabs_speech.py`
- `media/providers/deepgram_speech.py`
- `media/providers/cartesia_speech.py`
- Source: OpenCode `elevenlabs-speech.ts`, `deepgram-speech.ts`, `cartesia-speech.ts`
- **Size:** ~200 lines Python total
- **Depends on:** PR 9

#### PR 15: Transcription providers — Deepgram, AssemblyAI, OpenAI, Google
- `media/providers/deepgram_transcription.py`
- `media/providers/assemblyai_transcription.py`
- `media/providers/openai_transcription.py`
- `media/providers/google_transcription.py`
- Source: OpenCode `deepgram-transcription.ts`, `assemblyai-transcription.ts`, `openai-transcription.ts`, `google-transcription.ts`
- **Size:** ~200 lines Python total
- **Depends on:** PR 9

#### PR 16: Remaining speech/transcription — OpenAI speech, Google speech, xAI speech
- `media/providers/openai_speech.py`
- `media/providers/google_speech.py`
- `media/providers/xai_speech.py`
- Source: OpenCode `openai-speech.ts`, `google-speech.ts`, `xai-speech.ts`
- **Size:** ~150 lines Python total
- **Depends on:** PR 9

---

### Phase 6: Embeddings (1 PR)

#### PR 17: Embedding providers — OpenAI, Google, Google Vertex
- `media/providers/openai_embeddings.py`
- `media/providers/google_embeddings.py` (via `google-embed-content.ts`)
- `media/providers/google_vertex_embeddings.py` (via `google-vertex-predict-embeddings.ts`)
- Source: OpenCode `openai-embeddings.ts`, `google-embed-content.ts`, `google-vertex-predict-embeddings.ts`
- **Size:** ~100 lines Python total
- **Depends on:** PR 9

---

### Phase 7: Decisions & cloud providers (2 PRs)

#### PR 18: Decision providers — Cloudflare, Google
- `engine/providers/cloudflare_decisions.py`
- `engine/providers/google_decisions.py`
- Source: OpenCode `cloudflare-run-decisions.ts`, `google-decisions.ts`
- **Size:** ~80 lines Python total
- **Depends on:** PR 0

#### PR 19: AWS Bedrock
- `engine/bedrock.py` — Converse API, event-stream framing
- `engine/providers/bedrock_event_stream.py`
- Source: OpenCode `bedrock-converse.ts`, `bedrock-event-stream.ts`
- **Size:** ~200 lines Python
- **Depends on:** PR 0

---

### Phase 8: Integration & polish (2 PRs)

#### PR 20: Provider catalog + docs
- `config/providers.yaml` — a catalog of known providers with base URLs, auth patterns, capabilities
- Update `config/models.yaml` to show how to declare models across providers
- Update README with provider setup guide
- **Depends on:** all provider PRs

#### PR 21: End-to-end tests + `task doctor` integration
- Contract tests for each provider adapter (mocked HTTP)
- `task doctor` probes each configured provider
- Integration test: role using an Alibaba model end-to-end
- **Depends on:** all provider PRs

---

## Dependency graph

```
PR 0 (seam)
├── PR 1 (Alibaba)     ─┐
├── PR 2 (Zai)          │
├── PR 3 (Venice)       ├── Phase 1: all independent, can ship in any order
├── PR 4 (OpenRouter)   │
├── PR 5 (xAI)         ─
├── PR 6 (Gemini)       ─┐
├── PR 7 (Cohere)       ├── Phase 2: all independent
├── PR 8 (Mistral)      ─
└── PR 18 (Decisions)   │
    PR 19 (Bedrock)     ─┘

PR 9 (media seam)  ← independent of PR 0, can start in parallel
├── PR 10 (Alibaba/MiniMax/xAI images)
├── PR 11 (OpenAI/Google/Meta/CF images)
├── PR 12 (MiniMax/Seedance video)
├── PR 13 (xAI/OpenRouter/Google video)
├── PR 14 (ElevenLabs/Deepgram/Cartesia speech)
├── PR 15 (Deepgram/AssemblyAI/OpenAI/Google transcription)
├── PR 16 (OpenAI/Google/xAI speech)
└── PR 17 (embeddings)

PR 20 (catalog + docs) ← after all provider PRs
PR 21 (tests + doctor) ← after all provider PRs
```

## Test strategy

Per the QA tier catalogue (`docs/wiki/qa`):
- **Unit tests** for each provider's field translation (mocked, no real HTTP)
- **Contract tests** for SSE event decoding and error classification
- **Integration tests** for the ones with real credentials available
- Each PR ships with its own tests — no "tests later"

## Open questions

1. **Media tool surface:** How do workflow nodes call `generate_image`? Is it a new tool kind, or does the existing `WORK` node gain a `media` output?
2. **Async job model for video:** MiniMax video uses submit → poll → download. Does this need a new workflow node kind, or can the existing `WORK` node handle it with a polling loop?
3. **Cost tracking:** OpenCode's adapters report per-request cost. Should airlie track this in `EngineStats`?
4. **Provider auth:** Most providers use API keys, but some (Google Vertex, AWS Bedrock) use OAuth/IAM. How does config handle this?