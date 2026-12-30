"""The companion surface: health ingest and the web identity, over `CompanionStore`.

Health samples stay opaque bytea, keyed `health:<export_id>` for the authenticated person —
the same shape the old `apple-db` `health_samples` table had, minus a second store. The
owner always comes from the request's principal, never from the body, and the shared admin
key cannot ingest: health belongs to a person, not to the operator's key.

A web request also records its identity (`channel="web"`, external id the airlie user id)
next to the Telegram rows the adapter writes, so both interfaces resolve to the same owner.
All store calls run in a thread: the store is synchronous psycopg inside an async app.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from airlie.auth.principal import Principal
from airlie.companion.store import Actor, CompanionStore

log = logging.getLogger("airlie.companion")
HEALTH_PREFIX = "health:"


def _person(request: Request) -> Principal:
    """The authenticated person, or a refusal: ingest is about a person, never the admin key."""
    principal = getattr(request.state, "principal", None)
    if principal is None:
        raise HTTPException(401, "not signed in")
    if principal.via == "api-key":
        raise HTTPException(403, "health ingest needs a person, not the admin key")
    return principal  # type: ignore[no-any-return]


def _require_store(store: CompanionStore | None) -> CompanionStore:
    if store is None:
        raise HTTPException(503, "companion is disabled")
    return store


async def _bind_web(store: CompanionStore, owner: str) -> None:
    """Record the web face of this owner beside its Telegram row; a failed bind is logged,
    never a reason to refuse the ingest the person asked for."""
    try:
        await asyncio.to_thread(store.bind, "web", owner, owner)
    except Exception:
        log.exception("web bind failed for %s", owner)


def companion_router(store: CompanionStore | None) -> APIRouter:
    """Mounted always; with `companion:` off every route answers 503 rather than vanishing."""
    router = APIRouter(tags=["companion"])

    @router.post("/v1/airlie/health/samples", status_code=201)
    async def ingest_sample(
        request: Request, export_id: str = Query(min_length=1, max_length=256)
    ) -> dict[str, Any]:
        """One health sample: the raw body as opaque bytes, keyed by its export id (re-ingesting
        the same id replaces it, as the old table's key did)."""
        principal = _person(request)
        dest = _require_store(store)
        if not export_id.strip() or "/" in export_id:
            raise HTTPException(400, "export_id must be a single non-empty segment")
        body = await request.body()
        if not body:
            raise HTTPException(400, "empty health sample")
        await _bind_web(dest, principal.user_id)
        await asyncio.to_thread(
            dest.put_memory, Actor(principal.user_id), f"{HEALTH_PREFIX}{export_id}", body
        )
        return {"owner": principal.user_id, "key": f"{HEALTH_PREFIX}{export_id}", "bytes": len(body)}

    @router.get("/v1/airlie/health/samples")
    async def list_samples(request: Request) -> dict[str, Any]:
        """The export ids this person has ingested, in key order."""
        principal = _person(request)
        dest = _require_store(store)
        keys = await asyncio.to_thread(dest.memory_keys, Actor(principal.user_id))
        return {"samples": [key[len(HEALTH_PREFIX) :] for key in keys if key.startswith(HEALTH_PREFIX)]}

    @router.get("/v1/airlie/companion/identity")
    async def identity(request: Request) -> dict[str, Any]:
        """The web identity the store resolves for this person, recorded by an ingest above."""
        principal = _person(request)
        dest = _require_store(store)
        owner = await asyncio.to_thread(dest.resolve, "web", principal.user_id)
        if owner is None:
            raise HTTPException(404, "no web identity bound yet; ingest a health sample first")
        return {"channel": "web", "external_id": principal.user_id, "owner": owner}

    return router
