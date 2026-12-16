"""HTTPEngine: the Engine seam over an HTTP inference server.

The engine's dialect picks the wire: ``openai`` posts Chat Completions to ``{base_url}/chat/completions``;
``anthropic`` posts Messages to ``{root}/v1/messages`` (``airlie.engine.anthropic`` translates the request and
the reply, stream included). Everything above the wire is the same.

A ``provider`` adapter (see ``airlie.engine.providers``) layers provider-specific fields on top of
the base dialect. The adapter is selected by the ``provider`` field in EngineSpec and applied in
``_body`` before the request goes on the wire.
"""

from __future__ import annotations

import json
import re as _re
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import httpx

from airlie.config import RoleSpec
from airlie.engine.anthropic import (
    anthropic_headers,
    from_anthropic_message_response,
    messages_url,
    models_url,
    openai_sse_from_anthropic,
    to_anthropic_messages_body,
    tune_anthropic_request,
)
from airlie.engine.dialect import Dialect, thinking_fields
from airlie.engine.protocol import OnToken, ProviderAdapter
from airlie.engine.providers import get_adapter
from airlie.engine.sse import iter_sse
from airlie.engine.types import (
    EngineCapabilities,
    EngineError,
    EngineHealth,
    EngineStats,
    FinishReason,
    GenRequest,
    GenResult,
    Message,
    ModelState,
    TokenEvent,
    ToolCall,
)

YES_NO_SYSTEM = "Answer with exactly one word: YES or NO."
HTTP_POST = "POST"  # a module constant: httpx upper-cases the method, so "post" would be an equivalent mutant

_THINK_OPEN = _re.compile(r"<think(?:ing)?>", _re.IGNORECASE)
_THINK_CLOSE = _re.compile(r"</think(?:ing)?>", _re.IGNORECASE)


class _TaggedThinkParser:
    """Splits <think>/<thinking> tags out of plain content when the server sends no structured reasoning.

    Stateful across deltas: the parser buffers any incomplete tag across chunk boundaries so a tag that
    spans two SSE frames is still recognised. Call feed(delta) for each content delta; it returns
    (reasoning, answer) tuples — both may be empty strings."""

    def __init__(self) -> None:
        self._in_think = False
        self._buf = ""

    def feed(self, delta: str) -> tuple[str, str]:
        self._buf += delta
        reasoning_parts: list[str] = []
        answer_parts: list[str] = []
        while self._buf:
            if self._in_think:
                m = _THINK_CLOSE.search(self._buf)
                if m:
                    reasoning_parts.append(self._buf[: m.start()])
                    self._buf = self._buf[m.end() :]
                    self._in_think = False
                else:
                    # emit everything except a possible partial tag at the end
                    safe = _safe_prefix(self._buf)
                    reasoning_parts.append(safe)
                    self._buf = self._buf[len(safe) :]
                    if self._buf:
                        break  # wait for more data to resolve the partial tag
            else:
                m = _THINK_OPEN.search(self._buf)
                if m:
                    answer_parts.append(self._buf[: m.start()])
                    self._buf = self._buf[m.end() :]
                    self._in_think = True
                else:
                    safe = _safe_prefix(self._buf)
                    answer_parts.append(safe)
                    self._buf = self._buf[len(safe) :]
                    if self._buf:
                        break
        return "".join(reasoning_parts), "".join(answer_parts)


def _safe_prefix(buf: str) -> str:
    """Return the longest prefix of buf that contains no incomplete tag open at the end.

    An incomplete tag is a suffix that is a prefix of <think>, <thinking>, </think>, or </thinking>."""
    for tag in ("<think>", "</think>", "<thinking>", "</thinking>"):
        for i in range(1, len(tag)):
            if buf.endswith(tag[:i]):
                return buf[: len(buf) - i]
    return buf


_THINKING_REQUIRED_RE = _re.compile(r"enable_thinking.*(restricted to|must be true)", _re.IGNORECASE)


def _is_thinking_required_error(msg: str) -> bool:
    """True when the server rejected the request because thinking must be on."""
    return bool(_THINKING_REQUIRED_RE.search(msg))


# None is falsy too (bool(None) is False), so the value is equivalent to False for the wire.
_THINKING_OFF = False  # pragma: no mutate


