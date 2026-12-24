"""`/v1/squads`: the squads a person has, each with its members and its task list. A squad is a leader and
the agents it hands work to, so the routes are the shape that screen needs — make one, add who is on it, add
and move its tasks — and nothing else."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from airlie.config.schema import AirlieConfig
from airlie.engine.protocol import Engine
from airlie.squads.runner import SquadRunner
from airlie.squads.store import SquadNotFound, SquadStore, TaskNotFound, TaskStatus
from airlie.tools.protocol import ToolContext


class CreateSquad(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    leader: str = Field(min_length=1, max_length=64)
    description: str = ""


class ChangeSquad(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leader: str | None = Field(default=None, min_length=1, max_length=64)
    description: str | None = None


class AddMember(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)


class AddTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=1, max_length=300)
    description: str = ""
    active_form: str = ""


class ChangeTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str | None = None
    description: str | None = None
    active_form: str | None = None
    status: TaskStatus | None = None
    assignee: str | None = None
    blocked_by: list[str] | None = None


class RunSquad(BaseModel):
    model_config = ConfigDict(extra="forbid")
    brief: str = Field(min_length=1, max_length=2000)


def squads_router(cfg: AirlieConfig, store: SquadStore, engine_for: Callable[[str], Engine]) -> APIRouter:
    """Every route is the signed-in person's own: a squad name is unique per person, and another person's
    squad is a 404 rather than a refusal."""
    router = APIRouter(prefix="/v1/squads", tags=["squads"])

    def owner_of(request: Request) -> str:
        """The signed-in person's id, or the 401 that stands in for it."""
        principal = getattr(request.state, "principal", None)
        if principal is None:
            raise HTTPException(401, "not signed in")
        return str(principal.user_id)

    def squad(request: Request, name: str) -> dict[str, Any]:
        """The squad, or the 404 for one the person does not have."""
        try:
            return store.get(owner_of(request), name).to_dict()
        except SquadNotFound as e:
            raise HTTPException(404, "no such squad") from e

    @router.get("")
    async def list_squads(request: Request) -> Any:
        return [s.to_dict() for s in store.all(owner_of(request))]

    @router.post("", status_code=201)
    async def create_squad(body: CreateSquad, request: Request) -> Any:
        owner = owner_of(request)
        try:
            squad = store.create(owner, body.name, leader=body.leader, description=body.description)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        return squad.to_dict()

    @router.get("/{name}")
    async def get_squad(name: str, request: Request) -> Any:
        return squad(request, name)

    @router.patch("/{name}")
    async def change_squad(name: str, body: ChangeSquad, request: Request) -> Any:
        owner = owner_of(request)
        try:
            return store.update(owner, name, leader=body.leader, description=body.description).to_dict()
        except SquadNotFound as e:
            raise HTTPException(404, "no such squad") from e

    @router.delete("/{name}", status_code=204)
    async def delete_squad(name: str, request: Request) -> None:
        store.delete(owner_of(request), name)
        return None

    @router.post("/{name}/members", status_code=201)
    async def add_member(name: str, body: AddMember, request: Request) -> Any:
        owner = owner_of(request)
        try:  # a member of a squad that is not there is a 404
            store.add_member(owner, name, body.name)
        except SquadNotFound as e:
            raise HTTPException(404, "no such squad") from e
        return store.get(owner, name).to_dict()

    @router.delete("/{name}/members/{member}", status_code=204)
    async def remove_member(name: str, member: str, request: Request) -> None:
        try:
            store.remove_member(owner_of(request), name, member)
        except SquadNotFound as e:
            raise HTTPException(404, "no such squad") from e
        return None

    @router.post("/{name}/tasks", status_code=201)
    async def add_task(name: str, body: AddTask, request: Request) -> Any:
        owner = owner_of(request)
        try:
            task = store.add_task(
                owner, name, body.subject, description=body.description, active_form=body.active_form
            )
        except SquadNotFound as e:
            raise HTTPException(404, "no such squad") from e
        return task.to_dict()

    @router.patch("/{name}/tasks/{task_id}")
    async def change_task(name: str, task_id: str, body: ChangeTask, request: Request) -> Any:
        owner = owner_of(request)
        try:
            task = store.update_task(
                owner,
                name,
                task_id,
                subject=body.subject,
                description=body.description,
                active_form=body.active_form,
                status=body.status,
                assignee=body.assignee,
                blocked_by=body.blocked_by,
            )
        except (SquadNotFound, TaskNotFound) as e:
            raise HTTPException(404, "no such squad or task") from e
        return task.to_dict()

    @router.delete("/{name}/tasks/{task_id}", status_code=204)
    async def delete_task(name: str, task_id: str, request: Request) -> None:
        try:
            store.delete_task(owner_of(request), name, task_id)
        except (SquadNotFound, TaskNotFound) as e:
            raise HTTPException(404, "no such squad or task") from e
        return None

    @router.post("/{name}/run")
    async def run_squad(name: str, body: RunSquad, request: Request) -> Any:
        """Work the squad for one turn and report what each member did. A member whose engine cannot be
        reached reports that, rather than the route hanging."""
        owner = owner_of(request)
        squad(request, name)  # a run of a squad the person does not have is a 404
        report = await SquadRunner(cfg, engine_for, store).run(
            ToolContext(worktree=Path.cwd()), owner, name, body.brief
        )
        return {"ok": report.ok, "text": report.text}

    return router
