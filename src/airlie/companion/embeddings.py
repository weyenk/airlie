"""The companion's vectorisation seam: `companion.embeddings` config in, vectors out.

The endpoint, key, model and width are deployment config, never code defaults — the model is
deployment-specific (oMLX names its embedder `Embedded`), and an empty `base_url` leaves vectors
unmade rather than fabricated: `embed` answers None and every caller falls back to the two lexical
branches, so a deployment without an embedding endpoint keeps working, just less semantically.

The task prefixes are EmbeddingGemma's (Google's card): the engines airlie talks to have no
task-prefix field on the wire, so the client prepends them itself — `task: search result | query: …`
for the query side, `title: … | text: …` for the stored-note side. Mixing the two sides silently
degrades recall; this module is the only place either prefix is written.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

import httpx

from airlie.config.schema import CompanionEmbeddingsSpec
from airlie.media.providers.openai_embeddings import OpenAIEmbeddingsEngine
from airlie.media.types import EmbeddingRequest, UnusableReply

TITLE_CHARS = 80
"""How much of a stored note becomes its `title:` prefix: the first line, capped."""


def query_prefix(text: str) -> str:
    """The query side of EmbeddingGemma's task prefixes."""
    return f"task: search result | query: {text}"


def stored_prefix(text: str) -> str:
    """The stored-note side: the note's first line as its title, capped, then the whole text."""
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return f"title: {first[:TITLE_CHARS]} | text: {text}"


class Embedder:
    """Vectors for the companion's knowledge, from the configured embeddings endpoint.

    The adapter is constructed here rather than looked up in the media registry: the registry's
    instance is built with a fixed default timeout, and `companion.embeddings.timeout_s` is this
    deployment's knob. Same class, same wire shape — the endpoint still travels on the request,
    because the registry binds one adapter per provider name at import."""

    def __init__(
        self,
        spec: CompanionEmbeddingsSpec,
        env: Mapping[str, str] | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._spec = spec
        self._env = os.environ if env is None else env
        self._engine = OpenAIEmbeddingsEngine(transport=transport, timeout_s=spec.timeout_s)

    @property
    def configured(self) -> bool:
        """Whether an endpoint exists to post to. False: vectors are left unmade, not fabricated."""
        return bool(self._spec.base_url.strip())

    def api_key(self) -> str:
        """The Bearer key from the env `api_key_env` names; empty sends no Authorization header."""
        name = self._spec.api_key_env.strip()
        return (self._env.get(name) or "").strip() if name else ""

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]] | None:
        """One vector per text, in input order; None when no endpoint is configured or nothing is
        asked for. A reply of any width other than `companion.embeddings.dims` is refused here —
        the store refuses it again at the write, and the same number checked at both boundaries is
        the point. A transport failure or a non-2xx answer raises as httpx raised it."""
        if not self.configured or not texts:
            return None
        prefixed = [query_prefix(t) if query else stored_prefix(t) for t in texts]
        result = await self._engine.embed(
            EmbeddingRequest(
                input=prefixed,
                model=self._spec.model,
                base_url=self._spec.base_url.strip(),
                api_key=self.api_key(),
            )
        )
        wrong = [len(vector) for vector in result.embeddings if len(vector) != self._spec.dims]
        if wrong:
            raise UnusableReply(
                f"the embeddings engine returned vectors of width {wrong[0]}, not the "
                f"companion.embeddings.dims ({self._spec.dims}) it was configured with"
            )
        return result.embeddings