class HTTPEngine:
    capabilities = EngineCapabilities(batching=True, prefix_cache=True, logprobs=False, native_tools=True)

    def __init__(
        self,
        base_url: str,
        passthru_name_for_role: Callable[[str], str],
        role_spec_for: Callable[[str], RoleSpec],
        *,
        api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 600.0,
        dialect: Dialect = "openai",
        provider: str | None = None,
    ) -> None:
        self.capabilities = EngineCapabilities(
            batching=True,
            prefix_cache=True,
            logprobs=False,
            native_tools=True,
        )
        self.base_url = base_url.rstrip("/")
        self._root = self.base_url.removesuffix("/v1")
        self._passthru = passthru_name_for_role
        self._role = role_spec_for
        self._dialect: Dialect = dialect
        self._provider = provider
        # Look up the provider adapter if one is named. The adapter is a pure-function
        # translator that adds provider-specific fields on top of the base dialect.
        self._adapter: ProviderAdapter | None = get_adapter(provider) if provider else None
        if dialect == "anthropic":
            self._headers = anthropic_headers(api_key)
        else:
            self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._transport = transport
        self._timeout = timeout_s
        self._client: httpx.AsyncClient | None = None
        self._stats = EngineStats()
        self._cancelled: set[str] = set()
        self._live: dict[str, httpx.Response] = {}

    # ---- lifecycle ----
    def _c(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                headers=self._headers,
                timeout=httpx.Timeout(self._timeout, connect=10.0),
                transport=self._transport,
            )
        return self._client

    async def start(self) -> None:
        self._c()

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def health(self) -> EngineHealth:
        if self._dialect == "anthropic":
            return await self._anthropic_health()
        try:
            h = await self._c().get(f"{self._root}/health")
            m = await self._c().get(f"{self.base_url}/models")
        except httpx.HTTPError as e:
            return EngineHealth(ok=False, models={}, detail=f"{type(e).__name__}: {e}")
        ok = h.status_code == 200 and m.status_code == 200
        models: dict[str, ModelState] = {}
        if m.status_code == 200:
            models = _models_of(m)
        detail = ""  # pragma: no mutate  (None is just as falsy for the fallback below)
        hj = _json_object(h) if h.status_code == 200 else None
        if hj is not None:  # a server that reports more than a bare 200 gets its status and engine named
            engine = hj.get("engine_type") or (
                f"loaded_model={hj['loaded_model']}" if hj.get("loaded_model") else "?"
            )
            detail = f"{hj.get('status', '?')} engine={engine}"
        return EngineHealth(ok=ok, models=models, detail=detail or f"health {h.status_code}")

    async def _anthropic_health(self) -> EngineHealth:
        """Anthropic has no /health: the server is up when its key may list models."""
        try:
            m = await self._c().get(models_url(self.base_url))
        except httpx.HTTPError as e:
            return EngineHealth(ok=False, models={}, detail=f"{type(e).__name__}: {e}")
        if m.status_code != 200:
            return EngineHealth(
                ok=False, models={}, detail=f"models {m.status_code}: {_error_text(m.content)}"
            )
        return EngineHealth(ok=True, models=_models_of(m), detail="models 200")

    def _url(self) -> str:
        if self._dialect == "anthropic":
            return messages_url(self.base_url)
        return f"{self.base_url}/chat/completions"

    # ---- generation ----
    def _body(self, req: GenRequest, *, stream: bool) -> dict[str, Any]:
        spec = self._role(req.role)
        thinking = spec.thinking if req.thinking is None else req.thinking
        wire_messages = [_wire_message(m) for m in req.messages]
        body: dict[str, Any] = {
            "model": self._passthru(req.role),
            "messages": wire_messages,
            "stream": stream,
            "max_tokens": req.max_tokens,
            "temperature": req.sampling.temperature,
            "top_p": req.sampling.top_p,
            "top_k": req.sampling.top_k,
            "min_p": req.sampling.min_p,
            "presence_penalty": req.sampling.presence_penalty,
        }
        fields = thinking_fields(
            dialect=self._dialect,
            thinking=bool(thinking),
            budget=spec.thinking_budget,
            chat_template_kwargs=spec.chat_template_kwargs,
            tools=bool(req.tools),
        )
        body.update(fields)
        if req.sampling.repetition_penalty != 1.0:
            body["repetition_penalty"] = req.sampling.repetition_penalty
        if stream:
            body["stream_options"] = {"include_usage": True}
        if req.stop:
            body["stop"] = req.stop
        if req.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in req.tools
            ]
            body["tool_choice"] = "auto"
        if self._dialect == "anthropic":
            body = tune_anthropic_request(
                to_anthropic_messages_body(body), thinking=bool(thinking), budget=spec.thinking_budget
            )
        # Apply provider-specific augmentation if an adapter is registered.
        # This adds fields like Alibaba's enable_thinking, Zai's tool_stream, etc.
        if self._adapter is not None:
            body = self._adapter.augment_body(
                body,
                thinking=bool(thinking),
                budget=spec.thinking_budget,
                model=str(body.get("model", "")),
            )
        return body

    async def generate(self, req: GenRequest, on_token: OnToken | None = None) -> GenResult:
        if req.request_id in self._cancelled:
            self._cancelled.discard(req.request_id)
            return GenResult("", "", [], "cancelled", 0, 0, raw_finish="cancelled")
        self._stats.requests += 1
        text: list[str] = []
        reasoning: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        finish = "stop"
        prompt_tokens = completion_tokens = 0
        cached: int | None = None
        accepted: int | None = None
        drafts: int | None = None
        t0 = time.monotonic()
        t_first: float | None = None  # pragma: no mutate  ("" is just as falsy)
        t_last = t0
        think_parser = _TaggedThinkParser()
        structured_reasoning = False
        try:
            async with self._c().stream(HTTP_POST, self._url(), json=self._body(req, stream=True)) as r:
                self._live[req.request_id] = r
                if r.status_code != 200:
                    raise EngineError(f"engine returned {r.status_code}: {_error_text(await r.aread())}")
                wire = r.aiter_bytes()
                if self._dialect == "anthropic":
                    wire = openai_sse_from_anthropic(wire)
                async for frame in iter_sse(wire):
                    if req.request_id in self._cancelled:
                        finish = "cancelled"
                        break
                    timings = frame.get("timings")  # mlx-vlm: draft counts, null without a drafter
                    if isinstance(timings, dict):
                        if isinstance(timings.get("draft_n_accepted"), int | float):
                            accepted = int(timings["draft_n_accepted"])
                        if isinstance(timings.get("draft_n"), int | float):
                            drafts = int(timings["draft_n"])
                    usage = frame.get("usage")
                    if isinstance(usage, dict):
                        prompt_tokens = int(usage.get("prompt_tokens") or prompt_tokens)
                        completion_tokens = int(usage.get("completion_tokens") or completion_tokens)
                        details = usage.get("prompt_tokens_details")
                        if isinstance(details, dict) and details.get("cached_tokens") is not None:
                            cached = int(details["cached_tokens"])
                    for choice in frame.get("choices") or []:
                        delta = choice.get("delta") or {}
                        now = time.monotonic()
                        if rc := delta.get("reasoning_content") or delta.get(
                            "reasoning"
                        ):  # mlx-vlm sends both, same text
                            t_first = t_first or now
                            t_last = now
                            structured_reasoning = True
                            reasoning.append(rc)
                            if on_token:
                                on_token(TokenEvent(text=rc, reasoning=True))
                        if c := delta.get("content"):
                            t_first = t_first or now
                            t_last = now
                            if structured_reasoning:
                                text.append(c)
                                if on_token:
                                    on_token(TokenEvent(text=c))
                            else:
                                r_txt, a_txt = think_parser.feed(c)
                                if r_txt:
                                    reasoning.append(r_txt)
                                    if on_token:
                                        on_token(TokenEvent(text=r_txt, reasoning=True))
                                if a_txt:
                                    text.append(a_txt)
                                    if on_token:
                                        on_token(TokenEvent(text=a_txt))
                        for tc in delta.get("tool_calls") or []:
                            t_first = t_first or now
                            t_last = now
                            idx = int(tc.get("index") or 0)
                            slot = calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            fn = tc.get("function") or {}
                            if tc.get("id"):
                                if slot["id"] and str(tc["id"]) != slot["id"]:
                                    # a finished call re-sent under a new id: keep it once
                                    slot["arguments"] = ""
                                slot["id"] = slot["id"] or str(tc["id"])
                            if fn.get("name"):
                                slot["name"] = str(fn["name"])
                            if fn.get("arguments"):  # fragments, in order (a value may well start with "{")
                                slot["arguments"] += str(fn["arguments"])
                        if choice.get("finish_reason"):
                            finish = str(choice["finish_reason"])
        except EngineError as e:
            self._stats.errors += 1
            if _is_thinking_required_error(str(e)):
                # Retry once with thinking forced on (mirrors Qwen Code's isRequiredThinkingError path).
                retry_req = replace(req, thinking=True)
                return await self._generate_with_think_retry(retry_req, on_token)
            raise EngineError(str(e), partial_text="".join(text)) from e
        except httpx.HTTPError as e:
            self._stats.errors += 1
            raise EngineError(f"{type(e).__name__}: {e}", partial_text="".join(text)) from e
        finally:
            self._live.pop(req.request_id, None)
            self._cancelled.discard(req.request_id)
        tool_calls = [
            ToolCall(id=v["id"], name=v["name"], arguments=v["arguments"]) for _, v in sorted(calls.items())
        ]
        if tool_calls and finish != "cancelled":
            finish = "tool_calls"
        self._stats.tokens_out += completion_tokens
        ttft_ms = ((t_first or t_last) - t0) * 1000.0
        span = max(t_last - (t_first or t_last), 1e-6)
        return GenResult(
            text="".join(text),
            reasoning="".join(reasoning),
            tool_calls=tool_calls,
            finish_reason=_finish(finish),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached,
            accepted_draft_tokens=accepted,
            draft_tokens=drafts,
            ttft_ms=ttft_ms,
            decode_tps=(completion_tokens / span) if completion_tokens > 1 else 0.0,
            raw_finish=finish,
        )

    async def _generate_with_think_retry(self, req: GenRequest, on_token: OnToken | None) -> GenResult:
        """Retry a generation with thinking forced on after a thinking-required 4xx."""
        return await self.generate(req, on_token)

    async def cancel(self, request_id: str) -> None:
        self._cancelled.add(request_id)
        r = self._live.get(request_id)
        if r is not None:
            await r.aclose()

    async def yes_no(self, role: str, messages: list[Message]) -> tuple[float, float]:
        msgs = [Message(role="system", content=YES_NO_SYSTEM), *[m for m in messages if m.role != "system"]]
        body = {
            "model": self._passthru(role),
            "messages": [_wire_message(m) for m in msgs],
            "stream": False,
            "max_tokens": 3,
            "temperature": 0.0,
            **thinking_fields(
                dialect=self._dialect,
                thinking=_THINKING_OFF,
                budget=None,
                chat_template_kwargs={},
            ),
        }
        if self._dialect == "anthropic":
            body = to_anthropic_messages_body(body)
        self._stats.requests += 1
        try:
            r = await self._c().post(self._url(), json=body)
        except httpx.HTTPError as e:
            self._stats.errors += 1
            raise EngineError(f"{type(e).__name__}: {e}") from e
        if r.status_code != 200:
            self._stats.errors += 1
            raise EngineError(f"engine returned {r.status_code}: {_error_text(r.content)}")
        reply = r.json()
        if self._dialect == "anthropic":
            reply = from_anthropic_message_response(reply)
        content = str(reply["choices"][0]["message"].get("content") or "")
        word = content.strip().upper().lstrip("*\"'").split()
        if word and word[0].startswith("YES"):
            return 1.0, 0.0
        if word and word[0].startswith("NO"):
            return 0.0, 1.0
        raise EngineError(f"yes_no: role '{role}' answered {content!r}, not YES/NO")

    def stats(self) -> EngineStats:
        return self._stats


