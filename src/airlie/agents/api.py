"""`/v1/agents`: the agents a person has — each a name, instructions and the role it starts from. The routes
are the shape the Agents screen needs (list, make, read, change, delete) and nothing else; the work an agent
does happens in a chat that @names it."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from airlie.agents.store import AgentNotFound, AgentStore


class CreateAgent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    description: str = ""
    instructions: str = ""
    role: str = ""
    model: str = ""
    max_conversations: int = Field(default=1, ge=1, le=10)


class ChangeAgent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str | None = None
    instructions: str | None = None
    role: str | None = None
    model: str | None = None
    max_conversations: int | None = Field(default=None, ge=1, le=10)


def agents_router(cfg: Any, store: AgentStore) -> APIRouter:
    """Every route is the signed-in person's own: an agent name is unique per person, and another person's
    agent is a 404 rather than a refusal."""
    router = APIRouter(prefix="/v1/agents", tags=["agents"])

    def owner_of(request: Request) -> str:
        """The signed-in person's id, or the 401 that stands in for it."""
        principal = getattr(request.state, "principal", None)
        if principal is None:
            raise HTTPException(401, "not signed in")
        return str(principal.user_id)

    def agent(request: Request, name: str) -> dict[str, Any]:
        """The agent, or the 404 for one the person does not have."""
        try:
            return store.get(owner_of(request), name).to_dict()
        except AgentNotFound as e:
            raise HTTPException(404, "no such agent") from e

    @router.get("")
    async def list_agents(request: Request) -> Any:
        return [a.to_dict() for a in store.all(owner_of(request))]

    @router.post("", status_code=201)
    async def create_agent(body: CreateAgent, request: Request) -> Any:
        owner = owner_of(request)
        if body.role and body.role not in cfg.roles:
            raise HTTPException(422, f"unknown role '{body.role}'; roles: {', '.join(sorted(cfg.roles))}")
        if body.model and body.model not in cfg.models:
            raise HTTPException(422, f"unknown model '{body.model}'; models: {', '.join(sorted(cfg.models))}")
        try:
            made = store.create(
                owner,
                body.name,
                description=body.description,
                instructions=body.instructions,
                role=body.role,
                model=body.model,
                max_conversations=body.max_conversations,
            )
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        return made.to_dict()

    @router.get("/{name}")
    async def get_agent(name: str, request: Request) -> Any:
        return agent(request, name)

    @router.patch("/{name}")
    async def change_agent(name: str, body: ChangeAgent, request: Request) -> Any:
        owner = owner_of(request)
        agent(request, name)  # a change of one that is not there is a 404
        if body.role is not None and body.role and body.role not in cfg.roles:
            raise HTTPException(422, f"unknown role '{body.role}'; roles: {', '.join(sorted(cfg.roles))}")
        if body.model is not None and body.model and body.model not in cfg.models:
            raise HTTPException(422, f"unknown model '{body.model}'; models: {', '.join(sorted(cfg.models))}")
        return store.update(
            owner,
            name,
            description=body.description,
            instructions=body.instructions,
            role=body.role,
            model=body.model,
            max_conversations=body.max_conversations,
        ).to_dict()

    @router.delete("/{name}", status_code=204)
    async def delete_agent(name: str, request: Request) -> None:
        try:
            store.delete(owner_of(request), name)
        except AgentNotFound as e:
            raise HTTPException(404, "no such agent") from e
        return None

    return router
