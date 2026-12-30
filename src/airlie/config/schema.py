"""Pydantic schema for airlie.yaml. Every seam of the system is selected here.

Rules: unknown keys are rejected (typos surface immediately); cross-references (role → model → engine) are
checked in `AirlieConfig.validate_references`; defaults mirror the wiki build spec (docs/wiki/build-spec)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from ipaddress import ip_network
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from airlie.notify.kinds import KINDS, NotificationKind
from airlie.workflow.spec import WorkflowSpec, validate_workflow

if TYPE_CHECKING:
    from airlie.chat.mentions import Mention


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


KNOWN_TOOLS = frozenset(
    {
        "read_file", "write_file", "edit_file", "list_dir", "grep", "shell", "run_tests", "git", "compute",
        "retrieve_value", "search_knowledge", "web_search", "web_fetch",
        "lhr_create_draft", "lhr_update_section", "lhr_set_recipe", "lhr_upload_photo",
        "lhr_preview", "lhr_publish", "lhr_list_drafts",
    }
)  # fmt: skip

MUTATING_TOOLS = frozenset({"write_file", "edit_file", "shell", "git", "run_tests"})  # fmt: skip

DEFAULT_OPERATOR_LABEL = "your administrator"
"""The operator the sign-in and invite screens name. A role phrase rather than a person: an install that never
sets the key has no operator this build knows, so the fallback names the role instead of shipping one person's
name as the product's voice. It reads in every sentence the copy builds, and none can add an apostrophe
to it. The schema default, the web app's fallback when the
server says nothing, and what `docs/integrations/sign-in.md` documents are this one string, so a default
install's copy cannot drift from the value it would have to set to get back. `web/src/lib/operator.ts`
keeps its own spelling of it: the build ships to a browser and cannot import Python."""


class Sampling(Strict):
    temperature: float = 0.7
    top_p: float = 0.8
    top_k: int = 20
    min_p: float = 0.0
    presence_penalty: float = 0.0
    repetition_penalty: float = Field(
        default=1.0, ge=1.0, description="(>1.0 penalizes); guards against repetition collapse"
    )


EngineFormat = Literal["openai", "anthropic"]
"""The two wire formats airlie speaks natively. Provider extensions layer on top via ``provider``."""

# Known provider identifiers for the ``provider`` field. Each maps to a ProviderAdapter
# implementation in airlie.engine.providers. Adding a new provider means adding its id here
# and implementing the adapter.
KNOWN_PROVIDERS: frozenset[str] = frozenset(
    {
        # OpenAI-compatible extensions (PR 1-5)
        "alibaba",  # Qwen/DashScope: enable_thinking, thinking_budget, search, etc.
        "zai",  # GLM: tool_stream, do_sample, thinking.type
        "venice",  # Venice extensions
        "openrouter",  # reasoning.* replay, routing headers, cost
        "xai",  # Grok chat extensions
        # Non-OpenAI dialects (PR 6-8) — these are full translations, not extensions
        "gemini",  # Google generateContent
        "cohere",  # Cohere v2 chat
        "mistral",  # Mistral chat
        # Cloud providers (PR 18-19)
        "bedrock",  # AWS Bedrock Converse
        "cloudflare",  # Cloudflare Workers AI
        # Media providers (PR 9-17) — these use the MediaEngine seam, not Engine
        "minimax",  # MiniMax image/video
        "seedance",  # Seedance video
        "elevenlabs",  # ElevenLabs speech/transcription
        "deepgram",  # Deepgram speech/transcription
        "cartesia",  # Cartesia speech
        "assemblyai",  # AssemblyAI transcription
        "meta",  # Meta image
    }
)


class ModelSpec(Strict):
    """A model in the catalog: a name the roles use, and optionally the label people see."""

    label: str | None = Field(
        default=None,
        description='the name people see for this model ("Gemma 4"); unset, the catalog name',
    )


class EngineSpec(Strict):
    """An inference endpoint airlie calls over HTTP; it never starts or stops the server."""

    kind: Literal["http"]
    format: EngineFormat = Field(default="openai", description="the wire dialect the server speaks")
    provider: str | None = Field(
        default=None,
        description="provider extension layer (e.g. 'alibaba', 'zai'). Selects a ProviderAdapter "
        "that adds provider-specific fields on top of the base dialect. Must be in KNOWN_PROVIDERS.",
    )
    base_url: str = Field(description="e.g. http://127.0.0.1:8080/v1")
    models: list[str] = Field(min_length=1, description="catalog names this engine serves")
    passthru: dict[str, str] = Field(
        default_factory=dict, description="catalog name → name the server expects (default: the same name)"
    )
    api_key: str | None = None
    timeout_s: float = 600.0

    def passthru_name(self, model: str) -> str:
        return self.passthru.get(model, model)

    @field_validator("provider")
    @classmethod
    def _validate_provider(cls, v: str | None) -> str | None:
        if v is not None and v not in KNOWN_PROVIDERS:
            raise ValueError(f"unknown provider {v!r}; known providers: {sorted(KNOWN_PROVIDERS)}")
        return v


class WriteScheduleSpec(Strict):
    """When a role that writes tests and code must have started each, as fractions of its steps: a test
    write (a path under tests/ or named like a test) by `tests`, a code write by `code`. At a deadline the
    role is told once to write; WRITE_ONLY_AFTER steps later with still nothing it keeps only its write
    tools until that write lands (AIR-28, 2026-10-18: the coder read 21 of 40 steps, then 34 of 40)."""

    tests: float = Field(
        default=0.25, gt=0, le=1, description="fraction of the steps by which a test is written"
    )
    code: float = Field(
        default=0.75, gt=0, le=1, description="fraction of the steps by which code is written"
    )

    @model_validator(mode="after")
    def _tests_first(self) -> WriteScheduleSpec:
        if self.tests > self.code:
            raise ValueError(f"write_schedule: tests ({self.tests}) must not come after code ({self.code})")
        return self


class RoleSpec(Strict):
    """A persona: prompt file + model + sampling. The engine is derived from the model."""

    prompt: Path
    model: str
    max_context: int = 65536
    max_tokens: int = Field(
        default=16384,
        description="cap on the whole reply, thinking included: keep it above thinking_budget when thinking",
    )
    sampling: Sampling = Field(default_factory=Sampling)
    thinking: bool = True
    thinking_budget: int | None = Field(
        default=8192, ge=1, description="cap on reasoning tokens (the engine refuses < 1); None = uncapped"
    )
    last_turn_thinking: bool = Field(
        default=True,
        description="think on the turn after the last step, the one that must answer without tools: False "
        "writes the answer from what the role has read (the architect's took 14-20 minutes thinking); a "
        "tool call on that turn gets one retry, which thinks either way",
    )
    carried_reasoning_chars: int = Field(
        default=1500,
        ge=0,
        description="a thinking turn cut at thinking_budget whose action was a read gets the last this many "
        "characters of its reasoning back after the tool result, to continue from rather than start over "
        "(AIR-30); one such message at a time, replaced by the next; 0 = off",
    )
    answer_after_cuts: int = Field(
        default=0,
        ge=0,
        description="after this many reads in a row whose thinking reached thinking_budget, the next turn is "
        "the final answer (no tools, as after max_steps) with the whole of the last reasoning sent back, not "
        "its carried tail: the architect began each cut package step's design again and never answered "
        "(AIR-54, AIR-55, AIR-59, 2026-11-04); 0 = off",
    )
    nudge_stuck: bool = Field(
        default=False,
        description="the first time the role repeats the same action it is told to do something different "
        "instead of being stopped (a second run of repeats stops it); off where a repeat is the fork "
        "topology's signal that a team is stuck",
    )
    think_when_red: bool = Field(
        default=False,
        description="a role that does not think thinks (within thinking_budget) while its last run_tests "
        "run failed, until a run passes: the coder, whose first attempt is fast without thinking but which "
        "rewrote the same wrong file three times once red (roman, 2026-10-28)",
    )
    green_before_done: bool = Field(
        default=False,
        description="a role with run_tests that answers while its last run_tests run failed is told once "
        "that it is not done (the coder: AIR-5 layers ended on 'done' with their own tests red)",
    )
    on_context_full: str = Field(
        default="stop",
        description="what the team loop does when the role reaches its max_context: 'stop' ends the run "
        "with a reason a person can act on; 'trim' drops the oldest tool observations to make room",
    )
    write_schedule: WriteScheduleSpec | None = Field(
        default=None,
        description="deadlines for a test write and a code write, as fractions of the steps; None keeps the "
        "one write-now nudge two-fifths in",
    )
    stop: list[str] = Field(default_factory=list)
    chat_template_kwargs: dict[str, object] = Field(
        default_factory=dict, description="merged over the engine's enable_thinking kwarg per request"
    )
    summary: str | None = Field(default=None, description="one line the router sees; prompt frontmatter wins")
    tools: list[str] | None = Field(
        default=None, description="tool names this role gets (None = tools.builtin); [] = no tools"
    )
    skills: Path | None = Field(
        default=None, description="directory of skills/<name>.md with summary: frontmatter"
    )
    knowledge: Path | None = Field(default=None, description="directory of markdown for search_knowledge")
    vision: bool = Field(default=False, description="the role receives the run's images as content parts")
    max_steps: int | None = Field(
        default=None, ge=1, description="steps per subtask (None = teams.max_steps)"
    )


class SearchBackendSpec(Strict):
    kind: Literal["searxng"]
    url: str


class WebSpec(Strict):
    search: SearchBackendSpec = Field(
        default_factory=lambda: SearchBackendSpec(kind="searxng", url="http://127.0.0.1:8888")
    )
    fetch_timeout_s: float = 30.0


class AttachmentsSpec(Strict):
    """Files attached in the web app's Chat (design 2026-10-22-chat-attachments), kept under
    observability.state_dir/uploads."""

    max_image_mb: float = Field(default=20, gt=0, description="a picture (png, jpeg, webp, gif)")
    max_video_mb: float = Field(
        default=100, gt=0, description="a video (mp4, mov, webm); the Cloudflare quick tunnel refuses >100 MB"
    )
    max_file_mb: float = Field(default=25, gt=0, description="any other file: text, PDF, anything")
    max_text_kb: int = Field(
        default=200, ge=1, description="text of a file or PDF given to the model, then cut"
    )
    max_per_message: int = Field(default=10, ge=1)
    keep_days: int = Field(default=30, ge=1, description="an upload older than this is deleted")
    max_image_px: int = Field(
        default=1536,
        ge=64,
        description="a picture is scaled to this long edge before it is sent; the file is kept",
    )
    video_fps: float = Field(default=1.0, gt=0, description="frames a second airlie samples from a video")
    video_max_frames: int = Field(default=32, ge=1, description="a longer video's frames are spread over it")
    video_frame_px: int = Field(default=448, ge=64, description="long edge of each sampled frame")
    history_images: int = Field(
        default=4, ge=0, description="pictures sent as pixels per request, newest first; older become a note"
    )
    history_videos: int = Field(default=1, ge=0, description="videos sent as video per request, newest first")


CHAT_TOOLS = frozenset(
    {
        "read_file", "write_file", "edit_file", "list_dir", "grep", "shell", "run_tests", "git", "compute",
        "skill", "todo", "task", "web_search", "web_fetch", "push_branch", "open_pr", "offer_repository",
        "review", "generate_image", "run_workflow", "recall", "remember",
    }
)  # fmt: skip
ALWAYS_ASK = frozenset({"push_branch", "open_pr", "build_image"})
"""What a repository chat never does without a person's yes, whatever the config lists: pushing, opening a PR
and building an image with setup secrets."""
ASK_FIRST_ONLY = frozenset({"build_image"})
"""Names `ask_first` takes that are not tools: a gate on the image build (boxes.images), which needs a yes
before setup secrets reach a recipe nobody has built."""
# What a plain chat (no repository) may never hold, whatever the config says.
PLAIN_CHAT_FORBIDDEN = frozenset(
    {
        "read_file", "write_file", "edit_file", "list_dir", "grep", "shell", "run_tests", "git", "compute",
        "task", "push_branch", "open_pr",
    }
)  # fmt: skip


class SuperpowersSpec(Strict):
    enabled: bool = True
    path: Path = Field(
        default=Path("vendor/superpowers"), description="vendored superpowers (skills/ and airlie-tools.md)"
    )


class StudioStackSpec(Strict):
    enabled: bool = False
    path: Path = Field(
        default=Path("skills/studio-stack"),
        description="Studio Stack pack (skills/ and airlie-tools.md)",
    )


class ChatKindSpec(Strict):
    tools: list[str]
    ask_first: list[str] = Field(
        default_factory=list, description="tools the chat asks the human before using"
    )


class ChatKindsSpec(Strict):
    plain: ChatKindSpec = Field(
        default_factory=lambda: ChatKindSpec(
            tools=["web_search", "web_fetch", "skill", "todo", "offer_repository", "review"]
        )
    )
    repository: ChatKindSpec = Field(
        default_factory=lambda: ChatKindSpec(
            tools=[
                "read_file", "write_file", "edit_file", "list_dir", "grep", "shell", "run_tests", "git",
                "compute", "skill", "todo", "task", "web_search", "web_fetch", "push_branch", "open_pr",
                "review",
            ],
            ask_first=["push_branch", "open_pr", "build_image"],
        )
    )  # fmt: skip

    @model_validator(mode="after")
    def _check_tools(self) -> ChatKindsSpec:
        for kind, spec in (("plain", self.plain), ("repository", self.repository)):
            for field, names in (("tools", spec.tools), ("ask_first", spec.ask_first)):
                allowed = CHAT_TOOLS | ASK_FIRST_ONLY if field == "ask_first" else CHAT_TOOLS
                unknown = sorted(set(names) - allowed)
                if unknown:
                    known = ", ".join(sorted(CHAT_TOOLS))
                    raise ValueError(
                        f"chat.kinds.{kind}.{field} names {', '.join(unknown)}; the chat tools are {known}"
                    )
        dropped = sorted(ALWAYS_ASK - set(self.repository.ask_first))
        if dropped:
            raise ValueError(
                f"chat.kinds.repository.ask_first must keep {', '.join(dropped)}: "
                "they never run without a person's yes"
            )
        held = sorted(
            (set(self.plain.tools) | set(self.plain.ask_first)) & (PLAIN_CHAT_FORBIDDEN | ASK_FIRST_ONLY)
        )
        if held:
            raise ValueError(
                f"chat.kinds.plain cannot hold {', '.join(held)}: a plain chat has no repository"
            )
        return self


class ChatTaskSpec(Strict):
    """The repository chat's `task` tool: a fresh-context subagent on a chosen role, in the session's VM."""

    default_role: str = Field(default="architect", description="the role a task runs on when it names none")
    roles: list[str] = Field(
        default_factory=lambda: ["architect", "reviewer", "product"],
        min_length=1,
        description="the roles a model may choose for a task",
    )
    max_steps: int = Field(default=30, ge=1, description="tool rounds a subagent may take")
    max_depth: int = Field(
        default=1, ge=1, le=1, description="a subagent has no `task` tool, so the depth is 1"
    )


class ChatSpec(Strict):
    attachments: AttachmentsSpec = Field(default_factory=AttachmentsSpec)
    superpowers: SuperpowersSpec = Field(default_factory=SuperpowersSpec)
    studio_stack: StudioStackSpec = Field(default_factory=StudioStackSpec)
    kinds: ChatKindsSpec = Field(default_factory=ChatKindsSpec)
    task: ChatTaskSpec = Field(default_factory=ChatTaskSpec)
    max_steps: int = Field(default=12, ge=1, description="model turns a chat message may take (tool rounds)")
    agents: list[str] = Field(
        default_factory=list,
        description="roles a person may address with `@name` in a chat message; the chat model may route the "
        "question to one of them, which answers on its own prompt and model; each must be in roles",
    )
    sources: list[Literal["github_app"]] = Field(
        default_factory=list,
        description="where a person's repositories come from; github_app needs story.github_app.app_id",
    )
    repo_list_cache_s: float = Field(
        default=300.0,
        gt=0,
        description="seconds a person's repository list is kept before it is fetched again",
    )


class LhrSpec(Strict):
    """Love Heat Relationship authoring API (lhr-office). Bearer token: state_dir/lhr/supabase_token."""

    office_url: str = Field(
        default="http://127.0.0.1:3001",
        description="lhr-office base URL (no trailing path); tools call /api/authoring/*",
    )
    site_base_url: str | None = Field(
        default=None,
        description="public site origin for preview links (e.g. https://loveheatrelationship.com)",
    )
    timeout_s: float = 60.0


_REPO_KEY = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")


class AllowedRepoSpec(Strict):
    """Allowlisted git checkout for bridge kinds (repo_key → absolute path)."""

    key: str = Field(min_length=1, max_length=64)
    path: Path
    default: bool = False

    @model_validator(mode="after")
    def _key_shape(self) -> AllowedRepoSpec:
        if not _REPO_KEY.fullmatch(self.key):
            raise ValueError("key must be a short lowercase identifier (a-z, digits, _, -)")
        return self


class LlmKindSpec(Strict):
    """The `llm` kind calls serve with a raw catalog model, so the job's persona is the only system text."""

    model: str = Field(default="generalist", description="catalog model name posted to serve (not a role)")
    max_tokens: int = Field(default=16384, ge=1, description="caps thinking plus answer")
    thinking: bool = Field(default=True, description="chat_template_kwargs.enable_thinking")
    thinking_budget: int | None = Field(
        default=8192, ge=1, description="thinking_token_budget when thinking is on; None = uncapped"
    )
    timeout_s: float = Field(default=900.0, gt=0.0, description="read timeout for one completion")

    @model_validator(mode="after")
    def _answer_room(self) -> LlmKindSpec:
        if self.thinking and self.thinking_budget and self.max_tokens <= self.thinking_budget:
            raise ValueError("max_tokens must exceed thinking_budget (it caps thinking plus the answer)")
        return self


