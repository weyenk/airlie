"""Repository chat sessions: one VM per chat (the thread's id is the session), registered with the resource
manager so it is held for a turn, stopped when idle and deleted with the chat. `open` makes the session ready
(host mirror, base commit, recipe, the VM's resource); `turn` holds the VM for one turn and seeds the code on
the first; `delete` and `adopt` are the thread's end and serve's restart. Nothing here runs on the host but
git in the mirror (airlie.boxes): the code runs in the VM."""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from airlie.boxes.images import Images
from airlie.boxes.mirror import Mirror
from airlie.boxes.protocol import BackendMissing, Box, BoxUnavailable, ConfirmationRequired, Network
from airlie.boxes.recipe import load_recipe
from airlie.boxes.transit import drop_worktree, repo_layout, seed, seed_worktree, worktree_unsaved
from airlie.chat.confirm import Confirmations, NeedsApproval
from airlie.chat.repo_tools import RepoChat
from airlie.chat.threads import Thread, ThreadStore
from airlie.config.schema import AirlieConfig
from airlie.engine.types import EngineError
from airlie.manager.core import Manager
from airlie.manager.vms import VMResource
from airlie.sources.access import Access, RepoAccess
from airlie.story.publish import Publisher, Runner
from airlie.tools.protocol import ToolContext

log = logging.getLogger("airlie.chat.repo_session")

DEFAULT_BASE = "main"
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/(?!-)[A-Za-z0-9_.-]+")
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_session: contextvars.ContextVar[str] = contextvars.ContextVar("airlie_repo_session", default="")
"""The session whose VM is being prepared: the image build's confirmation is that session's."""


Authorize = Callable[[str, str], Awaitable[Access | None]]
"""(person, repo): how the person may use the repository, or None."""
MayPush = Callable[[str, str], Awaitable[str | None]]
"""(person, repo): the refusal to push for them, or None."""


class NoAccess(EngineError):
    """The person may not use the repository (never could, or lost it since)."""


def valid_repo(repo: str) -> bool:
    return REPO.fullmatch(repo) is not None and ".." not in repo and not repo.endswith("/.")


def slug_of(thread_id: str) -> str:
    """A thread id (any text the client chose) as a name safe for a VM and a branch."""
    return hashlib.sha256(thread_id.encode()).hexdigest()[:12]


def repo_box_name(owner: str, repo: str) -> str:
    """The one Docker container that holds `owner`'s worktrees of `repo`."""
    return "airlie-repo-" + hashlib.sha256(f"{owner}\0{repo}".encode()).hexdigest()[:12]


def worktree_expired(
    *, pinned: bool, merged: bool, idle_s: float, idle_limit_s: float, unsaved: bool
) -> bool:
    """An unpinned worktree goes once its branch is merged, or once it has been idle past the limit, unless
    it holds work the host does not have."""
    if pinned or unsaved:
        return False
    return merged or idle_s >= idle_limit_s


def session_branch(thread_id: str) -> str:
    """The branch a repository chat's work goes on, in the VM and in the host's mirror."""
    return f"airlie/chat-{slug_of(thread_id)}"


def qualified(ref: str | None) -> str:
    """`ref` as the mirror knows it: a branch name is its remote-tracking branch; a commit or ref is as is."""
    ref = ref or DEFAULT_BASE
    if ref.startswith(("origin/", "refs/")) or _SHA.fullmatch(ref):
        return ref
    return f"origin/{ref}"


def build_confirm(confirmations: Confirmations) -> Callable[[str], bool]:
    """Images' `confirm`: the current session has a person's yes for building this recipe's image."""

    def confirm(key: str) -> bool:
        return confirmations.check(_session.get(), "build_image", {"key": key}) == "allowed"

    return confirm


