"""The digest pass: what it reads, what it writes, and what it refuses. The fake engine stands in
for the distiller's call; the fake connection (the injected-connection pattern from
tests/unit/test_companion_store.py) stands in for Postgres. The real-app pass — turn, stream end,
background digest — is the functional test's."""

from __future__ import annotations

from pathlib import Path

from airlie.chat.threads import StoredMessage, Thread
from airlie.companion.digest import MAX_MESSAGES_PER_PASS, MESSAGE_CHARS, Distiller
from airlie.companion.memory import refuse_secret_shaped
from airlie.companion.store import CompanionStore
from airlie.engine.types import EngineError, GenRequest, GenResult
from tests.support.serve_chat import chat_cfg

POINTS = (
    '{"kind": "preference", "text": "Prefers the morning swim."}\n'
    '{"kind": "fact", "text": "Lives in Atlanta."}'
)


class FakeCursor:
    def __init__(self, rows: list[tuple] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple]:
        return list(self._rows)


class FakeConnection:
    """Answers the statements a digest pass issues: the DDL, the watermark read, the inserts."""

    def __init__(self) -> None:
        self.knowledge: list[dict[str, object]] = []
        self.statements: list[str] = []

    def execute(self, sql: str, params: tuple = ()) -> FakeCursor:
        self.statements.append(sql)
        if sql.startswith("create"):
            return FakeCursor()
        if sql.startswith("insert into knowledge"):
            names = (
                "id",
                "owner",
                "text",
                "kind",
                "source",
                "trust",
                "source_thread",
                "source_seq",
                "origin_chat",
                "origin_thread",
                "embedding",
            )
            self.knowledge.append(dict(zip(names, params, strict=True)))
            return FakeCursor(rowcount=1)
        if sql.startswith("select coalesce(max(source_seq)"):
            no_seq, owner, thread = params
            seqs = [
                int(r["source_seq"])
                for r in self.knowledge
                if r["owner"] == owner and r["source_thread"] == thread
            ]
            return FakeCursor([(max(seqs) if seqs else int(no_seq),)])
        raise AssertionError(f"unexpected SQL: {sql}")

    def close(self) -> None:
        pass


class FakeEngine:
    def __init__(self, text: str = "", error: str | None = None) -> None:
        self._text = text
        self._error = error
        self.requests: list[GenRequest] = []
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def generate(self, req: GenRequest, on_token=None) -> GenResult:
        self.requests.append(req)
        if self._error is not None:
            raise EngineError(self._error)
        return GenResult(
            text=self._text,
            reasoning="",
            tool_calls=[],
            finish_reason="stop",
            prompt_tokens=0,
            completion_tokens=0,
        )


def msg(i: int) -> StoredMessage:
    role = "user" if i % 2 == 0 else "assistant"
    return StoredMessage(f"m{i}", role, [{"type": "text", "text": f"message {i}"}], float(i))


def thread(n: int = 4, kind: str = "plain", thread_id: str = "t1") -> Thread:
    return Thread(
        id=thread_id,
        owner="noah",
        kind=kind,
        title="",
        created=0.0,
        updated=0.0,
        messages=[msg(i) for i in range(n)],
    )


def world(tmp_path: Path, engine: FakeEngine) -> tuple[Distiller, FakeConnection, Thread]:
    cfg = chat_cfg(tmp_path, distiller=True)
    conn = FakeConnection()
    store = CompanionStore(connect=lambda: conn)
    return Distiller(store, cfg, engine_for=lambda: engine), conn, thread()


def transcript_of(engine: FakeEngine) -> str:
    return str(engine.requests[0].messages[0].content)


async def test_a_pass_writes_the_points_the_model_emitted(tmp_path: Path) -> None:
    engine = FakeEngine(POINTS)
    distiller, conn, t = world(tmp_path, engine)
    written = await distiller.digest_thread("noah", t)
    assert written == 2
    assert [r["text"] for r in conn.knowledge] == ["Prefers the morning swim.", "Lives in Atlanta."]
    row = conn.knowledge[0]
    assert row["source"] == "digest" and row["trust"] == 2  # F4: trust comes from the source
    assert row["owner"] == "noah" and row["source_thread"] == "t1"
    assert row["source_seq"] == len(t.messages) - 1  # the pass covered through the last message
    assert row["origin_thread"] == "t1"
    assert engine.started and engine.stopped


async def test_the_pass_reads_only_messages_after_the_watermark(tmp_path: Path) -> None:
    engine = FakeEngine(POINTS)
    distiller, conn, t = world(tmp_path, engine)
    conn.knowledge.append(
        {
            "owner": "noah",
            "source_thread": "t1",
            "source_seq": 1,
            "text": "old",
            "kind": "fact",
            "source": "digest",
            "trust": 2,
            "id": "x",
            "origin_chat": "",
            "origin_thread": "t1",
            "embedding": None,
        }
    )
    await distiller.digest_thread("noah", t)
    said = transcript_of(engine)
    assert "message 2" in said  # the person's message after the watermark
    assert "message 3" not in said  # the assistant's voice is not input to the distiller
    assert "message 0" not in said and "message 1" not in said