class ManagerSpec(Strict):
    """The resource manager: engines (and VMs) started on demand inside one memory budget."""

    margin_gb: float = Field(default=2.0, description="memory kept free beyond the resources' footprints")
    start_timeout_s: float = Field(default=900.0, description="seconds a start may take")
    wait_timeout_s: float = Field(default=1800.0, description="seconds a hold waits for memory")
    reap_every_s: float = Field(default=30.0, description="seconds between idle sweeps")
    lease_ttl_s: float = Field(default=120.0, description="seconds a lease lives without a renewal")


_HOST_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


def _is_hostname(value: str) -> bool:
    """A DNS name (RFC 1123 labels, lower case, at least two labels, a TLD with a letter): not an IP, a URL,
    a CIDR or a wildcard."""
    labels = value.split(".")
    return (
        len(value) <= 253
        and len(labels) >= 2
        and all(_HOST_LABEL.fullmatch(label) for label in labels)
        and any(c.isalpha() for c in labels[-1])
    )


class BoxNetworkSpec(Strict):
    """What a repository chat's VM may reach once its setup is done."""

    after_setup: Literal["off", "allow_list"] = Field(
        default="allow_list",
        description="off: no network at all (every address blocked); allow_list: everything blocked except "
        "the CIDRs allow_hosts resolve to and the resolver",
    )
    allow_hosts: list[str] = Field(
        default_factory=lambda: ["pypi.org", "files.pythonhosted.org", "registry.npmjs.org"],
        description="hosts reachable after setup when after_setup is allow_list (DNS names: no URL, IP, "
        "CIDR or wildcard)",
    )

    @field_validator("allow_hosts")
    @classmethod
    def _hostnames(cls, hosts: list[str]) -> list[str]:
        for host in hosts:
            if not _is_hostname(host):
                raise ValueError(f"allow_hosts entry {host!r} is not a lower-case host name such as pypi.org")
        return hosts