class RepoSessions:
    def __init__(
        self,
        cfg: AirlieConfig,
        manager: Manager,
        *,
        images: Images,
        confirmations: Confirmations,
        mirror_for: Callable[[str, Access], Mirror],
        authorize: Authorize,
        may_push: MayPush,
        box_for: Callable[[str, str | None], Box],
        threads: ThreadStore,
        network_check: Callable[[Network], None] = lambda network: None,
        hub: Any = None,
        device_owner: Callable[[str], str | None] | None = None,
    ) -> None:
        """`mirror_for` gives each repository its own Mirror with its own Publisher (repo_mirrors), read from
        GitHub for a repository of the person's source and from a local checkout for an extra. `authorize`
        and `may_push` are the server's rule (RepoAccess.access, RepoAccess.may_push): `open` asks the first
        every time, even of a session already open, and the session's push and PR tools ask the second.
        `network_check` raises BoxUnavailable, with how to fix it, when the backend cannot give the VM the
        configured network (softnet missing)."""
        self._cfg = cfg
        self._manager = manager
        self._network_check = network_check
        self._repo_locks: dict[str, asyncio.Lock] = {}
        self._images = images
        self._confirmations = confirmations
        self._mirror_for = mirror_for
        self._authorize = authorize
        self._may_push = may_push
        self._box_for = box_for
        self._threads = threads
        self._chats: dict[str, RepoChat] = {}
        self._resources: dict[str, VMResource] = {}
        self._shared: dict[str, VMResource] = {}
        self._box_locks: dict[str, asyncio.Lock] = {}
        self._holding: set[str] = set()
        self._hub = hub
        self._device_owner = device_owner
        self._auth_store: Any = None

    # --- the VM's resource --------------------------------------------------------------------------------

    def _backend(self, thread: Thread) -> str:
        return thread.backend or self._cfg.boxes.backend

    def box_name(self, thread: Thread) -> str:
        """Docker: one container per person's repository. Other backends: one box per chat."""
        assert thread.repo is not None
        if self._backend(thread) == "docker":
            return repo_box_name(thread.owner, thread.repo)
        return f"airlie-chat-{slug_of(thread.id)}"

    def resource_name(self, thread: Thread) -> str:
        assert thread.repo is not None
        if self._backend(thread) == "docker":
            return f"vm:{repo_box_name(thread.owner, thread.repo)}"
        return f"vm:{thread.id}"

    def _resource(self, thread: Thread) -> VMResource:
        """The thread's box resource, registered with the manager once (a restart's `adopt` made it first).
        Docker chats of one person's repository share that repository's container."""
        found = self._resources.get(thread.id)
        if found is not None:
            return found
        assert thread.repo is not None
        # Use the thread's backend if set, otherwise fall back to the server default
        backend = self._backend(thread)
        name = self.box_name(thread)
        shared = self._shared.get(name) if backend == "docker" else None
        if shared is not None:
            self._resources[thread.id] = shared
            return shared
        box = self._box_for(name, backend)
        resource = VMResource(
            thread.id,
            thread.repo,
            box,
            self._cfg.boxes,
            image=lambda: self._image(thread.id),
            network=self._network,
        )
        resource.name = self.resource_name(thread)
        self._manager.add(resource)
        self._resources[thread.id] = resource
        if backend == "docker":
            self._shared[name] = resource
        return resource

    async def _image(self, thread_id: str) -> str:
        chat = self._chats.get(thread_id)
        if chat is None:
            resource = self._resources.get(thread_id)
            if resource is not None:
                chat = next((c for c in self._chats.values() if c.box is resource.box), None)
        if chat is None:
            raise EngineError("this chat's environment is not known yet: send a message to open it")
        token = _session.set(chat.session_id)
        try:
            return await self._images.ensure(chat.recipe, chat.repo)
        finally:
            _session.reset(token)

    async def _network(self) -> Network:
        return self._configured_network()

    def _configured_network(self) -> Network:
        spec = self._cfg.boxes.network
        return Network(spec.after_setup, tuple(spec.allow_hosts) if spec.after_setup == "allow_list" else ())

    # --- a session ------------------------------------------------------------------------------------------

    async def branches(self, user_id: str, repo: str) -> tuple[list[str], str]:
        """The branches of a repository this person may use, and the one a new chat starts on."""
        access = await self._authorize(user_id, repo)
        if access is None:
            raise NoAccess(f"you have no access to {repo}")
        mirror = self._mirror_for(repo, access)
        lock = self._repo_locks.setdefault(repo, asyncio.Lock())
        async with lock:
            await mirror.refresh()
            raw = await mirror.git("for-each-ref", "--format=%(refname:short)", "refs/remotes/origin")
            try:
                head = (await mirror.git("symbolic-ref", "-q", "refs/remotes/origin/HEAD")).strip()
            except Exception:
                head = ""
        names = sorted(
            {
                line.removeprefix("origin/")
                for line in raw.splitlines()
                if line.startswith("origin/") and not line.endswith("/HEAD")
            }
        )
        default = head.removeprefix("refs/remotes/origin/") if head else ""
        if default not in names:
            default = "main" if "main" in names else (names[0] if names else "main")
        return names, default

    async def open(self, thread: Thread) -> RepoChat:
        """The session of a repository chat, made ready: its VM registered, the base commit fixed (the first
        time) and the recipe read at it. Raises BoxUnavailable when Tart is missing (nothing has run yet), and
        MirrorError or RecipeError (EngineErrors naming the problem) for a repository that cannot be read, and
        NoAccess when the person may not use the repository (asked first, also of an open session)."""
        assert thread.kind == "repository" and thread.repo is not None
        if (thread.backend or "").startswith("dev-"):
            return await self._open_device(thread)
        repo, owner = thread.repo, thread.owner
        access = await self._authorize(owner, repo)
        if access is None:
            raise NoAccess(f"you have no access to {repo}")
        found = self._chats.get(thread.id)
        if found is not None:
            return found
        resource = self._resource(thread)
        await resource.box.exists()  # BoxUnavailable, with the install hint, when the backend is not there
        backend = thread.backend or self._cfg.boxes.backend
        if backend == "tart":
            self._network_check(self._configured_network())  # softnet, for allow_list or off
        mirror = self._mirror_for(repo, access)
        lock = self._repo_locks.setdefault(thread.repo, asyncio.Lock())
        async with lock:  # one repository's mirror is made and fetched by one chat at a time
            found = self._chats.get(thread.id)
            if found is not None:  # opened meanwhile (the pre-warm, a turn): the same session
                return found
            base_sha = self._threads.get(thread.id, thread.owner).base_sha  # fixed by an open before
            if base_sha is None:
                await mirror.refresh()
                base_sha = await mirror.resolve(qualified(thread.base_ref))
                self._threads.set_base(thread.id, base_sha)
            recipe = load_recipe(await mirror.recipe_text(base_sha), self._cfg.boxes)
        slug = slug_of(thread.id)
        shared = backend == "docker"
        primary = recipe.workdir
        if shared:
            primary, worktree = repo_layout(recipe.workdir, slug)
            recipe = recipe.model_copy(update={"workdir": worktree})
        chat = RepoChat(
            session_id=thread.id,
            slug=slug,
            repo=thread.repo,
            branch=session_branch(thread.id),
            base_ref=qualified(thread.base_ref),
            base_sha=base_sha,
            recipe=recipe,
            box=resource.box,
            resource_name=resource.name,
            shared=shared,
            primary=primary,
            mirror=mirror,
            max_bytes=self._cfg.boxes.bundle_max_mb * 1024 * 1024,
            may_publish=lambda: self._may_push(owner, repo),
        )
        self._chats[thread.id] = chat
        return chat

    async def _open_device(self, thread: Thread) -> RepoChat:
        """A chat on a paired Mac: no mirror and no copy. The Mac opens the worktree or the live checkout."""
        from airlie.boxes.recipe import Recipe
        from airlie.devices.box import DeviceBox

        assert thread.repo is not None and thread.backend is not None
        found = self._chats.get(thread.id)
        if found is not None:
            return found
        owner = None if self._device_owner is None else self._device_owner(thread.backend)
        if owner != thread.owner:
            raise NoAccess("that Mac is not yours")
        if self._hub is None or not self._hub.online(thread.backend):
            raise BoxUnavailable("This device is not connected")
        if not thread.repo.startswith("local/"):
            access = await self._authorize(thread.owner, thread.repo)
            if access is None:
                raise NoAccess(f"you have no access to {thread.repo}")
        elif not any(row.get("name") == thread.repo for row in self._hub.repos.get(thread.backend, [])):
            raise NoAccess(f"{thread.repo} is not on that Mac")
        mode = thread.working_mode or "worktree"
        prepared = await self._hub.call(
            thread.backend,
            {
                "op": "prepare",
                "chat": thread.id,
                "repo": thread.repo,
                "mode": mode,
                "base_ref": thread.base_ref or "HEAD",
            },
        )
        if not prepared.get("ok"):
            raise BoxUnavailable(str(prepared.get("error") or "the Mac could not open the repository"))
        box = DeviceBox(thread.backend, self._hub)
        box.said_yes = self._confirmations.person_said_yes
        owner = thread.owner
        device = thread.backend

        def open_push(detail: dict[str, Any]) -> str:
            return self._open_push(owner, device, detail)

        chat = RepoChat(
            session_id=thread.id,
            slug=slug_of(thread.id),
            repo=thread.repo,
            branch=str(prepared.get("branch") or thread.base_ref or ""),
            base_ref=thread.base_ref or "",
            base_sha=thread.base_sha or "",
            recipe=Recipe(workdir=str(prepared.get("output") or ".")),
            box=box,
            mirror=None,
            max_bytes=self._cfg.boxes.bundle_max_mb * 1024 * 1024,
            device_id=thread.backend,
            working_mode=mode,
            owner=owner,
            open_push=open_push,
        )
        self._confirmations.for_device(thread.id)
        self._chats[thread.id] = chat
        return chat

    def _open_push(self, owner: str, device_id: str, detail: dict[str, Any]) -> str:
        import json
        import uuid

        from airlie.devices.push import challenge_of

        if self._auth_store is None:
            raise NoAccess("this push cannot be recorded")
        push_id = f"push-{uuid.uuid4().hex}"
        self._auth_store.save_device_push(
            push_id,
            owner,
            device_id,
            str(detail.get("repo") or ""),
            str(detail.get("branch") or ""),
            json.dumps(detail, sort_keys=True, separators=(",", ":")),
            challenge_of(detail),
        )
        return push_id

    async def probe_device(self, thread_id: str, tool: str, args: dict[str, Any]) -> str | None:
        """Whether this Mac would run the command: allow, ask, deny, or None when the chat is not on a Mac."""
        chat = self._chats.get(thread_id)
        if chat is None or not chat.device_id or self._hub is None:
            return None
        if tool == "git":
            command: Any = ["git", *[str(a) for a in (args.get("args") or [])]]
        elif tool == "run_tests":
            command = " ".join(chat.recipe.test) or ""
        else:
            command = str(args.get("cmd") or "")
        result = await self._hub.call(
            chat.device_id,
            {"op": "probe", "chat": chat.session_id, "repo": chat.repo, "command": command},
        )
        verdict = str(result.get("verdict") or "")
        return verdict if verdict in {"allow", "ask", "deny"} else "ask"

    async def branch_state(self, thread: Thread) -> tuple[int | None, bool | None]:
        """How far the session branch is from its base and whether the remote has it, read from the host's
        mirror (never the VM): (commits ahead of the base commit, the remote's branch is at the same commit).
        (None, None) before the session opened or when the mirror cannot say."""
        assert thread.repo is not None
        base_sha = self._threads.get(thread.id, thread.owner).base_sha
        if base_sha is None:
            return None, None
        branch = session_branch(thread.id)
        try:
            mirror = self._local_mirror(thread)
            head = (await mirror.git("rev-parse", "--verify", "-q", f"refs/heads/{branch}")).strip()
            ahead = int((await mirror.git("rev-list", "--count", f"{base_sha}..{head}")).strip())
        except Exception:  # no branch in the mirror yet (nothing harvested), or the mirror cannot say
            log.debug("could not count the commits of %s in the mirror", branch, exc_info=True)
            return None, None
        try:
            pushed = (
                await mirror.git("rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}")
            ).strip() == head
        except Exception:  # the remote has no such branch
            pushed = False
        return ahead, pushed

    def _local_mirror(self, thread: Thread) -> Mirror:
        """The thread's mirror to read what is already in it (the session branch): the open session's, else
        the repository's own. Nothing is fetched and nobody's access is asked: listing and deleting a chat
        work for a person who lost the repository."""
        assert thread.repo is not None
        chat = self._chats.get(thread.id)
        if chat is not None and chat.mirror is not None:
            return chat.mirror
        return self._mirror_for(thread.repo, "extra")

    def tool_context(self, chat: RepoChat) -> ToolContext:
        tools = self._cfg.tools
        return ToolContext(
            Path(chat.recipe.workdir),
            tools.shell_timeout_s,
            tools.output_cap_chars,
            test_steps=chat.recipe.test,
            role="chat",
            box=chat.box,
            box_env=chat.recipe.env,
        )

    @asynccontextmanager
    async def turn(self, chat: RepoChat, owner: str) -> AsyncIterator[ToolContext]:
        """Hold the VM for one turn (the manager starts it, and makes room or waits, naming the holders); the
        first turn puts the code in. `owner` is the holder's name; the hold ends with the turn."""
        if chat.device_id:
            yield self.tool_context(chat)
            return
        try:
            async with self._manager.hold(chat.vm_name, owner):
                if chat.shared:
                    self._holding.add(chat.session_id)
                    try:
                        lock = self._box_locks.setdefault(chat.vm_name, asyncio.Lock())
                        async with lock:
                            try:
                                await self._sweep_worktrees(chat)
                            except Exception:
                                log.warning("could not sweep the worktrees of %s", chat.repo, exc_info=True)
                            assert chat.mirror is not None
                            await seed_worktree(
                                chat.box,
                                chat.mirror,
                                chat.recipe,
                                ref=chat.base_sha,
                                branch=chat.branch,
                                session_id=chat.slug,
                                primary=chat.primary,
                                worktree=chat.recipe.workdir,
                            )
                        yield self.tool_context(chat)
                    finally:
                        self._holding.discard(chat.session_id)
                    return
                assert chat.mirror is not None
                await seed(
                    chat.box,
                    chat.mirror,
                    chat.recipe,
                    ref=chat.base_sha,
                    branch=chat.branch,
                    session_id=chat.slug,
                )
                yield self.tool_context(chat)
        except ConfirmationRequired as e:  # the image build needs the person's yes: ask, as a tool call would
            args = {"key": e.what}
            approval_id = self._confirmations.request(chat.session_id, "", "build_image", args)
            raise NeedsApproval(approval_id, "build_image", args, e.what) from e

    async def _merged(self, chat: RepoChat, thread: Thread, tip: str) -> bool:
        """Whether `tip` has landed on the base the chat began on: an ancestor of the base, or the tip of a
        merged pull request."""
        if thread.base_sha is None or tip == thread.base_sha or chat.mirror is None:
            return False
        base = qualified(thread.base_ref)
        try:
            await chat.mirror.git("merge-base", "--is-ancestor", tip, base)
            return True
        except Exception:
            pass
        try:
            out = await chat.mirror.publisher.pr_state_of(chat.mirror.path, session_branch(thread.id))
        except Exception:
            return False
        return out == "MERGED"

    async def _sweep_worktrees(self, current: RepoChat) -> None:
        """Delete unpinned worktrees in this repository container that are merged, or idle and saved."""
        now = time.time()
        limit = self._cfg.boxes.worktree_idle_s
        for thread in self._threads.repository_threads():
            if thread.id == current.session_id or thread.id in self._holding:
                continue
            if thread.repo is None or self._backend(thread) != "docker":
                continue
            if self.box_name(thread) != current.box.name:
                continue
            worktree = repo_layout(current.primary, slug_of(thread.id))[1]
            present = await current.box.exec(["test", "-e", f"{worktree}/.git"])
            if present.rc != 0:
                continue
            branch = session_branch(thread.id)
            saved: str | None
            try:
                assert current.mirror is not None
                saved = (
                    await current.mirror.git("rev-parse", "--verify", "-q", f"refs/heads/{branch}")
                ).strip()
            except Exception:
                saved = thread.base_sha
            try:
                unsaved = await worktree_unsaved(current.box, worktree, branch, saved)
                head = await current.box.exec(["git", "rev-parse", "HEAD"], cwd=worktree)
                tip = head.output.strip() if head.rc == 0 else ""
                merged = bool(tip) and await self._merged(current, thread, tip)
            except Exception:
                log.warning("could not inspect the worktree of chat %s", thread.id, exc_info=True)
                continue
            if worktree_expired(
                pinned=thread.worktree_pinned,
                merged=merged,
                idle_s=now - thread.updated,
                idle_limit_s=limit,
                unsaved=unsaved,
            ):
                try:
                    await drop_worktree(current.box, current.primary, worktree, branch)
                except Exception:
                    log.warning("could not delete the worktree of chat %s", thread.id, exc_info=True)
                else:
                    log.info("deleted the worktree of chat %s", thread.id)

    async def delete(self, thread: Thread) -> None:
        """The chat is going: stop and forget its VM, delete the disk and drop the session branch from the
        mirror. A VM held by a turn is not deleted (EngineError "in use": the route refuses a busy thread
        first)."""
        if thread.kind != "repository":
            return
        if (thread.backend or "").startswith("dev-"):
            self._chats.pop(thread.id, None)
            if self._hub is not None and self._hub.online(thread.backend or ""):
                await self._hub.call(thread.backend or "", {"op": "release", "chat": thread.id})
            self._confirmations.forget(thread.id)
            return
        name = self.resource_name(thread) if thread.repo is not None else f"vm:{thread.id}"
        shared = thread.repo is not None and self._backend(thread) == "docker"
        others = [
            t
            for t in self._threads.repository_threads()
            if shared
            and t.id != thread.id
            and t.repo is not None
            and self.box_name(t) == self.box_name(thread)
        ]
        chat = self._chats.pop(thread.id, None)  # first: nothing can open this session while its disk goes
        resource = self._resources.pop(thread.id, None)
        box = (
            resource.box
            if resource is not None
            else self._box_for(
                self.box_name(thread) if thread.repo is not None else f"airlie-chat-{slug_of(thread.id)}",
                thread.backend,
            )
        )
        if shared and others:
            try:
                if await box.exists():
                    primary, worktree = repo_layout(
                        chat.primary if chat is not None and chat.primary else "/home/admin/work",
                        slug_of(thread.id),
                    )
                    if not await box.running():
                        await box.boot(
                            network=self._configured_network(), timeout_s=self._cfg.boxes.boot_timeout_s
                        )
                    await drop_worktree(box, primary, worktree, session_branch(thread.id))
            except Exception as e:
                if chat is not None:
                    self._chats[thread.id] = chat
                if resource is not None:
                    self._resources[thread.id] = resource
                raise EngineError(
                    f"could not delete the worktree of {box.name} (the chat is kept; try again): {e}"
                ) from e
            self._confirmations.forget(thread.id)
            await self._drop_branch(thread)
            return
        try:
            if name in {s.name for s in self._manager.status()}:
                await self._manager.discard(name)
        except EngineError:  # held or would not stop: the chat stays as it was
            if chat is not None:
                self._chats[thread.id] = chat
            if resource is not None:
                self._resources[thread.id] = resource
            raise
        try:
            if await box.exists():
                await box.delete()
                if shared:
                    self._shared.pop(box.name, None)
        except BackendMissing:  # no tart at all: no VM disk can be there
            pass
        except BoxUnavailable as e:  # tart failed: the disk may be there, so the chat that names it stays
            if chat is not None:
                self._chats[thread.id] = chat
            if resource is not None:
                self._resources[thread.id] = resource
                self._manager.add(resource)  # discarded above: registered again, stopped
            raise EngineError(f"could not delete the VM {box.name} (the chat is kept; try again): {e}") from e
        self._confirmations.forget(thread.id)
        await self._drop_branch(thread)

    async def _drop_branch(self, thread: Thread) -> None:
        if thread.repo is not None:
            try:  # the host's copy of the session branch (pushed or not)
                mirror = self._local_mirror(thread)
                await mirror.git("update-ref", "-d", f"refs/heads/{session_branch(thread.id)}")
            except Exception:
                log.warning(
                    "could not drop the session branch of %s from the mirror", thread.id, exc_info=True
                )

    async def stop_all(self) -> None:
        """At serve's shutdown: stop every chat VM that runs (the disks stay; the next start adopts or boots
        them). A VM that will not stop is logged and left: shutdown goes on."""
        for thread_id, resource in list(self._resources.items()):
            try:
                if await resource.running():
                    await self._manager.stop(resource.name)
            except Exception:
                log.warning("could not stop the VM of chat %s at shutdown", thread_id, exc_info=True)

    async def adopt(self) -> None:
        """At serve's start: register the VM of every stored repository chat whose disk exists, and have the
        manager mark the running ones ready."""
        for thread in self._threads.repository_threads():
            try:
                if thread.repo is None or (thread.backend or "").startswith("dev-"):
                    continue
                shared = self._box_for(self.box_name(thread), thread.backend)
                if not await shared.exists():
                    if self._backend(thread) != "docker":
                        continue
                    legacy = self._box_for(f"airlie-chat-{slug_of(thread.id)}", "docker")
                    if not await legacy.exists():
                        continue
                    rename = getattr(legacy, "rename_container", None)
                    if rename is None:
                        continue
                    await rename(shared.name)
                elif self._backend(thread) == "docker":
                    legacy = self._box_for(f"airlie-chat-{slug_of(thread.id)}", "docker")
                    if legacy.name != shared.name and await legacy.exists() and await legacy.running():
                        seeded = await legacy.exec(["test", "-d", "/home/admin/work/.git"])
                        if seeded.rc != 0:
                            await legacy.delete()
                self._resource(thread)
            except Exception:
                log.warning("could not adopt the VM of chat %s", thread.id, exc_info=True)
        await self._manager.adopt()


