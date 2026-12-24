"""Pair, list, rename and revoke a person's Macs, and the socket each Mac dials."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from airlie.auth.api import LOCAL_ORIGIN
from airlie.auth.principal import Principal
from airlie.auth.store import AuthStore
from airlie.config.schema import AuthSpec
from airlie.devices.hub import DeviceHub
from airlie.devices.push import verify_push

CLAIM_PATH = "/v1/airlie/devices/claim"


def error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=80)
    public_key: str = Field(min_length=1, max_length=200)


class Rename(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)


def devices_router(store: AuthStore, hub: DeviceHub, auth: AuthSpec | None = None) -> APIRouter:
    router = APIRouter()
    cfg = auth or AuthSpec()

    def who(request: Request) -> Principal | None:
        return getattr(request.state, "principal", None)

    def rp_id(request: Request) -> str:
        if cfg.rp_id:
            return cfg.rp_id
        host = request.headers.get("host", "localhost")
        return host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0].lstrip("[")

    def origins(request: Request) -> list[str]:
        if cfg.origins:
            return list(cfg.origins)
        out = [f"https://{rp_id(request)}"]
        origin = request.headers.get("origin", "")
        if LOCAL_ORIGIN.match(origin):
            out.append(origin)
        return out

    @router.post("/v1/airlie/devices/pair", status_code=201)
    async def pair(request: Request) -> Any:
        principal = who(request)
        if principal is None or not principal.user_id:
            return error("not signed in", 401)
        code = store.make_device_pairing(principal.user_id)
        return {"code": code, "expires_in": 600}

    @router.post(CLAIM_PATH, status_code=201)
    async def claim(body: Claim, request: Request) -> Any:
        claimed = store.claim_device(body.code, body.name.strip(), body.public_key)
        if claimed is None:
            return error("that pairing code is gone", 404)
        device_id, token, user_id = claimed
        return {
            "id": device_id,
            "token": token,
            "user_id": user_id,
            "passkey": store.device_passkey(device_id),
            "rp_id": rp_id(request),
            "origins": origins(request),
        }

    @router.get("/v1/airlie/devices")
    async def list_devices(request: Request) -> Any:
        principal = who(request)
        if principal is None or not principal.user_id:
            return error("not signed in", 401)
        return [{**row, "online": hub.online(row["id"])} for row in store.devices(principal.user_id)]

    @router.patch("/v1/airlie/devices/{device_id}")
    async def rename(device_id: str, body: Rename, request: Request) -> Any:
        principal = who(request)
        if principal is None or not principal.user_id:
            return error("not signed in", 401)
        if not store.rename_device(principal.user_id, device_id, body.name.strip()):
            return error("no such device", 404)
        return {"id": device_id, "name": body.name.strip()}

    @router.delete("/v1/airlie/devices/{device_id}", status_code=204)
    async def revoke(device_id: str, request: Request) -> Response:
        principal = who(request)
        if principal is None or not principal.user_id:
            return error("not signed in", 401)
        if not store.revoke_device(principal.user_id, device_id):
            return error("no such device", 404)
        return Response(status_code=204)

    @router.get("/v1/airlie/pushes/{push_id}")
    async def push_detail(push_id: str, request: Request) -> Any:
        principal = who(request)
        found = store.push(push_id)
        if principal is None or found is None or found["user_id"] != principal.user_id:
            return error("no such push", 404)
        return {**found, "detail": json.loads(found["detail"])}

    @router.post("/v1/airlie/pushes/{push_id}/options")
    async def push_options(push_id: str, request: Request) -> Any:
        principal = who(request)
        found = store.push(push_id)
        if principal is None or found is None or found["user_id"] != principal.user_id:
            return error("no such push", 404)
        if not store.device_passkey(found["device_id"]):
            return error("no passkey was saved when this Mac was paired", 409)
        return {
            "challenge": found["challenge"],
            "rpId": rp_id(request),
            "userVerification": "required",
        }

    @router.post("/v1/airlie/pushes/{push_id}")
    async def push_approve(push_id: str, request: Request) -> Any:
        principal = who(request)
        found = store.push(push_id)
        if principal is None or found is None or found["user_id"] != principal.user_id:
            return error("no such push", 404)
        if found["state"] != "pending":
            return error("this push was already answered", 409)
        body = await request.json()
        detail = json.loads(found["detail"])
        origin = request.headers.get("origin", "")
        allowed = origins(request)
        if origin not in allowed:
            return error("the passkey did not sign this push; it waits at the Mac", 403)
        assertion = body.get("assertion") if isinstance(body.get("assertion"), dict) else {}
        saved = store.device_passkey(found["device_id"])
        if not verify_push(assertion, detail, saved, rp_id(request), origin):
            return error("the passkey did not sign this push; it waits at the Mac", 403)
        if not hub.online(found["device_id"]):
            return {"ok": False, "error": "the Mac is offline; the push waits"}
        kind = str(detail.get("kind") or "push")
        sent = await hub.call(
            found["device_id"],
            {
                "op": "pr" if kind == "pr" else "push",
                "chat": str(detail.get("chat") or ""),
                "repo": found["repo"],
                "push_id": push_id,
                "detail": detail,
                "assertion": assertion,
            },
        )
        if sent.get("ok"):
            store.set_push_state(push_id, "done")
        return {"ok": bool(sent.get("ok")), "error": sent.get("error") or ""}

    @router.websocket("/v1/airlie/devices/ws")
    async def socket(ws: WebSocket) -> None:
        header = ws.headers.get("authorization", "")
        token = header.removeprefix("Bearer ").strip() if header.startswith("Bearer ") else ""
        found = store.device_for_token(token) if token else None
        if found is None:
            await ws.close(code=4401)
            return
        device_id, _user_id, _name = found
        await ws.accept()
        await hub.attach(device_id, ws)
        try:
            await ws.send_json({"type": "hello", "device_id": device_id})
            while True:
                message = await ws.receive_json()
                if store.device_for_token(token) is None:
                    await ws.close(code=4401)
                    return
                if isinstance(message, dict):
                    hub.note(device_id, message)
                    if message.get("type") == "ping":
                        await ws.send_json({"type": "pong"})
        except WebSocketDisconnect:
            pass
        finally:
            await hub.detach(device_id, ws)

    return router