class PortainerSpec(Strict):
    """How a Docker chat box reaches the engine: Portainer's Docker API proxy, never a socket."""

    url: str = Field(description="Portainer base URL, reachable from the airlie process")
    endpoint_id: int = Field(gt=0, description="Portainer environment (endpoint) id")
    api_key_env: str = Field(
        default="PORTAINER_API_KEY",
        description="env var holding the Portainer API token (X-API-Key); never the token itself",
    )


class BoxesSpec(Strict):
    """The VMs or containers repository chats run in (one per session)."""

    backend: Literal["tart", "local", "docker"] = Field(
        default="tart", description="tart (VM), local (host), or docker (Portainer)"
    )
    allow_local: bool = Field(
        default=False,
        description="allow unisolated repository chats on this machine; off unless the operator sets it",
    )
    image: str = Field(
        default="ghcr.io/cirruslabs/ubuntu:latest", description="the image a box is cloned from"
    )
    docker_image: str = Field(
        default="ubuntu:24.04",
        description="the container image a docker box starts from when the recipe names no base",
    )
    portainer: PortainerSpec | None = Field(
        default=None, description="required when backend is docker: Portainer URL and endpoint"
    )
    memory_gb: float = Field(default=8.0, gt=0, description="memory of a box")
    cpus: int = Field(default=4, gt=0, description="cpus of a box")
    disk_gb: int = Field(default=40, gt=0, description="disk of a box")
    idle_stop_s: float = Field(
        default=900.0, gt=0, description="seconds idle before a running box is stopped"
    )
    worktree_idle_s: float = Field(
        default=7 * 24 * 3600.0,
        gt=0,
        description="seconds unused before an unpinned chat worktree with no unsaved work is deleted",
    )
    setup_timeout_s: float = Field(
        default=1800.0, gt=0, description="seconds the repository's setup may take"
    )
    boot_timeout_s: float = Field(
        default=120.0, gt=0, description="seconds a box may take to answer after a start"
    )
    bundle_max_mb: int = Field(
        default=512,
        gt=0,
        description="the most MB of git bundle taken out of a box (a larger one is refused)",
    )
    network: BoxNetworkSpec = Field(default_factory=BoxNetworkSpec)
    prewarm_max_per_person: int = Field(
        default=2,
        ge=0,
        description="how many VMs a person's new repository chats start before their first message (and not "
        "yet used); over it a new chat's VM starts with its first turn",
    )

    def base_image(self) -> str:
        """The image a recipe with no base starts from: Docker's image, else Tart's."""
        return self.docker_image if self.backend == "docker" else self.image

    def allowed_backends(self) -> frozenset[str]:
        """Locations a person may choose. The server default is always one of them. Docker is offered
        when Portainer is configured. `local` runs unisolated on this machine and is offered only when
        the operator enabled it, or made it the default."""
        allowed = {self.backend}
        if self.portainer is not None:
            allowed.add("docker")
        if self.allow_local or self.backend == "local":
            allowed.add("local")
        return frozenset(allowed)

    @model_validator(mode="after")
    def _docker_needs_portainer(self) -> BoxesSpec:
        if self.backend == "docker" and self.portainer is None:
            raise ValueError("boxes.backend docker needs boxes.portainer (url and endpoint_id)")
        return self


class TelegramUserSpec(Strict):
    """One operator-provisioned Telegram account and the airlie person it may act as."""

    telegram_user_id: str = Field(min_length=1, max_length=64)
    airlie_user_id: str = Field(min_length=1, max_length=128)


class TelegramAudioSpec(Strict):
    """Voice notes a Telegram sender's microphone captures: transcribed before the turn runs, so the
    model receives text like any typed message."""

    provider: str = Field(
        default="",
        description="media provider name from airlie.media.providers (an OpenAI-compatible transcription "
        "engine); empty (default) refuses voice notes with a message instead of failing mid-turn",
    )
    model: str = Field(
        default="",
        description="the transcription model the engine is asked for; sent only when set, so an engine "
        "holding its own default can be left unconfigured",
    )
    base_url: str = Field(
        default="",
        description="the engine's OpenAI-compatible root, e.g. http://engine:8000/v1 (the /v1 "
        "suffix is added when absent). Required once provider is set: no endpoint is assumed, so voice "
        "audio never leaves for a default cloud API by accident",
    )
    api_key_env: str = Field(
        default="AIRLIE_TELEGRAM_AUDIO_API_KEY",
        description="name of the variable holding the bearer token for base_url, read from the process "
        "environment or telegram.env like the bot token; unset means the endpoint needs none",
    )


class TelegramTopicsSpec(Strict):
    """Forum topics: a shared chat can run one airlie thread per topic of a forum."""

    enabled: bool = True


class TelegramRichSpec(Strict):
    """Rich messages: replies go out as Telegram rich messages, so headings, tables and emphasis render.

    A rich refusal always falls back to the plain send, so leaving it on cannot cost an answer."""

    enabled: bool = True


class TelegramGuestSpec(Strict):
    """Guest mode: answering a mention in a chat the bot is not a member of."""

    enabled: bool = True


class TelegramInlineSpec(Strict):
    """Inline mode: answering `@bot question` typed in any chat."""

    enabled: bool = True


class TelegramBot2BotSpec(Strict):
    """Bot-to-bot updates: what the adapter does with messages sent by other bots."""

    enabled: bool = True
    allowed_bots: list[str] = Field(
        default_factory=list,
        description="bot usernames without '@'; empty (the default) means no bot sender is ever acted on",
    )
    max_replies_per_hour: int = 60
    max_depth: int = 4
    depth_idle_s: float = Field(
        default=600.0, ge=0.0, description="a bot-to-bot chain idle this long starts over; 0 never"
    )


class TelegramManagedSpec(Strict):
    """Managed bots: bots a linked person places under this bot's management; each answers its owner."""

    enabled: bool = True


class TelegramBusinessSpec(Strict):
    """Business chats: the bot connected to a business account, answering on its behalf."""

    enabled: bool = False
    auto_reply: bool = Field(
        default=False,
        description="send replies to customers without the owner approving each draft (default: ask first)",
    )
    mutation_actions: list[str] = Field(
        default_factory=list,
        description="business mutation actions the bot may take on the account's behalf; empty (the "
        "default) allows none",
    )


class TelegramMiniAppSpec(Strict):
    """Mini apps: web apps attached to the bot, answered through the prepared-message methods."""

    enabled: bool = False
    url: str = ""


class TelegramSpec(Strict):
    """Inbound Telegram adapter (`task telegram`), independent of the outbound Job Bus bridge."""

    enabled: bool = False
    # The environment wins over a SecretStr in airlie.local.yaml. Neither value is printed by config show.
    bot_token: SecretStr | None = None
    bot_token_env: str = "AIRLIE_TELEGRAM_BOT_TOKEN"
    webhook_secret: SecretStr | None = None
    webhook_secret_env: str = "AIRLIE_TELEGRAM_WEBHOOK_SECRET"
    public_url: str | None = Field(
        default=None,
        description=(
            "public HTTPS origin for the webhook, e.g. https://bot.example.com. Unset (the default) runs "
            "the adapter as an outbound long-poll, which needs no public URL and is what a server behind "
            "a NAT or firewall wants; setting it switches to the webhook transport"
        ),
    )
    serve_url: str = Field(default="http://127.0.0.1:8090", description="local airlie serve base URL")
    host: str = "127.0.0.1"
    port: int = Field(default=8091, ge=1, le=65535)
    poll_timeout: int = Field(
        default=30,
        ge=0,
        le=50,
        description="seconds a getUpdates long-poll waits before answering empty (polling transport only)",
    )
    state_file: Path | None = Field(
        default=None, description="adapter SQLite path (default: observability.state_dir/telegram.sqlite)"
    )
    users: list[TelegramUserSpec] = Field(default_factory=list)
    audio: TelegramAudioSpec = Field(default_factory=TelegramAudioSpec)
    topics: TelegramTopicsSpec = Field(default_factory=TelegramTopicsSpec)
    rich: TelegramRichSpec = Field(default_factory=TelegramRichSpec)
    guest: TelegramGuestSpec = Field(default_factory=TelegramGuestSpec)
    inline: TelegramInlineSpec = Field(default_factory=TelegramInlineSpec)
    bot2bot: TelegramBot2BotSpec = Field(default_factory=TelegramBot2BotSpec)
    managed: TelegramManagedSpec = Field(default_factory=TelegramManagedSpec)
    business: TelegramBusinessSpec = Field(default_factory=TelegramBusinessSpec)
    miniapp: TelegramMiniAppSpec = Field(default_factory=TelegramMiniAppSpec)