def repo_mirrors(
    root: Path,
    publisher: Callable[[], Publisher],
    *,
    run: Runner,
    local_checkout: Callable[[str], Path | None] = lambda repo: None,
) -> Callable[[str, Access], Mirror]:
    """`mirror_for`: one Mirror per repository ("owner/name") and kind of access, made on its first use and
    kept, each with a Publisher of its own. A Publisher holds the one repository its steps may fetch from and
    push to (what `prepare` read), so one shared by two repositories would send a push of one to the other's
    check (and refuse it), or mint a token for the wrong repository. A "source" repository is fetched through
    the publisher's App (its installation token, scoped to that repository) and read from its local checkout
    only when there is no App; an "extra" has no App at all: it is read from its checkout and never pushed.
    Both kinds share the repository's directory, and a mirror's `origin` follows the kind (Mirror.refresh)."""
    made: dict[tuple[str, Access], Mirror] = {}

    def mirror_for(repo: str, access: Access) -> Mirror:
        found = made.get((repo, access))
        if found is None:
            pub = publisher()
            # A missing App key cannot fetch GitHub. A local checkout is then the only place to read.
            if access == "extra" or (pub.app is not None and not pub.app.key_file.is_file()):
                pub.app = None
            checkout = local_checkout(repo) if pub.app is None else None
            found = made[(repo, access)] = Mirror(root, repo, pub, run=run, local_checkout=checkout)
        return found

    return mirror_for