def _json_object(r: httpx.Response) -> dict[str, Any] | None:
    """The reply's JSON object; None for an empty or non-JSON body (a bare ``200 OK`` health)."""
    try:
        obj = r.json()
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _models_of(r: httpx.Response) -> dict[str, ModelState]:
    models: dict[str, ModelState] = {}
    for x in (_json_object(r) or {}).get("data") or []:
        # a server may list models it has not loaded and flag the resident one
        models[str(x.get("id"))] = "ready" if x.get("loaded", True) else "lazy"
    return models


def _finish(raw: str) -> FinishReason:
    if raw in ("length", "tool_calls", "cancelled"):  # anything else, "stop" included, is "stop"
        return raw  # type: ignore[return-value]
    return "stop"


def _wire_message(m: Message) -> dict[str, Any]:
    content: Any = m.content
    if m.parts:
        content = [
            {"type": "text", "text": p.text}
            if p.type == "text"
            else {"type": "image_url", "image_url": {"url": p.url}}
            for p in m.parts
        ]
    d: dict[str, Any] = {"role": m.role, "content": content}
    if m.name:
        d["name"] = m.name
    if m.tool_call_id:
        d["tool_call_id"] = m.tool_call_id
    if m.tool_calls:
        d["tool_calls"] = [
            {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
            for c in m.tool_calls
        ]
    return d


def _error_text(raw: bytes) -> str:
    try:
        obj = json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")[:300]  # pragma: no mutate  (codec names are case-insensitive)
    if isinstance(obj, dict):
        if isinstance(obj.get("error"), dict):
            return str(obj["error"].get("message", obj["error"]))
        if "detail" in obj:
            return str(obj["detail"])
    return str(obj)[:300]