class CompanionEmbeddingsSpec(Strict):
    """The embedding endpoint the companion's memory is vectorised against: an OpenAI-shaped embeddings
    server — oMLX on the Mac Studio answers `POST /v1/embeddings` (docs/integrations/local-gen.md). An
    empty `base_url` leaves vectors unmade, so a deployment without one still gets lexical search."""

    base_url: str = Field(
        default="",
        description="the server's OpenAI-shaped root, e.g. http://mac-studio:8000/v1",
    )
    api_key_env: str = Field(
        default="",
        description="name of the env holding the server's Bearer key; empty means the endpoint needs none",
    )
    model: str = Field(
        default="",
        description="the embedding model the server loads; deployment-specific, so it is set in config "
        "(oMLX names its embedder `Embedded`) and never baked into code",
    )
    dims: int = Field(
        default=768,
        ge=1,
        description="the vector width the model emits; a reply of any other width is refused, not stored",
    )
    timeout_s: float = Field(
        default=60.0, ge=1, description="one embedding call; slower means a stalled engine"
    )


class CompanionSpec(Strict):
    """The companion's store: one Postgres database, per-owner rows, no interface named in it.

    Telegram is one front end for the companion; this section belongs to none of them. An adapter
    resolves its own external id (a Telegram user id, a web session, ...) to an airlie owner through
    the `identities` table and reads/writes that owner's memory — which is why the store, not the
    adapter, owns the mapping. Off by default: nothing here connects anywhere until enabled and a DSN
    is supplied (environment wins over the SecretStr, as with the bot token)."""

    enabled: bool = False
    dsn: SecretStr | None = None
    dsn_env: str = "AIRLIE_COMPANION_DSN"
    embeddings: CompanionEmbeddingsSpec = Field(default_factory=CompanionEmbeddingsSpec)


class BridgeSpec(Strict):
    """Job Bus worker (`task bridge`): outbound HTTPS to the hub, loopback to `task serve`."""

    job_bus_url: str | None = Field(
        default=None,
        description="hub base including /api/v1 (e.g. https://hub.example/api/v1)",
    )
    worker_secret_env: str = Field(
        default="BRIDGE_WORKER_SECRET",
        description="env var holding the shared worker secret (never logged)",
    )
    serve_url: str = Field(default="http://127.0.0.1:8090", description="loopback task serve base URL")
    serve_api_key_env: str = Field(default="AIRLIE_SERVE_API_KEY")
    worker_id: str | None = Field(
        default=None,
        description="stable worker id for claims; default hostname-pid",
    )
    claim_poll_s: float = Field(default=5.0, ge=0.0, description="seconds between short-poll claim attempts")
    job_poll_s: float = Field(default=2.0, ge=0.0, description="seconds between serve job status polls")
    concurrency: int = Field(default=1, ge=1, description="Phase 1: one job at a time")
    heartbeat_s: float = Field(
        default=60.0,
        gt=0.0,
        description="seconds between heartbeats the bridge sends the hub for a running job",
    )
    idle_s: float = Field(
        default=120.0,
        ge=0.0,
        description="a model used this recently by anything but the bridge counts as busy",
    )
    kinds: list[str] = Field(default_factory=lambda: ["studio", "llm"])
    llm: LlmKindSpec = Field(default_factory=LlmKindSpec, description="settings for the `llm` kind")
    allowed_repos: list[AllowedRepoSpec] = Field(default_factory=list)
    test_cmds: list[str] = Field(
        default_factory=list,
        description="only these test_cmd values may be sent to serve (first is default when non-empty)",
    )


class ImageGenSpec(Strict):
    """The `generate_image` tool's endpoint: an OpenAI-shaped images server (Rapid-MLX on the Studio,
    docs/integrations/local-gen.md). An empty `base_url` leaves the tool unregistered, so a deployment
    without a gen server never offers it."""

    base_url: str = Field(
        default="", description="the server's OpenAI-shaped root, e.g. http://192.168.4.34:8001/v1"
    )
    api_key_env: str = Field(
        default="RAPID_MLX_API_KEY",
        description="the env holding the server's Bearer key; empty means none",
    )
    model: str = Field(default="flux2-klein-4b", description="the checkpoint to render with")
    size: str = Field(default="1024x1024", description="the WxH sent with every request")
    timeout_s: float = Field(default=180.0, ge=1, description="a diffusion run is slower than a chat turn")


class ToolsSpec(Strict):
    image_gen: ImageGenSpec = Field(default_factory=ImageGenSpec)
    builtin: list[str] = Field(
        default_factory=lambda: [
            "read_file",
            "write_file",
            "edit_file",
            "list_dir",
            "grep",
            "shell",
            "run_tests",
            "git",
        ]
    )
    shell_timeout_s: float = 120.0
    output_cap_chars: int = 20000
    write_file_max_overwrite_lines: int = Field(
        default=200, ge=1, description="write_file refuses to overwrite an existing file longer than this"
    )
    sandbox: bool = Field(
        default=True,
        description="shell, git, run_tests and the gates cannot write outside the worktree (macOS)",
    )
    writable: list[Path] = Field(
        default_factory=list,
        description="more directories those commands may write under (a toolchain's cache, say)",
    )

    def confinement(self) -> dict[str, Any]:
        """The ToolContext fields that confine commands, as this spec sets them."""
        return {"sandbox": self.sandbox, "writable": tuple(self.writable)}


class MCPServerSpec(Strict):
    command: str
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class ControllerSpec(Strict):
    kind: Literal["always", "never", "heuristic", "judge", "learned"] = "heuristic"
    judge_role: str = "judge"
    adapter_path: Path | None = Field(default=None, description="learned controller weights (M5)")
    threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    duplicate_jaccard: float = Field(
        default=0.8, ge=0.0, le=1.0, description="heuristic: near-duplicate key cutoff"
    )


class SummarizerSpec(Strict):
    kind: Literal["role", "truncate"] = Field(
        default="role", description="truncate = spec 04 §3 blueprint output[:n]"
    )
    role: str = "summarizer"
    max_words: int = 20
    truncate_chars: int = 100


class LTSSpec(Strict):
    enabled: bool = True
    controller: ControllerSpec = Field(default_factory=ControllerSpec)
    summarizer: SummarizerSpec = Field(default_factory=SummarizerSpec)
    max_keys: int = Field(default=12, description="keys injected into a team's prompt per step")
    max_value_chars: int = 20000
    background_admission: bool = Field(
        default=True, description="summarize + decide off the team's critical path (drained at run end)"
    )
    admission_concurrency: int = Field(default=2, ge=1, description="in-flight summarize+decide calls")
    ranking: Literal["relevance", "recency"] = Field(
        default="relevance", description="relevance = overlap with the team's last step; recency = blueprint"
    )
    inject_own: bool = Field(default=False, description="also show a team its own keys")
    inline_top: int = Field(
        default=2, ge=0, description="top-ranked keys whose value is inlined, once per team"
    )
    inline_chars: int = Field(default=1500, ge=0, description="chars of an inlined value")


class SchedulerSpec(Strict):
    kind: Literal["slots", "hal"] = "slots"
    max_active: int = 4
    starvation_ms: int = 30000


class TeamsSpec(Strict):
    k: int = Field(default=3, ge=1)
    role: str = "architect"
    orchestrator: Literal["autogen", "native"] = Field(
        default="native",
        description="native = built-in ReAct loop (default since 2026-10-13); autogen = spec 01 §2",
    )
    max_steps: int = 40
    token_budget: int = 200000
    stop_on_first_pass: bool = True
    fresh_continuation_tokens: int = Field(
        default=32768,
        ge=1,
        description="a fix round or follow-up on a conversation larger than this (estimated tokens) starts a "
        "new one: the brief, a note that the earlier work is in the worktree, and the findings",
    )


class AggregatorSpec(Strict):
    kind: Literal["llm", "test_score"] = Field(default="llm", description="spec 01 §4 step 9: LLM aggregator")
    role: str = "aggregator"
    judge_role: str = "judge"


class ObservabilitySpec(Strict):
    state_dir: Path = Path("~/.local/state/airlie")
    capture: bool = True
    retain_days: int = 14


FeedKind = Literal["channel_pointer", "pinned"]

#: Where the channel pointer sits under ``base_url``. The two hosts a feed actually runs on
#: address one document differently, so the difference is config rather than a guess.
FeedLayout = Literal["mirror", "release_asset"]


class FeedSpec(Strict):
    """How a build learns what the next release is.

    ``base_url`` is required for ``kind: channel_pointer`` and is where the channel document is
    fetched from; ``layout`` says how the path below it is built. A pinned feed may carry
    ``base_url`` too, but it is only a label there: the pinned manifest comes from ``path`` or
    ``pinned_version`` + ``pinned_digest``, never from ``base_url``, and a pinned directory is
    always laid out the way ``scripts/release_feed.py`` renders it.
    """

    kind: FeedKind = "channel_pointer"
    base_url: str | None = None
    layout: FeedLayout = Field(
        default="mirror",
        description=(
            "where the channel pointer document sits under update.feed.base_url (kind: channel_pointer)."
            ' "mirror" — the default, and what every existing config means — reads'
            " <base_url>/channels/<channel>.json: a host serving the directory layout the release"
            " renderer writes, which is what a customer's mirrored HTTPS base looks like."
            ' "release_asset" reads <base_url>/<pointer_release_tag>/<channel>.json: a release-asset'
            " host flattens the file name, so with base_url https://github.com/<org>/<repo>/releases/"
            "download and pointer_release_tag channel-pointers the reader asks for the exact URL the"
            " CI publisher uploads the pointer to. A pointer read that way names its release.json by"
            " absolute URL, which the reader requests as written. One layout is read, never both and"
            " never guessed from the host: a wrong layout is a wrong config, and it reads as a 404"
            " rather than quietly working off someone else's tree"
        ),
    )
    pointer_release_tag: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
        description=(
            "the release whose assets are the channel pointers: required by layout: release_asset"
            " (the CI publisher uploads them to one rolling release tagged channel-pointers), and"
            " left empty for layout: mirror, where nothing uses it"
        ),
    )
    channel: Literal["stable", "latest"] = "stable"
    path: str | None = None
    pinned_version: str | None = None
    pinned_digest: str | None = None
    registry_token_env: str | None = None

    @model_validator(mode="after")
    def _validate_feed_layout(self) -> FeedSpec:
        # The asset layout is one path segment away from the mirror layout, and both hosts answer
        # a wrong one the same way — 404 — so the pair is refused at load, not at first check.
        if self.kind != "channel_pointer" or self.layout != "release_asset":
            return self
        if not self.pointer_release_tag:
            raise ValueError(
                "update.feed.layout release_asset needs update.feed.pointer_release_tag"
                " (the release the channel pointers are assets of)"
            )
        return self