def default_repo_sessions(
    cfg: AirlieConfig,
    manager: Manager,
    threads: ThreadStore,
    confirmations: Confirmations,
    access: RepoAccess,
) -> RepoSessions:
    """The serve wiring: Tart boxes (softnet checked for a filtered network), and a host mirror per
    repository under `<state_dir>/chat/mirrors` with its own publisher, as the GitHub App's bot when one is
    configured (else read from `story.repos_root`, and nothing is pushed); a pinned extra is always read
    from its checkout. `access` is the server's rule for who may use which repository."""
    from airlie.boxes.docker import MISSING, docker_box
    from airlie.boxes.images import SecretStore
    from airlie.boxes.local import LocalBox
    from airlie.boxes.mirror import MirrorError
    from airlie.boxes.protocol import BackendMissing
    from airlie.boxes.tart import SOFTNET_HINT, TartBox, softnet_installed
    from airlie.story.checkout import find_checkout
    from airlie.story.jobs import github_app
    from airlie.story.model import RepositoryError
    from airlie.story.publish import run_cmd

    state = cfg.observability.state_dir.expanduser()
    app = github_app(cfg)
    log_dir = state / "boxes" / "logs"

    def box_for(name: str, backend: str | None = None) -> Box:
        """Create a box for the given backend. If backend is None, use the server default."""
        backend = backend or cfg.boxes.backend
        if backend == "local":
            return LocalBox(name)
        if backend == "docker":
            spec = cfg.boxes.portainer
            if spec is None:
                raise BackendMissing(MISSING)
            return docker_box(name, spec.url, spec.endpoint_id, spec.api_key_env)
        # Default to Tart
        log_dir.mkdir(parents=True, exist_ok=True)
        return TartBox(name, log_dir=log_dir)

    def local_checkout(repo: str) -> Path | None:
        try:
            return find_checkout(cfg.story.repos_root.expanduser(), repo)
        except RepositoryError as e:  # asked only when nothing else reads the code
            raise MirrorError(str(e)) from e

    def network_check(network: Network) -> None:
        if network.mode != "open" and not softnet_installed():
            raise BoxUnavailable(SOFTNET_HINT)

    images = Images(
        box_for,
        cfg.boxes,
        secrets=SecretStore(state / "boxes" / "secrets"),
        confirm=build_confirm(confirmations),
    )
    return RepoSessions(
        cfg,
        manager,
        images=images,
        confirmations=confirmations,
        mirror_for=repo_mirrors(
            state / "chat" / "mirrors",
            lambda: Publisher(remote=cfg.story.remote, app=app, publish="single"),
            run=run_cmd,
            local_checkout=local_checkout,
        ),
        authorize=access.access,
        may_push=access.may_push,
        box_for=box_for,
        threads=threads,
        network_check=network_check,
    )