async def test_the_transcript_carries_the_persons_messages_only(tmp_path: Path) -> None:
    """The first real-person run stored Bubbles's own suggestions as the person's preferences —
    the transcript now carries the person's messages and nothing else, so the failure mode is
    removed rather than prompted around."""
    engine = FakeEngine("")
    distiller, _, t = world(tmp_path, engine)
    await distiller.digest_thread("noah", t)
    said = transcript_of(engine)
    for i in range(len(t.messages)):
        if i % 2 == 0:
            assert f"message {i}" in said
        else:
            assert f"message {i}" not in said


async def test_a_secret_shaped_point_is_refused_and_the_clean_one_still_stands(tmp_path: Path) -> None:
    engine = FakeEngine(
        '{"kind": "fact", "text": "Lives in Atlanta."}\n'
        '{"kind": "secret", "text": "the api_key=sk-aaaa1111222233334444 is in the env"}'
    )
    distiller, conn, t = world(tmp_path, engine)
    assert await distiller.digest_thread("noah", t) == 1
    assert [r["text"] for r in conn.knowledge] == ["Lives in Atlanta."]


async def test_an_engine_failure_skips_the_pass_and_holds_the_watermark(tmp_path: Path) -> None:
    engine = FakeEngine(error="the engine is down")
    distiller, conn, t = world(tmp_path, engine)
    assert await distiller.digest_thread("noah", t) == 0  # never raises: a failed digest is a log line
    assert conn.knowledge == []
    assert engine.stopped  # the engine is freed even on failure


async def test_a_prose_reply_yields_nothing(tmp_path: Path) -> None:
    engine = FakeEngine("I found these facts:\n- Noah likes pasta\n- Noah swims")
    distiller, conn, t = world(tmp_path, engine)
    assert await distiller.digest_thread("noah", t) == 0
    assert conn.knowledge == []  # the watermark holds: the next turn retries


async def test_repository_threads_are_not_distilled(tmp_path: Path) -> None:
    engine = FakeEngine(POINTS)
    distiller, conn, _ = world(tmp_path, engine)
    assert await distiller.digest_thread("noah", thread(kind="repository")) == 0
    assert engine.requests == []  # decision 4: repository chats are excluded


async def test_a_shrunk_thread_is_re_digested_from_the_start(tmp_path: Path) -> None:
    engine = FakeEngine(POINTS)
    distiller, conn, _ = world(tmp_path, engine)
    conn.knowledge.append(
        {
            "owner": "noah",
            "source_thread": "t1",
            "source_seq": 9,
            "text": "old",
            "kind": "fact",
            "source": "digest",
            "trust": 2,
            "id": "x",
            "origin_chat": "",
            "origin_thread": "t1",
            "embedding": None,
        }
    )
    await distiller.digest_thread("noah", thread(n=3))  # the retry cut the thread under the watermark
    assert "message 0" in transcript_of(engine)


async def test_the_window_is_the_newest_capped_batch(tmp_path: Path) -> None:
    engine = FakeEngine(POINTS)
    distiller, conn, _ = world(tmp_path, engine)
    long = Thread(
        id="t1",
        owner="noah",
        kind="plain",
        title="",
        created=0.0,
        updated=0.0,
        messages=[msg(i) for i in range(MAX_MESSAGES_PER_PASS + 6)],
    )
    await distiller.digest_thread("noah", long)
    said = transcript_of(engine)  # the whole formatted message: the prompt preamble, then the transcript
    assert "The person's messages:\nmessage 6\n" in said  # the oldest six are left for the next pass
    assert "\nmessage 5\n" not in said


async def test_a_long_message_is_capped_in_the_transcript(tmp_path: Path) -> None:
    """A turn can carry a file's worth of text; the pass reads a capped head of each message, so
    the distiller's bounded context cannot overflow on one long reply."""
    engine = FakeEngine(POINTS)
    distiller, _, _ = world(tmp_path, engine)
    t = Thread(
        id="t1",
        owner="noah",
        kind="plain",
        title="",
        created=0.0,
        updated=0.0,
        messages=[
            StoredMessage("m0", "user", [{"type": "text", "text": "x" * 5000}], 0.0),
            StoredMessage("m1", "assistant", [{"type": "text", "text": "noted"}], 1.0),
        ],
    )
    await distiller.digest_thread("noah", t)
    said = transcript_of(engine)
    assert "x" * MESSAGE_CHARS in said  # the head of the message is read
    assert "x" * (MESSAGE_CHARS + 1) not in said  # the tail is not


def test_secret_shapes_are_refused_by_name() -> None:
    assert refuse_secret_shaped("the password: hunter2 stays out") == "credential assignment"
    assert refuse_secret_shaped("use ghp_" + "a" * 20 + " for the repo") == "provider key"
    assert refuse_secret_shaped("connect via postgresql://airlie:secret@host/db") == "a DSN with credentials"
    assert refuse_secret_shaped("blob: " + "A" * 45) == "a long opaque blob"
    # 32 hex chars: below the blob's 40, at the hex run's floor — the two shapes are distinct
    assert refuse_secret_shaped("sha: " + "0123456789abcdef" * 2) == "a long hex run"
    assert refuse_secret_shaped("Noah prefers the morning swim and lives in Atlanta.") is None