class CheckSpec(Strict):
    interval_s: int = Field(default=86_400, ge=3600)
    timeout_s: int = Field(default=10, ge=1)


class UpdateSpec(Strict):
    """Self-update settings. Off unless you ask for them.

    Nothing here is templated: the loader's ``${VAR}`` expansion covers engine blocks only, so a
    value under this section that contains ``${`` is rejected rather than reaching the fetcher
    verbatim, where it would become a confusing network error.
    """

    enabled: bool = False
    # Lets the Studio Updates tab exist while the product stays off by default.
    panel: bool = True
    feed: FeedSpec = Field(default_factory=FeedSpec)
    check: CheckSpec = Field(default_factory=CheckSpec)

    @model_validator(mode="after")
    def _validate_update(self) -> UpdateSpec:
        # Off means off: a checkout may carry this section before deciding where builds come from.
        if not self.enabled:
            return self
        feed = self.feed
        if feed.kind == "channel_pointer":
            if not feed.base_url or not feed.base_url.startswith("https://"):
                raise ValueError("a channel_pointer update.feed needs an https:// update.feed.base_url")
        elif feed.path is None and not (feed.pinned_version and feed.pinned_digest):
            raise ValueError(
                "a pinned update.feed needs update.feed.path or update.feed.pinned_version + pinned_digest",
            )
        fields = sorted(_dollar_brace_fields(self))
        if fields:
            joined = ", ".join(fields)
            raise ValueError(f"{joined} must be literal: airlie does not expand ${{VAR}} under update:")
        return self


def _dollar_brace_fields(spec: UpdateSpec) -> list[str]:
    """Paths of ``update:`` values that still contain a literal ``${``."""
    found: list[str] = []

    def walk(value: object, path: str) -> None:
        if isinstance(value, str):
            if "${" in value:
                found.append(path)
        elif isinstance(value, dict):
            for key, nested in value.items():
                walk(nested, f"{path}.{key}")
        elif isinstance(value, (list, tuple)):
            for index, nested in enumerate(value):
                walk(nested, f"{path}[{index}]")

    walk(spec.model_dump(mode="json"), "update")
    return found


PushHost = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9-]+)+$")]


class NotificationsSpec(Strict):
    """Web Push to installed phones and desktops."""

    contact: str | None = Field(
        default=None,
        pattern=r"^(mailto:[^@\s]+@[\w%-]+(\.[\w%-]+)+|https://[\w-]+(\.[\w-]+)+(:\d+)?(/\S*)?)$",
        description="who a push service may reach about this server: mailto:... or https://... (VAPID sub)",
    )
    vapid_key: Path | None = Field(
        default=None, description="the VAPID private key (default: observability.state_dir/vapid.pem)"
    )
    default_kinds: list[NotificationKind] = Field(
        default_factory=lambda: list(KINDS), description="kinds a person hears until they set their own"
    )
    push_hosts: list[PushHost] = Field(
        default_factory=lambda: [
            "push.apple.com",
            "fcm.googleapis.com",
            "push.services.mozilla.com",
            "notify.windows.com",
        ],
        description="push services a browser may subscribe through: an endpoint must be https on one of "
        "these hosts or a subdomain of one (serve POSTs to it)",
    )


def _origin_host_is_well_formed(host: str) -> bool:
    """A host, with an optional :port, that could actually be dialled. Ports are allowed because airlie is
    routinely served on one; an empty host or an empty port is a typo that would otherwise reach the IdP."""
    name, colon, port = host.partition(":")
    if not name:
        return False
    if not colon:
        return True
    return port.isdigit() and port != ""


class OIDCSpec(Strict):
    """auth.oidc: sign in to airlie with a company IdP
    (docs/superpowers/specs/2026-11-26-oidc-sign-in-design.md). Off by default, so an install that never
    mentions it keeps today's passkey and Tailscale sign-in unchanged. It changes who airlie trusts as a
    person and nothing else: repository access still comes from the GitHub App link."""

    enabled: bool = False
    issuer: str | None = Field(
        default=None,
        description="the IdP's issuer, exactly the `iss` it puts in an ID token; discovery reads "
        "<issuer>/.well-known/openid-configuration",
    )
    client_id: str | None = Field(
        default=None, description="the id the IdP knows airlie by; the required `aud` of an ID token"
    )
    client_secret_file: Path | None = Field(
        default=None,
        description="file holding the client secret (0600, like story.github_app.client_secret_file); a "
        "confidential client needs it to exchange the code, and it is never logged",
    )
    scopes: list[str] = Field(default_factory=lambda: ["openid", "profile", "email"])
    groups_claim: str | None = Field(
        default=None,
        description="the ID-token claim carrying group membership (Okta and Entra name it differently, so it "
        "is named rather than guessed); null reads no groups",
    )
    allowed_domains: list[str] = Field(
        default_factory=list, description="email domains allowed in; empty (default) allows every domain"
    )
    allowed_groups: list[str] = Field(
        default_factory=list,
        description="groups allowed in; non-empty needs groups_claim, and a token lacking it is refused",
    )
    session_hours: int = Field(
        default=12,
        ge=1,
        description="how long a session signed in through the IdP lasts, and is not renewed past; shorter "
        "auth.session_days because the IdP, not airlie, is what knows whether the person still works here",
    )
    admin_role_claim: str | None = Field(
        default=None,
        description="a claim whose values grant the admin role; null (default) makes every signed-in "
        "member and admin is granted in airlie, so an IdP group cannot silently mint admins",
    )
    external_url: str | None = Field(
        default=None,
        description="the origin airlie is reached at, e.g. https://airlie.acme.com; the OIDC redirect_uri is "
        "this plus a fixed path, so it is one configured value the IdP can match rather than a Host header "
        "guessed per request (serve runs uvicorn with proxy_headers off, so that header is caller-supplied)",
    )

    @field_validator("external_url")
    @classmethod
    def _external_url_is_an_origin(cls, value: str | None) -> str | None:
        """Same shape as the issuer, for a sharper reason: the redirect_uri is this plus a fixed path, so a
        path or a trailing slash here yields a URI no IdP has registered, and a Host-derived value would let a
        caller send the code exchange, and the client secret, to a host they chose."""
        if value is None:
            return None
        if not value.startswith("https://"):
            raise ValueError("external_url must be an https origin, e.g. https://airlie.acme.com")
        rest = value.removeprefix("https://")
        if not rest or "?" in rest or "#" in rest or "@" in rest:
            raise ValueError("external_url must be an https origin, e.g. https://airlie.acme.com")
        host, slash, _ = rest.partition("/")
        if slash:
            raise ValueError("external_url must carry no path; the redirect path is airlie's own")
        if not _origin_host_is_well_formed(host):
            raise ValueError("external_url must be an https origin, e.g. https://airlie.acme.com")
        return value

    @field_validator("issuer")
    @classmethod
    def _issuer_is_an_origin(cls, value: str | None) -> str | None:
        """The issuer is compared to the `iss` claim, so a trailing slash or a path here means no token ever
        matches and every sign-in is refused — which reads as the IdP being broken, not as a typo here."""
        if value is None:
            return None
        if not value.startswith("https://"):
            raise ValueError("auth.oidc.issuer must be an https:// URL")
        rest = value.removeprefix("https://")
        if not rest or "/" in rest or "?" in rest or "#" in rest:
            raise ValueError(
                "auth.oidc.issuer must be an https origin with no path, e.g. https://acme.okta.com"
            )
        if "@" in rest:
            raise ValueError("auth.oidc.issuer must carry no user info")
        return value


class AuthSpec(Strict):
    """Who may use `task serve` as a person (docs/superpowers/plans/2026-10-17-sign-in.md)."""

    tailscale: bool = Field(
        default=False,
        description="trust the Tailscale-User-Login header `tailscale serve` adds (loopback requests only)",
    )
    trusted_proxies: list[str] = Field(
        default_factory=list,
        description=(
            "addresses or CIDRs of the reverse proxies that may speak for a client, e.g. [127.0.0.1] or "
            "[172.17.0.0/16]: only from these peers are X-Forwarded-For, X-Forwarded-Proto and "
            "Tailscale-User-Login read (auth.tailscale alone still covers `tailscale serve` reaching us "
            "over loopback). Empty (default) trusts no proxy, so a peer's forwarded headers change nothing "
            "until it is listed here; naming a loopback address also means loopback is no longer the machine "
            "itself, and the fresh-install bootstrap admin stops applying"
        ),
    )
    rp_id: str | None = Field(default=None, description="WebAuthn relying party (default: the request host)")
    origins: list[str] = Field(
        default_factory=list, description="WebAuthn origins (default: https://<rp_id> and http localhost)"
    )
    session_days: int = Field(
        default=30, ge=1, description="how long a sign-in lasts idle; one used past half this is renewed"
    )
    invite_hours: int = Field(default=24, ge=1, description="how long an invite link may be used")
    operator_label: str = Field(
        default=DEFAULT_OPERATOR_LABEL,
        min_length=1,
        description="who the sign-in and invite screens say to ask for an invite; defaults to the role "
        "phrase 'your administrator'. A personal name ('Noah'), an organization ('Acme Inc') or another "
        "role are all fine. The one place the install names its operator, so the same build serves a "
        "personal dogfood and a corporate one. It reaches an anonymous visitor (GET /v1/auth/operator) "
        "because that is the copy their screen already prints, so it is not a place to keep a secret",
    )

    @field_validator("operator_label")
    @classmethod
    def _operator_label_says_something(cls, value: str) -> str:
        """A label of spaces would render the sentence as a hole — exactly the blank the UI's fallback
        exists to prevent — and the caller would have no idea the key was what did it."""
        if not value.strip():
            raise ValueError("auth.operator_label needs a word to show, not only whitespace")
        return value

    @field_validator("trusted_proxies")
    @classmethod
    def _trusted_proxies_are_addresses(cls, value: list[str]) -> list[str]:
        """An entry that does not parse would match no peer and read as 'the proxy setting does not work',
        so a typo is a config error at load instead of a silent no-op."""
        for entry in value:
            try:
                ip_network(entry, strict=False)
            except ValueError:
                raise ValueError(
                    "each entry must be an IP address or CIDR, e.g. 127.0.0.1 or 172.17.0.0/16"
                ) from None
        return value

    oidc: OIDCSpec = Field(default_factory=OIDCSpec)


class MemorySpec(Strict):
    """Host memory expectations checked by `task doctor` (wiki build-spec 01 §1)."""

    wired_limit_mb: int = 106496
    os_reserve_gb: float = Field(default=12.0, description="OS + orchestrator reservation (spec 01 §1)")


class RouterSpec(Strict):
    kind: Literal["chief"] = "chief"
    ambiguous_gap: float = Field(default=0.15, ge=0.0, le=1.0)
    min_confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class ReviewSpec(Strict):
    enabled: bool = True
    role: str = "reviewer"
    roles: list[str] = Field(default_factory=lambda: ["architect", "security"])
    rounds: int = Field(
        default=1, ge=0, description="fix rounds after request_changes with a blocking finding"
    )
    diff_chars: int = Field(default=40000, ge=0)
    files_chars: int = Field(default=20000, ge=0)


class StudioSpec(Strict):
    chief_role: str = "chief"
    max_subtasks: int = Field(default=12, ge=1)
    max_rounds: int = Field(default=2, ge=1, description="chief plan rounds (delegate after synthesis)")
    parallel: int = Field(default=3, ge=1, description="independent subtasks in flight")
    result_chars: int = Field(default=6000, ge=0, description="chars of a dependency's result in a brief")
    review: ReviewSpec = Field(default_factory=ReviewSpec)
    done_check: bool = Field(
        default=True,
        description="a coder that stops 'done' on a brief with acceptance criteria is handed its diff and "
        "asked to tick each criterion, and fix a miss, before the reviewer sees it",
    )
    done_check_steps: int = Field(default=12, ge=1, description="steps the done-check may spend on a miss")


class JiraStatusesSpec(Strict):
    intake: str = Field(default="To Do", description="issues waiting to be built (story:tick takes the top)")
    building: str = "In Progress"
    review: str = "In Review"
    blocked: str | None = Field(default="Blocked", description="null: a stopped issue stays where it is")
    done: str = Field(default="Done", description="finished issues (board import-jira reads them as done)")


class JiraSpec(Strict):
    site: str | None = Field(default=None, description="https://NAME.atlassian.net; ATLASSIAN_BASE_URL wins")
    project: str | None = Field(default=None, description="project key, e.g. AIR; ATLASSIAN_PROJECT_KEY wins")
    email: SecretStr | None = Field(
        default=None, description="your Atlassian account email (a credential); ATLASSIAN_EMAIL wins"
    )
    token: SecretStr | None = Field(
        default=None, description="API token; ATLASSIAN_API_KEY wins (keep it in .env, not here)"
    )
    statuses: JiraStatusesSpec = Field(default_factory=JiraStatusesSpec)
    jql: str | None = Field(
        default=None,
        description='the issues story:tick takes, in order (default: project = "<project>" AND '
        'status = "<statuses.intake>" ORDER BY Rank ASC)',
    )
    api_url: str | None = Field(
        default=None,
        description="REST base (default <site>/rest/api/3); a scoped token needs "
        "https://api.atlassian.com/ex/jira/<cloudId>/rest/api/3",
    )


class GitHubAppSpec(Strict):
    """story.github_app: publish as a GitHub App's bot (docs/integrations/story.md, Publishing as a bot)."""

    app_id: int | None = Field(
        default=None, ge=1, description="set: publish as the app's bot; null: with your gh login and SSH key"
    )
    key_file: Path = Field(
        default=Path("~/.config/airlie/github-app.pem"),
        description="the app's private key (PEM, keep it 0600); expanded at use, never logged",
    )
    api_url: str = Field(
        default="https://api.github.com",
        description="GitHub's REST API: https://, or http:// on this machine (tests); no user or password",
    )
    client_id: str | None = Field(
        default=None,
        description="the App's client id (airlie.local.yaml); null: nobody can link a GitHub account",
    )
    client_secret_file: Path | None = Field(
        default=None,
        description="the App's client secret (0600); needed to refresh a user token and to revoke a grant",
    )
    token_key_file: Path = Field(
        default=Path("~/.config/airlie/github-user-tokens.key"),
        description="the 32-byte key the user tokens are sealed with; made 0600 on first use, never logged",
    )
    oauth_url: str = Field(
        default="https://github.com",
        description="GitHub's OAuth host (device flow): https://, or http:// on this machine (tests)",
    )


class SupervisorSpec(Strict):
    """Layer 1 of the supervisor (spec 2026-10-22): an advisory second reader that triages a stuck role.
    Off in the schema so other configs and tests are unchanged; airlie.yaml turns it on for the trial."""

    enabled: bool = False
    role: str = Field(
        default="supervisor", description="the role that triages; it runs on the reviewer model"
    )
    per_layer: int = Field(default=6, ge=1, description="the most triages a layer gets before today's text")
    timeout_s: float = Field(default=300.0, gt=0, description="one triage's wall-clock cap")
    trace_steps: int = Field(default=6, ge=1, description="the role's recent steps shown to the supervisor")
    recall: int = Field(default=3, ge=0, description="past ledger fixes shown to the supervisor")


class PlanSpec(Strict):
    """How the architect plans an epic into stories (P3 of the planning line, 2026-10-24)."""

    max_stories: int = Field(
        default=8, ge=1, description="the most stories a plan may hold; more goes back to the architect"
    )
    max_scope_files: int = Field(
        default=8,
        ge=1,
        description="the most files one story's scope may name: a story that touches more is split",
    )
    round_steps: int = Field(
        default=5,
        ge=0,
        description="the architect plans an epic in rounds of this many steps (a plan after each, the next "
        "round refines it); 0 plans in one go",
    )
    max_rounds: int = Field(
        default=3,
        ge=1,
        description="the most rounds an epic is planned in, whatever the architect's steps would give",
    )


class SpecsSpec(Strict):
    """The specs phase: an initiative becomes a core epic and extensions (P4 of the planning line,
    2026-10-25). Off in the schema, as the supervisor is, so other configs and tests are unchanged;
    airlie.yaml turns it on."""

    enabled: bool = False
    product_role: str = "product"
    consultable: list[str] = Field(
        default_factory=lambda: ["architect", "ux", "design", "security", "docs", "research"],
        description="the roles product may ask in a round of the imagining",
    )
    max_questions: int = Field(default=5, ge=0, description="the most questions product asks the person")
    max_rounds: int = Field(
        default=3, ge=1, description="the most rounds of consultation before the epics are due"
    )
    max_asks_per_round: int = Field(default=4, ge=1)
    max_consultations: int = Field(default=8, ge=0, description="the most consultations in all")
    consult_steps: int = Field(default=8, ge=1, description="steps a consulted seat gets")
    consult_chars: int = Field(
        default=4_000, ge=200, description="characters of a seat's answer that reach product's conversation"
    )
    product_steps: int = Field(default=12, ge=1, description="product's steps per turn")
    read_steps: int = Field(
        default=6, ge=1, description="steps the architect gets to read one epic as its planner"
    )
    mockup_options: int = Field(default=3, ge=2, description="directions ux names, and pages design draws")
    revisions: int = Field(
        default=1, ge=0, description="revisions by product a person's comment on an epic gets"
    )
    attempts: int = Field(default=2, ge=1, description="tries at a reply that parses before the phase blocks")
    min_samples: int = Field(
        default=3, ge=1, description="published stories of one size before their median prices that size"
    )
    default_hours: dict[str, float] = Field(
        default_factory=lambda: {"S": 1.0, "M": 5.0, "L": 8.0},
        description="the price of a story by size until the ledger has samples (the rough medians of the "
        "ledger on 2026-10-24: eight published stories)",
    )
    size_scale: dict[str, float] = Field(
        default_factory=lambda: {"S": 0.6, "M": 1.0, "L": 1.8},
        description="a size's share of the overall median when it has too few samples of its own",
    )


class AmigosSpec(Strict):
    """The story meeting (P2 of the planning line, 2026-10-24): product, the architect and the tester agree a
    story's requirements, changes and proof in one group chat before any layer is built."""

    enabled: bool = Field(
        default=True,
        description="hold the meeting; false: the architect's split is the agreement, with no proof plan",
    )
    max_turns: int = Field(
        default=12,
        ge=4,
        description="the most turns the meeting takes (the checker's count too); at the cap each owner's "
        "part stands and the open objections are recorded",
    )
    max_scope_files: int = Field(
        default=5, ge=1, description="the most files a layer may name: the sizing rule as a number"
    )
    tool_iterations: int = Field(
        default=3,
        ge=0,
        description="read-only tool rounds an agent may take inside one turn (0: no tools in the meeting)",
    )


BUDGET_STAGES = (
    "survey",
    "refine",
    "questions",
    "imagine",
    "amigos",
    "plan",
    "package",
    "layer",
    "review",
    "publish",
)
"""The stages a card's cost is kept for (planning-line P5b, D8): `story.budgets` has an entry for each."""


class BudgetSpec(Strict):
    """What one stage of one card is expected to cost: recorded, warned at 80 percent and noted at 100, never
    enforced (the stage's own caps stay the only stops)."""

    wall_s: int = Field(ge=1, description="seconds of wall-clock")
    tokens: int = Field(ge=1, description="tokens processed, prompt and completion, over the stage's steps")


class LineSpec(Strict):
    """What the line costs per stage. The scheduler and control keys this class used to carry
    (`tick_s`, `serve_ticks`, `fanout`, `decode_floor_tps`, `consult_context`, `home_repo`,
    `transient_retries`, `mutation_cards`) went with the beat they configured."""

    budgets: dict[str, BudgetSpec] = Field(
        default_factory=dict,
        description="per stage (survey, refine, questions, imagine, amigos, plan, package, layer, review, "
        "publish): the wall-clock and tokens a card's stage is expected to cost (airlie.yaml has them)",
    )

    @model_validator(mode="after")
    def _budgets_name_stages(self) -> LineSpec:
        unknown = sorted(set(self.budgets) - set(BUDGET_STAGES))
        if unknown:
            raise ValueError(
                f"line.budgets names {', '.join(unknown)}; the stages are {', '.join(BUDGET_STAGES)}"
            )
        return self


class StorySpec(Strict):
    repo: Path | None = Field(
        default=None,
        description="the repository a written request (--text) is built in (--repo wins); a Jira issue's "
        "comes from its repo:<owner>/<name> label",
    )
    repos_root: Path = Field(
        default=Path("~/git"),
        description="where a Jira issue's repo:<owner>/<name> label finds its checkout: the directory named "
        "<name>, in any case",
    )
    test_cmd: str | None = Field(
        default=None,
        description="a test command airlie_run accepts (its default); a story's gate comes from its "
        "repository's AGENTS.md",
    )
    trunk: str = Field(default="main", description="the stack's base branch")
    remote: str = "origin"
    topology: str = Field(default="studio", description="the profile story runs load")
    publish: Literal["single", "stack", "none"] = Field(
        default="stack",
        description="how the story's layers are published: stack = one draft PR per layer (gh stack, "
        "today's behaviour); single = one draft PR on the top layer's branch, holding every layer's "
        "commit in layer order; none = nothing is pushed or opened and GitHub is never asked (no bot "
        "token): the story ends at review with its layer branches local (the story bench's no-publish "
        "runs, 2026-11-06)",
    )
    composer: bool = Field(default=False, description="run the story through the workflow composer")
    max_layers: int = Field(default=5, ge=1)
    max_layer_criteria: int = Field(
        default=3,
        ge=0,
        description="the most acceptance criteria the architect aims to put in one layer, since a layer's "
        "whole package of tests is written in one reply; a soft cap: a plan with a layer over it goes to the "
        "studio's reviewer once, which says split (the plan goes back with its suggestion) or keep; "
        "0 = no cap",
    )
    stage_attempts: int = Field(
        default=2, ge=1, description="tries for the story and the layer plan before the issue is blocked"
    )
    plan_round_steps: int = Field(
        default=5,
        ge=0,
        description="the architect plans in rounds of this many steps (a plan after each, the next round "
        "refines it) and stops when a round leaves the plan unchanged; 0 plans in one go, as before",
    )
    plan_max_rounds: int = Field(
        default=3,
        ge=1,
        description="the most rounds the architect plans in, whatever its role's step allowance would give",
    )
    survey: bool = Field(
        default=True,
        description="while product refines the request, the architect reads the code it touches and takes "
        "notes the layer planning starts from",
    )
    dossier: bool = Field(
        default=True,
        description="each step's brief carries the files the story's earlier steps read (at the commit it "
        "reads), so it does not read them again: lever P2 of the performance plan; on since its A/B "
        "(2026-10-29: 31% faster on roman, 38% fewer calls, quality held)",
    )
    product_role: str = "product"
    architect_role: str = "architect"
    build_role: str = "architect"
    package_attempts: int = Field(
        default=2,
        ge=1,
        description="tries the architect gets at one layer's package before the story stops: a package that "
        "fails the readiness check (parse, lint, covers, imports, red on the base) goes back to it with the "
        "findings",
    )
    layer_attempts: int = Field(
        default=2,
        ge=1,
        description="builds of one layer, each re-planned from the last gate's output, before the story "
        "stops: a layer whose gate is still red after the coder's follow-up goes back to the architect",
    )
    package_steps: int = Field(
        default=12,
        ge=1,
        description="steps the architect gets to read before it writes a layer's package",
    )
    package_tools: bool = Field(
        default=False,
        description="the architect writes a layer's tests into its checkout with write_file and edit_file "
        "and replies with the package JSON alone, where off it writes every test file into one reply (the "
        "tool-written packages design, 2026-11-06), in the drafting conversation and in each retry",
    )
    package_write_chars: int = Field(
        default=12_000,
        ge=1_000,
        description="with package_tools: the most text one write_file or edit_file call of the architect's "
        "takes (about 3k tokens), so a file is written with its first tests and the rest added after",
    )
    supervisor: SupervisorSpec = Field(default_factory=SupervisorSpec)
    plan: PlanSpec = Field(default_factory=PlanSpec)
    specs: SpecsSpec = Field(default_factory=SpecsSpec)
    resume_attempts: int = Field(
        default=1,
        ge=0,
        description="how many times the tick moves a story the line blocked back to approved (a rebuild, not "
        "a person's morning) before the epic it belongs to is re-planned; 0 re-plans at once",
    )
    amigos: AmigosSpec = Field(default_factory=AmigosSpec)
    jira: JiraSpec = Field(default_factory=JiraSpec)
    github_app: GitHubAppSpec = Field(default_factory=GitHubAppSpec)
    board: Literal["jira", "local"] = Field(
        default="local",
        description="where stories come from: airlie's own board (board:, the default) or the Jira project "
        "(story.jira)",
    )


class BoardSpec(Strict):
    """airlie's own board (initiative → epic → story → subtask) in observability.state_dir/board.sqlite."""

    prefix: str = Field(default="AIR", description="item keys are <prefix>-<n>, like Jira issue keys")

    @model_validator(mode="after")
    def _prefix_is_a_key_prefix(self) -> BoardSpec:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]+", self.prefix, re.ASCII):
            raise ValueError("board.prefix must be letters, digits or _ starting with a letter")
        return self


TOPOLOGY_KINDS: tuple[str, ...] = ("single", "teams", "fork", "studio")


class TopologySpec(Strict):
    kind: Literal["single", "teams", "fork", "studio"] = Field(
        default="teams",
        description="single = one agent (teams k=1, no LTS); teams = spec K teams + LTS; "
        "fork = fork-when-stuck; studio = chief + router + specialists (2026-10-13)",
    )
    profiles: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="per-kind partial configs deep-merged over this file when that kind is selected; "
        "`extends: <profile>` chains",
    )


class ForkSpec(Strict):
    width: int = Field(default=2, ge=1, description="children per fork point")
    after_failures: int = Field(default=2, ge=1, description="consecutive failing run_tests = stuck")
    child_steps: int = Field(default=15, ge=1, description="steps a child gets before resolve")
    max_rounds: int = Field(default=3, ge=0)
    max_total_steps: int = Field(default=120, ge=1, description="steps across every branch of a run")
    diversify: Literal["hypotheses", "temperature"] = "hypotheses"
    hypothesis_role: str = Field(default="judge", description="role that lists root-cause hypotheses")
    temperatures: list[float] = Field(default=[0.3, 0.7], min_length=1)


class RunsSpec(Strict):
    max_concurrent: int = Field(default=2, ge=1, description="system-wide in-flight start_workflow runs")


class RepoMapSpec(Strict):
    enabled: bool = Field(default=True, description="inject a deterministic repository map before the goal")
    max_chars: int = Field(default=6000, ge=0)
    depth: int = Field(
        default=3, ge=1, description="directory depth shown; deeper paths collapse to 'dir/ …'"
    )
    story_chars: int = Field(
        default=3000,
        ge=0,
        description="the cap for a story's survey and layer planning map, focused on the paths their briefs "
        "name; a story's other stages get no map (their briefs carry the files)",
    )


class AirlieConfig(Strict):
    version: Literal[1] = 1
    engines: dict[str, EngineSpec]
    models: dict[str, ModelSpec]
    roles: dict[str, RoleSpec]
    tools: ToolsSpec = Field(default_factory=ToolsSpec)
    mcp: dict[str, MCPServerSpec] = Field(default_factory=dict)
    lts: LTSSpec = Field(default_factory=LTSSpec)
    scheduler: SchedulerSpec = Field(default_factory=SchedulerSpec)
    teams: TeamsSpec = Field(default_factory=TeamsSpec)
    aggregator: AggregatorSpec = Field(default_factory=AggregatorSpec)
    observability: ObservabilitySpec = Field(default_factory=ObservabilitySpec)
    update: UpdateSpec = Field(default_factory=UpdateSpec)
    auth: AuthSpec = Field(default_factory=AuthSpec)
    notifications: NotificationsSpec = Field(default_factory=NotificationsSpec)
    memory: MemorySpec = Field(default_factory=MemorySpec)
    repo_map: RepoMapSpec = Field(default_factory=RepoMapSpec)
    topology: TopologySpec = Field(default_factory=TopologySpec)
    fork: ForkSpec = Field(default_factory=ForkSpec)
    router: RouterSpec = Field(default_factory=RouterSpec)
    runs: RunsSpec = Field(default_factory=RunsSpec)
    studio: StudioSpec = Field(default_factory=StudioSpec)
    story: StorySpec = Field(default_factory=StorySpec)
    workflows: dict[str, WorkflowSpec] = Field(default_factory=dict)
    board: BoardSpec = Field(default_factory=BoardSpec)
    line: LineSpec = Field(default_factory=LineSpec)
    web: WebSpec = Field(default_factory=WebSpec)
    chat: ChatSpec = Field(default_factory=ChatSpec)
    lhr: LhrSpec = Field(default_factory=LhrSpec)
    bridge: BridgeSpec = Field(default_factory=BridgeSpec)
    telegram: TelegramSpec = Field(default_factory=TelegramSpec)
    companion: CompanionSpec = Field(default_factory=CompanionSpec)
    manager: ManagerSpec = Field(default_factory=ManagerSpec)
    boxes: BoxesSpec = Field(default_factory=BoxesSpec)
    source_path: Path | None = Field(default=None, exclude=True, description="set by load_config")

    # ---- cross-reference checks (run by load_config after path resolution) ----
    def validate_references(self) -> list[str]:
        """Return human-readable problems; empty means consistent."""
        problems: list[str] = []
        # No public_url means the polling transport, which is the default: a server behind a NAT needs
        # no inbound surface, and only an explicit public_url opts into the webhook.
        if self.telegram.enabled and self.telegram.public_url and not self.telegram.webhook_secret:
            problems.append("telegram.public_url needs a webhook secret (telegram.webhook_secret)")
        for field_name in ("telegram_user_id", "airlie_user_id"):
            values = [getattr(user, field_name) for user in self.telegram.users]
            problems += [
                f"telegram.users has duplicate {field_name} {value!r}"
                for value in dict.fromkeys(values)
                if values.count(value) > 1
            ]
        for name, w in self.workflows.items():
            problems.extend(f"{name}: {p}" for p in validate_workflow(w.model_dump()))
        if self.story.composer:  # fail at load, not when the first story reaches the composer
            problems += [
                f"story.composer is on but workflows.{name} is missing"
                for name in ("story", "layer")
                if name not in self.workflows
            ]
        if "task" in self.chat.model_fields_set:  # the defaults name roles a small config may not have
            task = self.chat.task
            problems += [
                f"chat.task names role '{r}', which is not in roles ({sorted(self.roles)})"
                for r in dict.fromkeys([task.default_role, *task.roles])
                if r not in self.roles
            ]
            if task.default_role not in task.roles:
                problems.append(f"chat.task.default_role '{task.default_role}' is not in chat.task.roles")
        problems += [
            f"chat.agents names role '{r}', which is not in roles ({sorted(self.roles)})"
            for r in dict.fromkeys(self.chat.agents)
            if r not in self.roles
        ]
        if "github_app" in self.chat.sources and self.story.github_app.app_id is None:
            problems.append("chat.sources lists github_app, which needs story.github_app.app_id")
        oidc = self.auth.oidc
        if oidc.enabled:  # an IdP that cannot finish a sign-in should fail at load, not on the callback
            for field_name in ("issuer", "client_id", "client_secret_file", "external_url"):
                if getattr(oidc, field_name) is None:
                    problems.append(f"auth.oidc.enabled needs auth.oidc.{field_name}")
        if oidc.allowed_groups and oidc.groups_claim is None:
            problems.append(
                "auth.oidc.allowed_groups needs auth.oidc.groups_claim, the claim that carries them; "
                "without it nothing is gated and everyone is allowed"
            )
        served_by: dict[str, list[str]] = {m: [] for m in self.models}
        for ename, e in self.engines.items():
            for m in e.models:
                if m not in self.models:
                    problems.append(
                        f"engines.{ename}.models names '{m}', which is not in models ({sorted(self.models)})"
                    )
                else:
                    served_by[m].append(ename)
        for rname, r in self.roles.items():
            if r.on_context_full not in ("stop", "trim"):
                problems.append(f"roles.{rname}.on_context_full must be one of: stop, trim")
            thinks = r.thinking or r.think_when_red
            if thinks and r.thinking_budget is not None and r.max_tokens <= r.thinking_budget:
                problems.append(
                    f"roles.{rname}.max_tokens ({r.max_tokens}) must be larger than "
                    f"roles.{rname}.thinking_budget ({r.thinking_budget}): max_tokens caps the thinking and "
                    "the answer together, so the model can think its way to the cap and never answer. "
                    "Raise max_tokens, lower thinking_budget, or set thinking_budget: null (no cap)"
                )
            if r.model not in self.models:
                problems.append(
                    f"roles.{rname}.model names '{r.model}', which is not in models ({sorted(self.models)})"
                )
                continue
            engines = served_by[r.model]
            if not engines:
                problems.append(
                    f"models.{r.model} (used by roles.{rname}) is served by no engine; "
                    "add it to an engine's models list"
                )
            elif len(engines) > 1:
                problems.append(
                    f"models.{r.model} is served by more than one engine ({', '.join(engines)}); pick one"
                )
            if not r.prompt.is_file():
                problems.append(f"roles.{rname}.prompt file not found: {r.prompt}")
            for t in r.tools or []:
                if t not in KNOWN_TOOLS:
                    problems.append(
                        f"roles.{rname}.tools names '{t}', which is not a tool ({sorted(KNOWN_TOOLS)})"
                    )
            effective = set(r.tools if r.tools is not None else self.tools.builtin)
            if effective & {"web_search", "web_fetch"} and effective & MUTATING_TOOLS:
                problems.append(
                    f"role '{rname}': web tools cannot be combined with mutating tools "
                    f"({', '.join(sorted(effective & MUTATING_TOOLS))})"
                )
            for label, d in (("skills", r.skills), ("knowledge", r.knowledge)):
                if d is not None and not d.is_dir():
                    problems.append(f"roles.{rname}.{label}: {d} is not a directory")
        for label, role in (
            ("teams.role", self.teams.role),
            ("lts.summarizer.role", self.lts.summarizer.role),
            ("lts.controller.judge_role", self.lts.controller.judge_role),
            ("aggregator.role", self.aggregator.role),
            ("aggregator.judge_role", self.aggregator.judge_role),
            ("fork.hypothesis_role", self.fork.hypothesis_role),
        ):
            if role not in self.roles:
                problems.append(f"{label} names '{role}', which is not in roles ({sorted(self.roles)})")
        sup = self.story.supervisor
        if sup.enabled and sup.role not in self.roles:
            problems.append(f"story.supervisor.role '{sup.role}' is not a role ({sorted(self.roles)})")
        specs = self.story.specs
        for table, prices in (("default_hours", specs.default_hours), ("size_scale", specs.size_scale)):
            if set(prices) != {"S", "M", "L"}:
                problems.append(
                    f"story.specs.{table} needs exactly the sizes S, M and L (got {sorted(prices)})"
                )
        if specs.enabled:
            if specs.product_role not in self.roles:
                problems.append(
                    f"story.specs.product_role '{specs.product_role}' is not a role ({sorted(self.roles)})"
                )
            problems += [
                f"story.specs.consultable names '{name}', which is not in roles ({sorted(self.roles)})"
                for name in specs.consultable
                if name not in self.roles
            ]
        if self.topology.kind == "studio":
            need = [("studio.chief_role", self.studio.chief_role)]
            if self.studio.review.enabled:
                need.append(("studio.review.role", self.studio.review.role))
                need += [("studio.review.roles", x) for x in self.studio.review.roles]
            for label, role in need:
                if role not in self.roles:
                    problems.append(f"{label} names '{role}', which is not in roles ({sorted(self.roles)})")
        if self.bridge.job_bus_url:
            keys = [repo.key for repo in self.bridge.allowed_repos]
            if len(keys) != len(set(keys)):
                problems.append("bridge.allowed_repos keys must be unique")
            defaults = [repo for repo in self.bridge.allowed_repos if repo.default]
            if len(defaults) > 1:
                problems.append("bridge.allowed_repos: at most one default: true")
            for repo in self.bridge.allowed_repos:  # not `r`: the roles loop above typed it a RoleSpec
                if not repo.path.is_absolute():
                    problems.append(f"bridge.allowed_repos.{repo.key}.path must be an absolute path")
        return problems

    def engine_for_model(self, model: str) -> str:
        for ename, e in self.engines.items():
            if model in e.models:
                return ename
        raise KeyError(model)

    def engine_for_role(self, role: str) -> str:
        return self.engine_for_model(self.roles[role].model)

    def mentions(self, text: str, stored: Sequence[str] = ()) -> list[Mention]:
        """The agents `text` addresses with `@name`: one accessor, so a caller reads one thing off config.
        `stored` are the person's own agent names, which join the configured roles as addressable."""
        from airlie.chat.mentions import mentions as parse

        return parse(self, text, stored)

    def agent_suggestions(self, pattern: str, stored: Sequence[str] = ()) -> list[str]:
        """The agents to offer for what has been typed after an `@`."""
        from airlie.chat.mentions import suggestions

        return suggestions(self, pattern, stored)
