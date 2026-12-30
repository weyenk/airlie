"""The Telegram identity at the boundaries: the pairing routes, the resolver's bearer path, and the
adapter store's own state. Driven through the real app and the real store, no network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from airlie.auth.principal import Resolver
from airlie.auth.store import AuthStore
from airlie.config.schema import TelegramAudioSpec, TelegramRichSpec, TelegramSpec, TelegramUserSpec
from airlie.serve.telegram.app import SECRET_HEADER, create_app, parse_update
from airlie.serve.telegram.clients import AirlieClient, AirlieHTTP, TelegramAPI, TelegramBot
from airlie.serve.telegram.errors import TelegramError
from airlie.serve.telegram.session import bot_token, credential_env, state_path, webhook_secret
from airlie.serve.telegram.store import TelegramStore
from tests.support.serve import cfg

ORIGIN = "http://localhost:8090"
ELSEWHERE = ("10.0.0.5", 40000)
BOT = "123:abc-token"
SECRET = "whs"


PLAIN = TelegramSpec(rich=TelegramRichSpec(enabled=False))
"""Rich replies are on by default; fakes without sendRichMessage turn them off."""


def make_cfg(tmp_path: Path, **over: Any):
    base = cfg(tmp_path)
    defaults: dict[str, Any] = {
        "enabled": True,
        "public_url": "https://bot.example",
        "serve_url": "http://127.0.0.1:8090",
        "users": [TelegramUserSpec(telegram_user_id="111", airlie_user_id="u-1")],
        "audio": TelegramAudioSpec(provider=""),
    }
    defaults.update(over)
    return base.model_copy(update={"telegram": TelegramSpec(**defaults)})


@pytest.fixture
def store(tmp_path: Path):
    s = AuthStore(tmp_path / "auth.sqlite")
    yield s
    s.close()


class TestPairingRoutes:
    def test_an_admin_makes_a_code_and_the_adapter_spends_it(
        self, tmp_path: Path, store: AuthStore, caplog: pytest.LogCaptureFixture
    ) -> None:
        from airlie.serve.app import create_app

        app = create_app(make_cfg(tmp_path), auth_store=store, api_key="serve-key")
        from tests.unit.serve_helpers import TestClient

        admin = TestClient(app, client=ELSEWHERE, headers={"Authorization": "Bearer serve-key"})
        user = store.add_user("Noah", "admin")
        made = admin.post("/v1/auth/telegram/links", json={"user_id": user.id})
        assert made.status_code == 201, made.text
        code = made.json()["code"]
        # F8: an operator minting a code for someone else's account is audited, not silent.
        assert any("operator_link_code_minted" in record.getMessage() for record in caplog.records)

        # The pairing route is public: no session, no API key, just the code and the two ids.
        paired = TestClient(app, client=ELSEWHERE).post(
            "/v1/auth/telegram/link",
            json={"code": code, "telegram_user_id": "111", "airlie_user_id": user.id},
        )
        assert paired.status_code == 201, paired.text
        body = paired.json()
        assert body["user"]["id"] == user.id
        token = body["token"]

        # The credential acts as that person, and only as them.
        me = TestClient(app, client=ELSEWHERE, headers={"Authorization": f"Bearer {token}"}).get(
            "/v1/auth/me"
        )
        assert me.status_code == 200
        assert me.json()["via"] == "telegram"
        assert me.json()["user_id"] == user.id

        # A second spend of the same code, and a wrong expected person, are both refused.
        again = TestClient(app, client=ELSEWHERE).post(
            "/v1/auth/telegram/link",
            json={"code": code, "telegram_user_id": "111", "airlie_user_id": user.id},
        )
        assert again.status_code == 410

    def test_a_signed_in_person_mints_their_own_telegram_code(self, tmp_path: Path, store: AuthStore) -> None:
        from airlie.auth.principal import SESSION_COOKIE
        from airlie.serve.app import create_app
        from tests.unit.serve_helpers import TestClient

        app = create_app(make_cfg(tmp_path), auth_store=store, api_key="serve-key")
        user = store.add_user("Pat", "member")
        headers = {"Cookie": f"{SESSION_COOKIE}={store.make_session(user.id, 30)}"}
        made = TestClient(app, client=ELSEWHERE).post("/v1/auth/telegram/mine", headers=headers)
        assert made.status_code == 201, made.text
        code = made.json()["code"]
        paired = TestClient(app, client=ELSEWHERE).post(
            "/v1/auth/telegram/link",
            json={"code": code, "telegram_user_id": "222", "airlie_user_id": user.id},
        )
        assert paired.status_code == 201, paired.text

    def test_a_linked_person_unlinks_and_the_admin_revokes(self, tmp_path: Path, store: AuthStore) -> None:
        from airlie.serve.app import create_app
        from tests.unit.serve_helpers import TestClient

        app = create_app(make_cfg(tmp_path), auth_store=store, api_key="serve-key")
        user = store.add_user("Noah", "admin")
        code = store.make_telegram_link(user.id)
        paired = TestClient(app, client=ELSEWHERE).post(
            "/v1/auth/telegram/link",
            json={"code": code, "telegram_user_id": "111", "airlie_user_id": user.id},
        )
        token = paired.json()["token"]
        client = TestClient(app, client=ELSEWHERE, headers={"Authorization": f"Bearer {token}"})

        assert client.post("/v1/auth/telegram/unlink").status_code == 204
        assert client.get("/v1/auth/me").status_code == 401

        # Admin revoke by Telegram id: a fresh link, then DELETE takes it down.
        code2 = store.make_telegram_link(user.id)
        paired2 = TestClient(app, client=ELSEWHERE).post(
            "/v1/auth/telegram/link",
            json={"code": code2, "telegram_user_id": "222", "airlie_user_id": user.id},
        )
        assert paired2.status_code == 201
        admin = TestClient(app, client=ELSEWHERE, headers={"Authorization": "Bearer serve-key"})
        assert admin.delete("/v1/auth/telegram/links/222").status_code == 204
        assert store.telegram_user("222") is None

    def test_a_session_holder_cannot_unlink_as_the_adapter(self, tmp_path: Path, store: AuthStore) -> None:
        from airlie.serve.app import create_app
        from tests.unit.serve_helpers import TestClient

        app = create_app(make_cfg(tmp_path), auth_store=store, api_key="serve-key")
        user = store.add_user("Noah", "admin")
        session = store.make_session(user.id, 30)
        client = TestClient(app, client=ELSEWHERE, headers={"Cookie": f"airlie_session={session}"})
        assert client.post("/v1/auth/telegram/unlink").status_code == 403


class TestResolver:
    def test_a_telegram_token_resolves_to_its_person(self, store: AuthStore) -> None:
        user = store.add_user("Noah", "admin")
        _, token = store.take_telegram_link(store.make_telegram_link(user.id), "111")
        resolver = Resolver(store, store_cfg(), None)
        request = _request(headers={"Authorization": f"Bearer {token}"})
        principal = _resolve(resolver, request)
        assert principal is not None
        assert (principal.user_id, principal.via) == (user.id, "telegram")

    def test_a_wrong_bearer_falls_through_to_the_session(self, store: AuthStore) -> None:
        user = store.add_user("Noah", "admin")
        session = store.make_session(user.id, 30)
        resolver = Resolver(store, store_cfg(), None)
        request = _request(headers={"Authorization": "Bearer wrong", "Cookie": "airlie_session=" + session})
        principal = _resolve(resolver, request)
        assert principal is not None
        assert (principal.user_id, principal.via) == (user.id, "session")


def store_cfg():
    from airlie.config.schema import AuthSpec

    return AuthSpec()


def _request(headers: dict[str, str]):
    from starlette.requests import Request

    scope = {
        "type": "http",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("10.0.0.5", 40000),
        "path": "/v1/auth/me",
        "method": "GET",
        "query_string": b"",
        "scheme": "http",
        "server": ("test", 80),
        "root_path": "",
    }
    return Request(scope)  # type: ignore[arg-type]


def _resolve(resolver: Resolver, request):
    import asyncio

    return asyncio.run(resolver.resolve(request))


class TestAdapterStore:
    def test_the_state_file_is_created_private_and_holds_the_credential(self, tmp_path: Path) -> None:
        path = tmp_path / "state" / "telegram.sqlite"
        store = TelegramStore(path)
        store.save_account("111", "u-1", "raw-token")
        account = store.account("111")
        assert account is not None
        assert account.airlie_token == "raw-token"
        store.drop_account("111")
        assert store.account("111") is None
        assert (path.stat().st_mode & 0o777) == 0o600
        store.close()

    def test_confirmations_expire_and_one_shot(self, tmp_path: Path) -> None:
        from tests.support.auth_store import Clock

        clock = Clock()
        store = TelegramStore(tmp_path / "tg.sqlite", now=clock)
        store.save_confirmation("tok", "111", "unlink")
        pending = store.confirmation("tok")
        assert pending is not None and pending.action == "unlink"
        store.drop_confirmation("tok")
        assert store.confirmation("tok") is None
        clock.t += 601  # CONFIRM_TTL_S is 600: a token saved now is already past its life
        store.save_confirmation("tok2", "111", "unlink")
        clock.t += 601  # read one TTL past its saving: the row is gone, not merely stale
        assert store.confirmation("tok2") is None
        store.close()

    def test_turns_run_one_at_a_time(self, tmp_path: Path) -> None:
        store = TelegramStore(tmp_path / "tg.sqlite")
        assert store.turn_running("t1") is False
        store.start_turn("t1", "111")
        assert store.turn_running("t1") is True
        store.end_turn("t1")
        assert store.turn_running("t1") is False
        store.start_turn("t2", "111")
        store.close()
        # A process that died mid-turn must not leave the chat blocked after a restart.
        reopened = TelegramStore(tmp_path / "tg.sqlite")
        assert reopened.turn_running("t2") is False
        reopened.close()

    def test_a_turn_cut_by_a_kill_does_not_hold_its_chat_after_the_restart(self, tmp_path: Path) -> None:
        killed = TelegramStore(tmp_path / "tg.sqlite")
        killed.save_account("111", "u-1", "raw")
        killed.start_turn("t1", "111")
        killed.conn.close()  # no end_turn: the process went away mid-stream

        restarted = TelegramStore(tmp_path / "tg.sqlite")
        assert restarted.turn_running("t1") is False
        assert restarted.account("111") is not None, "only the turn goes; the link stays"
        restarted.close()


class TestSecrets:
    def test_env_wins_over_config_and_missing_is_an_error(self) -> None:
        spec = TelegramSpec()
        assert bot_token(spec, {"AIRLIE_TELEGRAM_BOT_TOKEN": "env-token"}) == "env-token"
        assert webhook_secret(spec, {"AIRLIE_TELEGRAM_WEBHOOK_SECRET": "env-whs"}) == "env-whs"
        with pytest.raises(TelegramError):
            bot_token(spec, {})
        with pytest.raises(TelegramError):
            webhook_secret(spec, {})

    def test_credential_env_reads_the_file_when_no_env_is_given(self, tmp_path: Path, monkeypatch) -> None:
        from airlie.serve.telegram import session

        dotenv = tmp_path / "telegram.env"
        dotenv.write_text("AIRLIE_TELEGRAM_BOT_TOKEN=file-token\n")
        monkeypatch.setattr(session, "telegram_dotenv_path", lambda: dotenv)
        merged = credential_env(TelegramSpec(), None)
        assert merged["AIRLIE_TELEGRAM_BOT_TOKEN"] == "file-token"


class TestWebhookApp:
    def test_the_secret_header_gates_the_webhook(self, tmp_path: Path) -> None:
        from fastapi.testclient import TestClient

        from airlie.serve.telegram.store import TelegramStore

        state = TelegramStore(tmp_path / "tg.sqlite")
        app = create_app(
            make_cfg(tmp_path),
            env={"AIRLIE_TELEGRAM_BOT_TOKEN": BOT, "AIRLIE_TELEGRAM_WEBHOOK_SECRET": SECRET},
            store=state,
        )
        client = TestClient(app)
        update = {
            "message": {
                "from": {"id": 111},
                "chat": {"id": 222},
                "text": "hello",
            }
        }
        wrong = client.post("/v1/telegram/webhook", json=update)
        assert wrong.status_code == 404
        right = client.post("/v1/telegram/webhook", json=update, headers={SECRET_HEADER: SECRET})
        assert right.status_code == 200
        state.close()

    def test_parse_update_reads_messages_callbacks_and_ignores_the_rest(self) -> None:
        message = parse_update(
            {
                "message": {
                    "from": {"id": 111},
                    "chat": {"id": 222, "type": "private"},
                    "text": "hi",
                    "photo": [{"file_id": "old"}, {"file_id": "new"}],
                }
            }
        )
        assert message is not None
        assert (message.telegram_user_id, message.chat_id) == ("111", "222")
        assert message.text == "hi"
        assert message.photo_file_id == "new"
        assert message.chat_type == "private"

        callback = parse_update(
            {
                "callback_query": {
                    "id": "c1",
                    "from": {"id": 111},
                    "message": {"chat": {"id": 222, "type": "private"}},
                    "data": "approve:tok",
                }
            }
        )
        assert callback is not None
        assert (callback.callback_id, callback.callback_data) == ("c1", "approve:tok")

        assert parse_update({"channel_post": {"text": "x"}}) is None
        assert parse_update({}) is None

    def test_a_voice_note_without_a_provider_is_refused_with_a_message(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

            async def get_file(self, file_id):
                return {"file_path": "voice/1.ogg"}

            async def download_file(self, path):
                return b"ogg-bytes"

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                return {}

            async def stream(self, path, token, body):
                return
                yield {}

        bot, airlie = FakeBot(), FakeAirlie()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=airlie, store=state, voice=None)
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", voice_file_id="v1")))
        assert any("telegram.audio.provider" in text for _, text in bot.sent)
        state.close()

    def test_a_configured_voice_note_goes_to_the_configured_engine_and_comes_back_as_text(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The voice path end to end inside the adapter: Telegram's OGG bytes reach the transcription
        endpoint `telegram.audio` names, and the transcript — never the audio — is what the person's turn
        asks serve for. The adapter here is the real one, so a wire it cannot answer on fails this."""
        import asyncio
        import json

        import httpx

        from airlie.media.providers.openai_transcription import OpenAITranscriptionEngine
        from airlie.serve.telegram import audio as audio_module
        from airlie.serve.telegram.audio import VoiceNotes
        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        stt: list[httpx.Request] = []

        def engine(request: httpx.Request) -> httpx.Response:
            stt.append(request)
            return httpx.Response(200, json={"text": "did the trade go through"})

        monkeypatch.setattr(
            audio_module,
            "get_engine",
            lambda name: OpenAITranscriptionEngine(transport=httpx.MockTransport(engine)),
        )
        monkeypatch.setenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", "stt-key")

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

            async def get_file(self, file_id):
                return {"file_path": "voice/1.ogg"}

            async def download_file(self, path):
                return b"OggS\x00\x02opus-bytes"

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        class FakeAirlie:
            def __init__(self) -> None:
                self.turns: list[Any] = []

            async def request(self, method, path, token, body=None):
                return {}

            async def stream(self, path, token, body):
                self.turns.append(body)
                return
                yield {}

        bot, airlie = FakeBot(), FakeAirlie()
        voice = VoiceNotes(
            TelegramAudioSpec(
                provider="openai_transcription",
                model="parakeet-tdt-0.6b-v3",
                base_url="http://engine:8000/v1",
            )
        )
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(
            telegram_cfg=PLAIN, bot=bot, airlie=airlie, store=state, voice=voice, provisioned={"111": "u-1"}
        )

        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", voice_file_id="v1")))

        assert len(stt) == 1
        assert stt[0].url.path == "/v1/audio/transcriptions"
        assert b"OggS" in stt[0].content
        assert b"parakeet-tdt-0.6b-v3" in stt[0].content
        assert stt[0].headers["authorization"] == "Bearer stt-key"

        assert airlie.turns, "the voice note never became a turn on serve"
        assert any("did the trade go through" in json.dumps(turn) for turn in airlie.turns)
        assert any("did the trade go through" in text for _, text in bot.sent)
        state.close()

    def test_a_voice_note_caption_joins_the_transcript(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The caption on a voice note is part of what the person said: the transcript alone used to
        become the turn, so the caption never reached the model."""
        import asyncio
        import json

        import httpx

        from airlie.media.providers.openai_transcription import OpenAITranscriptionEngine
        from airlie.serve.telegram import audio as audio_module
        from airlie.serve.telegram.audio import VoiceNotes
        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        def engine(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"text": "did the trade go through"})

        monkeypatch.setattr(
            audio_module,
            "get_engine",
            lambda name: OpenAITranscriptionEngine(transport=httpx.MockTransport(engine)),
        )
        monkeypatch.setenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", "stt-key")

        class FakeBot:
            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                return None

            async def get_file(self, file_id):
                return {"file_path": "voice/1.ogg"}

            async def download_file(self, path):
                return b"OggS\x00\x02opus-bytes"

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        class FakeAirlie:
            def __init__(self) -> None:
                self.turns: list[Any] = []

            async def request(self, method, path, token, body=None):
                return {}

            async def stream(self, path, token, body):
                self.turns.append(body)
                return
                yield {}

        airlie = FakeAirlie()
        voice = VoiceNotes(
            TelegramAudioSpec(
                provider="openai_transcription",
                model="parakeet-tdt-0.6b-v3",
                base_url="http://engine:8000/v1",
            )
        )
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(
            telegram_cfg=PLAIN,
            bot=FakeBot(),
            airlie=airlie,
            store=state,
            voice=voice,
            provisioned={"111": "u-1"},
        )

        asyncio.run(
            handler.handle(
                Update(
                    telegram_user_id="111",
                    chat_id="222",
                    voice_file_id="v1",
                    text="and mention the trade deadline",
                )
            )
        )

        assert airlie.turns, "the voice note never became a turn on serve"
        assert any(
            "did the trade go through" in json.dumps(turn) and "trade deadline" in json.dumps(turn)
            for turn in airlie.turns
        )
        state.close()

    @pytest.mark.parametrize(
        ("message", "file_path", "expected"),
        [
            ({"voice": {"file_id": "f"}}, "voice/file_0.oga", "voice.ogg"),
            ({"audio": {"file_id": "f", "file_name": "memo.mp3"}}, "music/file_1.mp3", "memo.mp3"),
            ({"audio": {"file_id": "f"}}, "music/file_2.m4a", "file_2.m4a"),
            ({"audio": {"file_id": "f", "file_name": "memo"}}, "music/file_3.mp3", "file_3.mp3"),
        ],
        ids=["voice-note", "named-audio", "unnamed-audio", "name-without-extension"],
    )
    def test_audio_reaches_the_engine_under_a_name_that_matches_its_bytes(
        self, tmp_path: Path, message: dict[str, Any], file_path: str, expected: str
    ) -> None:
        import asyncio

        from airlie.serve.telegram.audio import VoiceRefused
        from airlie.serve.telegram.handler import Handler

        names: list[str] = []

        class FakeBot:
            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                return None

            async def get_file(self, file_id):
                return {"file_path": file_path}

            async def download_file(self, path):
                return b"audio-bytes"

        class FakeVoice:
            def configured(self) -> bool:
                return True

            async def transcribe(self, audio: bytes, *, name: str):
                names.append(name)
                raise VoiceRefused("the name is all this test wants")

        update = parse_update({"message": {"from": {"id": 111}, "chat": {"id": 222}, **message}})
        assert update is not None
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(telegram_cfg=PLAIN, bot=FakeBot(), airlie=None, store=state, voice=FakeVoice())

        asyncio.run(handler.handle(update))

        assert names == [expected]
        state.close()

    def test_both_transports_hand_the_voice_path_the_key_from_telegram_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A key that lives only in telegram.env has to reach VoiceNotes from the webhook and from polling."""
        import asyncio

        from airlie.serve.telegram import app as app_module
        from airlie.serve.telegram import session

        dotenv = tmp_path / "telegram.env"
        dotenv.write_text(f"AIRLIE_TELEGRAM_BOT_TOKEN={BOT}\nAIRLIE_TELEGRAM_AUDIO_API_KEY=file-key\n")
        dotenv.chmod(0o600)
        monkeypatch.setattr(session, "telegram_dotenv_path", lambda: dotenv)
        monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)
        keys: list[str | None] = []

        def voice_notes(spec, env=None):
            keys.append((env or {}).get(spec.api_key_env))

        async def no_updates(*args, **kwargs):
            return None

        monkeypatch.setattr(app_module, "VoiceNotes", voice_notes)
        monkeypatch.setattr(app_module, "poll_updates", no_updates)
        config = make_cfg(tmp_path, public_url="", state_file=tmp_path / "tg.sqlite")

        state = TelegramStore(tmp_path / "webhook.sqlite")
        create_app(config, store=state, with_webhook=False)
        asyncio.run(app_module.run_polling(config))

        assert keys == ["file-key", "file-key"]
        state.close()

    def test_a_turn_sends_the_stream_text_back(self, tmp_path: Path) -> None:
        """The stream's deltas carry `delta`, not `text` (chat/stream.py `_delta`). Reading the wrong
        key made every reply empty: the bot showed typing and then said nothing."""
        import asyncio
        import json

        from airlie.chat.stream import StreamWriter
        from airlie.serve.telegram.handler import Handler, Update

        events = [json.loads(line[len("data: ") :]) for line in StreamWriter("m1").text("Hello from airlie")]
        delta = next(e for e in events if e["type"] == "text-delta")
        assert delta["delta"] == "Hello from airlie"
        assert "text" not in delta

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                return {}

            async def stream(self, path, token, body):
                for event in events:
                    yield event

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(
            telegram_cfg=PLAIN, bot=FakeBot(), airlie=FakeAirlie(), store=state, provisioned={"111": "u-1"}
        )
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="hi")))
        assert any("Hello from airlie" in text for _, text in handler.bot.sent)
        state.close()

    def test_a_repository_task_reports_status_and_not_the_reply(self, tmp_path: Path) -> None:
        import asyncio
        import json

        from airlie.chat.stream import StreamWriter
        from airlie.serve.telegram.handler import Handler, Update

        written = StreamWriter("m1").text("secret file contents")
        events = [json.loads(line[len("data: ") :]) for line in written]

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[str] = []

            async def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append(text)

            async def send_chat_action(self, chat_id, action="typing"):
                return None

            async def answer_callback(self, callback_id, text):
                return None

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                if path.endswith("/threads"):
                    return {"id": "chat-abc"}
                if path.endswith("/locations"):
                    return {
                        "locations": [{"id": "tart", "name": "airlie", "type": "tart", "status": "available"}]
                    }
                return {}

            async def stream(self, path, token, body):
                for event in events:
                    yield event

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        bot = FakeBot()
        handler = Handler(bot=bot, airlie=FakeAirlie(), store=state, provisioned={"111": "u-1"})
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/repo acme/api")))
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="fix the test")))
        assert "Task started." in bot.sent
        assert "Task finished." in bot.sent
        assert all("secret file contents" not in text for text in bot.sent)
        row = state.chat("111", "222")
        assert row is not None and row.thread_id == "chat-abc" and row.kind == "repository"
        state.close()

    def test_a_group_chat_is_refused_before_linking_or_a_task(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.handler import PRIVATE_ONLY, Handler, Update

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[str] = []
                self.answered: list[str] = []

            async def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append(text)

            async def answer_callback(self, callback_id, text):
                self.answered.append(text)

            async def send_chat_action(self, chat_id, action="typing"):
                return None

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                raise AssertionError("a group chat must not reach airlie")

            async def stream(self, path, token, body):
                raise AssertionError("a group chat must not reach airlie")
                yield {}

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        bot = FakeBot()
        handler = Handler(bot=bot, airlie=FakeAirlie(), store=state)
        asyncio.run(
            handler.handle(Update(telegram_user_id="111", chat_id="222", chat_type="group", text="/link abc"))
        )
        asyncio.run(
            handler.handle(
                Update(
                    telegram_user_id="111",
                    chat_id="222",
                    chat_type="supergroup",
                    callback_id="c1",
                    callback_data="approve:tok",
                )
            )
        )
        assert bot.sent == [PRIVATE_ONLY]
        assert bot.answered == [PRIVATE_ONLY]
        assert state.account("111") is not None
        state.close()

    def test_an_approval_names_the_tool_and_the_command_and_a_later_ask_asks_again(
        self, tmp_path: Path
    ) -> None:
        import asyncio
        import json

        from airlie.chat.stream import StreamWriter
        from airlie.serve.telegram.handler import Handler, Update

        def events(lines: list[str]) -> list[dict[str, Any]]:
            return [json.loads(line[len("data: ") :]) for line in lines]

        def approval_events(approval_id: str, call_id: str, command: str) -> list[dict[str, Any]]:
            writer = StreamWriter("m1")
            return events(
                [
                    *writer.tool_call(call_id, "shell", json.dumps({"command": command})),
                    *writer.tool_result(call_id, "waiting", True),
                    *writer.tool_approval_request(approval_id, call_id),
                    *writer.data(
                        "approval",
                        {"id": approval_id, "tool": "shell", "arguments": {"command": command}},
                        part_id=approval_id,
                    ),
                ]
            )

        first = approval_events("a1", "c1", "make test")
        second = [*events(StreamWriter("m2").text("done for now")), *approval_events("a2", "c2", "make lint")]
        streams = [first, second]

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, dict | None]] = []

            async def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append((text, reply_markup))

            async def answer_callback(self, callback_id, text):
                return None

            async def send_chat_action(self, chat_id, action="typing"):
                return None

            async def send_message_draft(self, chat_id, *, draft_id, text, can_stop=False):
                return None

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                return {"repo": "owner/name", "backend": "docker"}

            async def stream(self, path, token, body):
                for event in streams.pop(0):
                    yield event

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        bot = FakeBot()
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=FakeAirlie(), store=state)
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="go")))
        asked = [text for text, markup in bot.sent if markup]
        assert len(asked) == 1
        assert "shell" in asked[0] and "make test" in asked[0]
        assert "owner/name" in asked[0] and "Docker" in asked[0]
        token = asked[0] and bot.sent[-1][1]["inline_keyboard"][0][0]["callback_data"].split(":", 1)[1]
        asyncio.run(
            handler.handle(
                Update(
                    telegram_user_id="111",
                    chat_id="222",
                    callback_id="c1",
                    callback_data=f"approve:{token}",
                )
            )
        )
        asked = [text for text, markup in bot.sent if markup]
        assert len(asked) == 2
        assert "make lint" in asked[1]
        state.close()


class TestClients:
    def test_the_bot_client_raises_without_leaking_the_token(self) -> None:
        import httpx

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"ok": False, "description": "Unauthorized"})

        bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
        try:
            with pytest.raises(TelegramAPI) as excinfo:
                import asyncio

                asyncio.run(bot.call("sendMessage", chat_id=1, text="x"))
            assert BOT not in str(excinfo.value)
        finally:
            import asyncio

            asyncio.run(bot.close())

    def test_the_airlie_client_turns_4xx_into_airlie_http(self) -> None:
        import asyncio

        import httpx

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={"error": "no such thread"})

        client = AirlieClient("http://serve.test", transport=httpx.MockTransport(handler))
        try:
            with pytest.raises(Exception) as excinfo:
                asyncio.run(client.request("GET", "/v1/agents", "tok"))
            assert "404" in str(excinfo.value)
        finally:
            asyncio.run(client.close())

    def test_an_unauthenticated_call_sends_no_bearer_header(self) -> None:
        """The pairing route is public: an empty `Bearer ` is rejected by httpx before the request
        leaves, which read as "could not reach airlie serve" and broke /link."""
        import asyncio

        import httpx

        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(410, json={"error": "link expired"})

        client = AirlieClient("http://serve.test", transport=httpx.MockTransport(handler))
        try:
            # 410 is the pairing route's "code spent or wrong"; the point under test is the header.
            with pytest.raises(AirlieHTTP) as excinfo:
                asyncio.run(
                    client.request(
                        "POST",
                        "/v1/auth/telegram/link",
                        token=None,
                        body={"code": "c", "telegram_user_id": "1", "airlie_user_id": "u"},
                    )
                )
            assert excinfo.value.status == 410
        finally:
            asyncio.run(client.close())
        assert "authorization" not in {k.lower() for k in seen[0].headers}

    def test_a_linked_call_carries_its_own_bearer(self) -> None:
        import asyncio

        import httpx

        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json=[])

        client = AirlieClient("http://serve.test", transport=httpx.MockTransport(handler))
        try:
            asyncio.run(client.request("GET", "/v1/agents", "person-token"))
        finally:
            asyncio.run(client.close())
        assert seen[0].headers["authorization"] == "Bearer person-token"

    def test_state_path_defaults_under_the_state_dir(self, tmp_path: Path) -> None:
        base = cfg(tmp_path)
        assert state_path(base) == tmp_path / "state" / "telegram.sqlite"


class TestPolling:
    """The transport a server behind a NAT runs: outbound getUpdates, no listener, no public URL."""

    def test_run_polling_opens_the_real_companion_store_with_the_env_dsn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import asyncio
        import sys

        from airlie.config.schema import CompanionSpec
        from airlie.serve.telegram import app as app_module

        dsn = "postgresql://test:test@companion:5432/airlie_test"
        config = make_cfg(tmp_path, public_url=None, state_file=tmp_path / "tg.sqlite").model_copy(
            update={"companion": CompanionSpec(enabled=True)}
        )

        class FakeCursor:
            rowcount = 0

            def fetchone(self):
                return None

            def fetchall(self):
                return []

        class FakeConnection:
            def __init__(self) -> None:
                self.closed = False
                self.statements: list[str] = []

            def execute(self, sql: str, params: tuple = ()) -> FakeCursor:
                self.statements.append(sql)
                return FakeCursor()

            def close(self) -> None:
                self.closed = True

        calls: list[tuple[str, dict[str, object]]] = []
        connections: list[FakeConnection] = []

        class FakePsycopg:
            @staticmethod
            def connect(dsn: str, **kwargs: object) -> FakeConnection:
                calls.append((dsn, kwargs))
                connection = FakeConnection()
                connections.append(connection)
                return connection

        monkeypatch.setitem(sys.modules, "psycopg", FakePsycopg)
        polled = False

        async def no_updates(*args: Any, **kwargs: Any) -> None:
            nonlocal polled
            polled = True

        monkeypatch.setattr(app_module, "poll_updates", no_updates)

        asyncio.run(
            app_module.run_polling(
                config,
                env={"AIRLIE_TELEGRAM_BOT_TOKEN": BOT, "AIRLIE_COMPANION_DSN": dsn},
            )
        )

        assert polled
        assert calls == [(dsn, {"autocommit": True, "connect_timeout": 5})]
        assert len(connections) == 1
        assert connections[0].closed
        # identities, the rebind audit, memory and knowledge — the store's DDL, extensions and
        # indexes included
        assert len([sql for sql in connections[0].statements if sql.startswith("create table")]) == 4

    def test_run_polling_refuses_a_missing_companion_dsn_before_polling(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import asyncio

        from airlie.companion.store import CompanionError
        from airlie.config.schema import CompanionSpec
        from airlie.serve.telegram import app as app_module

        config = make_cfg(tmp_path, public_url=None, state_file=tmp_path / "tg.sqlite").model_copy(
            update={"companion": CompanionSpec(enabled=True)}
        )
        polled = False

        async def no_updates(*args: Any, **kwargs: Any) -> None:
            nonlocal polled
            polled = True

        monkeypatch.setattr(app_module, "poll_updates", no_updates)

        with pytest.raises(CompanionError, match="AIRLIE_COMPANION_DSN"):
            asyncio.run(app_module.run_polling(config, env={"AIRLIE_TELEGRAM_BOT_TOKEN": BOT}))

        assert not polled

    def test_the_bot_client_reads_a_poll_and_acknowledges_the_offset(self) -> None:
        import asyncio

        import httpx

        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json

            seen.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [
                        {"update_id": 7, "message": {"from": {"id": 1}, "chat": {"id": 2}, "text": "hi"}}
                    ],
                },
            )

        bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
        try:
            results = asyncio.run(bot.get_updates(offset=6, timeout=5))
        finally:
            asyncio.run(bot.close())
        assert len(results) == 1
        assert seen[0]["offset"] == 6
        assert seen[0]["timeout"] == 5
        assert "message" in seen[0]["allowed_updates"]

    def test_a_poll_delivers_an_update_to_the_handler_and_stops(self, tmp_path: Path) -> None:
        import asyncio

        import httpx

        batches = [
            [
                {
                    "update_id": 1,
                    "message": {
                        "from": {"id": 111},
                        "chat": {"id": 222, "type": "private"},
                        "text": "/help",
                    },
                }
            ],
            [],
        ]
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            batch = batches[min(calls["n"], len(batches) - 1)]
            calls["n"] += 1
            return httpx.Response(200, json={"ok": True, "result": batch})

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        sent: list[str] = []

        class FakeBot:
            def __init__(self) -> None:
                self.real = TelegramBot(BOT, transport=httpx.MockTransport(handler))

            async def get_updates(self, *, offset=None, timeout=30):
                return await self.real.get_updates(offset=offset, timeout=timeout)

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                sent.append(text)

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

            async def close(self):
                await self.real.close()

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                return {}

            async def stream(self, path, token, body):
                return
                yield {}

            async def close(self):
                return None

        async def main() -> None:
            from airlie.serve.telegram.handler import Handler
            from airlie.serve.telegram.polling import poll_updates

            stop = asyncio.Event()
            bot = FakeBot()

            async def dispatch(body: dict[str, Any]) -> None:
                from airlie.serve.telegram.app import parse_update

                update = parse_update(body)
                if update is not None:
                    await Handler(
                        telegram_cfg=PLAIN,
                        bot=bot,
                        airlie=FakeAirlie(),
                        store=state,
                        provisioned={"111": "u-1"},
                    ).handle(update)

            await poll_updates(
                bot,
                dispatch,
                timeout=1,
                stop=stop,
                on_update=stop.set,  # one update is enough for this test
            )

        asyncio.run(main())
        assert any("airlie over telegram" in text for text in sent)
        state.close()

    def test_a_failing_poll_backs_off_instead_of_spinning(self, tmp_path: Path) -> None:
        import asyncio

        import httpx

        attempts = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            attempts["n"] += 1
            return httpx.Response(200, json={"ok": False, "description": "Unauthorized"})

        async def main() -> None:
            from airlie.serve.telegram.polling import BACKOFF_S, poll_updates

            bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
            stop = asyncio.Event()

            async def dispatch(body: dict[str, Any]) -> None:
                return None

            # One backoff gap, then stop: the loop must not spin and must not die.
            task = asyncio.create_task(poll_updates(bot, dispatch, timeout=1, stop=stop))
            await asyncio.sleep(BACKOFF_S[0] + 0.05)
            stop.set()
            await task
            await bot.close()

        asyncio.run(main())
        assert attempts["n"] >= 1

    def test_a_stop_ends_an_idle_poll_at_once_and_lets_a_started_turn_finish(self) -> None:
        """Docker kills a container that outlives its stop grace, and an idle long poll outlives it."""
        import asyncio

        from airlie.serve.telegram.polling import poll_updates

        async def main() -> list[str]:
            stop, idle, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
            finished: list[str] = []

            class IdleAfterOne:
                polls = 0

                async def get_updates(self, *, offset=None, timeout=30):
                    self.polls += 1
                    if self.polls == 1:
                        return [{"update_id": 1}]
                    idle.set()
                    await asyncio.Event().wait()  # Telegram holding the connection open

            async def dispatch(body: dict[str, Any]) -> None:
                await release.wait()
                finished.append("turn")

            task = asyncio.create_task(poll_updates(IdleAfterOne(), dispatch, stop=stop))  # type: ignore[arg-type]
            await idle.wait()
            stop.set()
            release.set()
            await asyncio.wait_for(task, timeout=5)
            return finished

        assert asyncio.run(main()) == ["turn"]

    def test_without_a_public_url_the_app_serves_no_webhook_route(self, tmp_path: Path) -> None:
        from fastapi.testclient import TestClient

        plain = make_cfg(tmp_path, public_url=None, webhook_secret=None)
        app = create_app(
            plain,
            env={"AIRLIE_TELEGRAM_BOT_TOKEN": BOT},
            store=TelegramStore(tmp_path / "tg.sqlite"),
            with_webhook=False,
        )
        client = TestClient(app)
        assert client.post("/v1/telegram/webhook", json={}).status_code == 404

    def test_a_public_url_still_needs_a_webhook_secret(self, tmp_path: Path) -> None:
        base = make_cfg(tmp_path, public_url=None, webhook_secret=None)
        bad = base.model_copy(
            update={"telegram": base.telegram.model_copy(update={"public_url": "https://bot.example"})}
        )
        assert any("telegram.public_url needs a webhook secret" in p for p in bad.validate_references())
        good = make_cfg(tmp_path, webhook_secret="whs")
        assert not [p for p in good.validate_references() if "telegram" in p]


def _delta(text: str) -> dict[str, Any]:
    """One streamed token. The key is `delta`, which test_a_turn_sends_the_stream_text_back pins against
    chat/stream.py's own StreamWriter, so these events stay honest without re-parsing SSE here."""
    return {"type": "text-delta", "delta": text}


class TestStreamingReplies:
    """Telegram's draft mechanism: the person watches the answer appear instead of waiting for it.

    A draft is a preview, not a message — it disappears after ~30 s or when a real message arrives, so
    the finished text must still be sent, and a preview that cannot be drawn may never cost an answer.
    """

    class _Bot:
        def __init__(self, *, refuse_drafts: bool = False) -> None:
            self.drafts: list[tuple[int, str]] = []
            self.sent: list[str] = []
            self.typing = 0
            self._refuse = refuse_drafts

        async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
            self.sent.append(text)

        async def send_message_draft(
            self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
        ):
            if self._refuse:
                raise TelegramAPI("telegram sendMessageDraft failed: Bad Request: chat not found")
            self.drafts.append((draft_id, text))

        async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
            self.typing += 1

    class _Airlie:
        def __init__(self, events: list[dict[str, Any]]) -> None:
            self.events = events
            self.calls: list[tuple[str, str]] = []
            self.thread_id = ""

        async def request(self, method, path, token, body=None):
            self.calls.append((method, path))
            return {}

        async def stream(self, path, token, body):
            self.thread_id = str(body["id"])
            for event in self.events:
                yield event

    @staticmethod
    def _handler(tmp_path: Path, bot: Any, airlie: Any, clock: Any = None) -> Any:
        from airlie.serve.telegram.handler import Handler

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        kwargs: dict[str, Any] = {"bot": bot, "airlie": airlie, "store": state, "provisioned": {"111": "u-1"}}
        if clock is not None:
            kwargs["clock"] = clock
        return Handler(telegram_cfg=PLAIN, **kwargs)

    def test_the_answer_streams_as_previews_then_arrives_whole(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Update

        bot, airlie = self._Bot(), self._Airlie([_delta("Speak, "), _delta("friend "), _delta("— enter.")])
        # The placeholder was drawn at t=0, so the first token lands inside the interval's shadow and the
        # first preview comes with the second.
        ticks = iter([0.5, 3.0, 8.0, 13.0])
        handler = self._handler(tmp_path, bot, airlie, clock=lambda: next(ticks))
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="hi")))
        # The empty draft is Telegram's "Thinking…", shown before the first token.
        assert bot.drafts[0] == (1, "")
        assert [text for _, text in bot.drafts[1:]] == ["Speak, friend ", "Speak, friend — enter."]
        assert len({draft_id for draft_id, _ in bot.drafts}) == 1, "one reply is one animated draft"
        assert bot.sent == ["Speak, friend — enter."], "the preview must still be sent to persist"
        assert bot.typing >= 1, (
            "typing runs alongside the draft: clients that accept drafts may not render them"
        )
        handler.store.close()

    def test_typing_is_refreshed_while_a_turn_streams(self, tmp_path: Path, monkeypatch: Any) -> None:
        """Telegram clears a typing indicator after a few seconds, so a long turn must re-send it.
        With a fast refresh interval and a stream that actually yields control, the indicator fires
        again instead of going dark mid-turn."""
        import asyncio

        import airlie.serve.telegram.handler as handler_module
        from airlie.serve.telegram.handler import Update

        monkeypatch.setattr(handler_module, "TYPING_REFRESH_S", 0.01)

        class SlowAirlie(self._Airlie):
            async def stream(self, path, token, body):  # type: ignore[override]
                for event in self.events:
                    await asyncio.sleep(0.05)
                    yield event

        bot, airlie = self._Bot(), SlowAirlie([_delta("one "), _delta("two ")])
        handler = self._handler(tmp_path, bot, airlie)
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="hi")))
        assert bot.typing >= 2, "the opening indicator plus at least one refresh during the stream"
        assert bot.sent == ["one two"]
        handler.store.close()

    def test_previews_are_paced_and_a_skipped_one_costs_nothing(self, tmp_path: Path) -> None:
        """Six tokens inside one second is six writes to a flood-limited API. The previews are dropped,
        and the finished text is what the person keeps."""
        import asyncio

        from airlie.serve.telegram.handler import Update

        words = ["alpha ", "bravo ", "charlie ", "delta ", "echo ", "foxtrot "]
        bot, airlie = self._Bot(), self._Airlie([_delta(w) for w in words])
        handler = self._handler(tmp_path, bot, airlie, clock=lambda: 0.0)
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="go")))
        assert bot.drafts == [(1, "")], "nothing but the placeholder fits inside the interval"
        assert bot.sent == ["alpha bravo charlie delta echo foxtrot"]
        handler.store.close()

    def test_a_refused_preview_does_not_cost_the_answer(self, tmp_path: Path) -> None:
        """Drafts are private-chat only. A chat that refuses them falls back to the typing indicator
        rather than answering twice or not at all."""
        import asyncio

        from airlie.serve.telegram.handler import Update

        bot, airlie = self._Bot(refuse_drafts=True), self._Airlie([_delta("Here you go.")])
        handler = self._handler(tmp_path, bot, airlie, clock=lambda: 0.0)
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="hi")))
        assert bot.drafts == []
        assert bot.typing == 1
        assert bot.sent == ["Here you go."]
        handler.store.close()

    def test_the_stop_button_cancels_the_turn_on_serve(self, tmp_path: Path) -> None:
        """Telegram's Stop button is an update of its own, and each update runs as its own task — so it
        can reach a turn that is still streaming. serve holds the cancel; the adapter only asks."""
        import asyncio

        from airlie.serve.telegram.handler import Update

        gate = asyncio.Event()
        streamed = asyncio.Event()
        bot = self._Bot()

        class Airlie(TestStreamingReplies._Airlie):
            async def stream(self, path, token, body):
                self.thread_id = str(body["id"])
                yield _delta("Once upon ")
                streamed.set()
                await gate.wait()
                # A server that ignored the cancel would keep writing. None of this belongs in a reply
                # the person already ended.
                for n in range(20):
                    yield _delta(f"tail{n} ")

        airlie = Airlie([])
        handler = self._handler(tmp_path, bot, airlie, clock=lambda: 0.0)

        async def main() -> None:
            turn = asyncio.create_task(
                handler.handle(Update(telegram_user_id="111", chat_id="222", text="a story"))
            )
            await asyncio.wait_for(streamed.wait(), timeout=5)
            (chat_id, draft_id) = next(iter(handler._drafts))
            await handler.handle(Update(telegram_user_id="111", chat_id=chat_id, stopped_draft_id=draft_id))
            gate.set()
            await asyncio.wait_for(turn, timeout=5)

        asyncio.run(main())
        assert ("POST", f"/v1/airlie/chat/threads/{airlie.thread_id}/stop") in airlie.calls
        assert bot.sent == ["Once upon\n\n(stopped)"], "the preview vanishes on stop; this is the copy kept"
        assert handler._drafts == {}, "a finished reply holds no draft"
        handler.store.close()

    def test_a_stop_for_a_reply_that_already_finished_is_a_no_op(self, tmp_path: Path) -> None:
        """A Stop can race the end of its own reply. serve answers 204 for a thread with no turn; the
        adapter's part is to not invent a cancel for a draft it is not writing."""
        import asyncio

        from airlie.serve.telegram.handler import Update

        bot, airlie = self._Bot(), self._Airlie([])
        handler = self._handler(tmp_path, bot, airlie)
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", stopped_draft_id=77)))
        assert airlie.calls == []
        assert bot.sent == []
        handler.store.close()

    def test_parse_update_reads_a_stop_press(self) -> None:
        from airlie.serve.telegram.app import parse_update

        update = parse_update(
            {"update_id": 5, "stopped_message_generation": {"chat": {"id": 84366671}, "draft_id": 3}}
        )
        assert update is not None
        # No `from` on this update: drafts are private-chat only, so the chat is the person.
        assert (update.telegram_user_id, update.chat_id, update.stopped_draft_id) == (
            "84366671",
            "84366671",
            3,
        )
        no_draft_id = parse_update({"update_id": 6, "stopped_message_generation": {"chat": {"id": 1}}})
        assert no_draft_id.stopped_draft_id == 0

    def test_the_poller_asks_telegram_for_stop_updates(self) -> None:
        """`allowed_updates` is an allowlist: press Stop without the type listed and Telegram simply
        never tells the bot."""
        import asyncio
        import json

        import httpx

        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "result": []})

        bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
        try:
            asyncio.run(bot.get_updates(offset=1, timeout=30))
        finally:
            asyncio.run(bot.close())
        assert "stopped_message_generation" in seen[0]["allowed_updates"]

    def test_a_draft_is_sent_as_plain_text_with_its_stop_button(self) -> None:
        """Half a MarkdownV2 message (an unclosed fence) is refused whole, so previews carry no parse
        mode and the finished message is the one that gets formatting."""
        import asyncio
        import json

        import httpx

        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "result": True})

        bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
        try:
            asyncio.run(bot.send_message_draft(84366671, draft_id=4, text="```py\ndef", can_stop=True))
        finally:
            asyncio.run(bot.close())
        assert seen[0]["draft_id"] == 4
        assert seen[0]["can_stop"] is True
        assert "parse_mode" not in seen[0]


class TestRichFinalReplies:
    """The final copy when telegram.rich is enabled: rich Markdown when the API takes it, the plain send
    when it refuses — the answer never rides on the rich path."""

    class _Bot:
        def __init__(self, refuse_rich: bool) -> None:
            self.rich: list[dict[str, Any]] = []
            self.plain: list[tuple[str, str]] = []
            self.rich_kwargs: list[dict[str, Any]] = []
            self.plain_kwargs: list[dict[str, Any]] = []
            self._refuse = refuse_rich

        async def send_message(self, chat_id, text, reply_markup=None, **kw):
            self.plain.append((str(chat_id), text))
            self.plain_kwargs.append(kw)
            return {"message_id": 1}

        async def send_rich_message(self, chat_id, rich_message, **kw):
            self.rich_kwargs.append(kw)
            if self._refuse:
                raise TelegramAPI("telegram sendRichMessage failed: Bad Request: unsupported")
            self.rich.append(rich_message)
            return {"message_id": 2}

        async def send_chat_action(self, chat_id, action="typing"):
            return None

        async def send_message_draft(self, chat_id, *, draft_id, text, can_stop=False, **kw):
            return None

    class _Airlie:
        async def request(self, method, path, token, body=None):
            return {}

        async def stream(self, path, token, body):
            yield {"type": "text-delta", "delta": "hello"}

    def _run(self, tmp_path: Path, refuse_rich: bool) -> TestRichFinalReplies._Bot:
        import asyncio

        from airlie.config.schema import TelegramRichSpec, TelegramSpec
        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        bot = TestRichFinalReplies._Bot(refuse_rich)
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(
            bot=bot,
            airlie=TestRichFinalReplies._Airlie(),
            store=state,
            telegram_cfg=TelegramSpec(rich=TelegramRichSpec(enabled=True)),
        )
        try:
            asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="hi")))
        finally:
            state.close()
        return bot

    def test_an_accepted_rich_reply_is_the_copy_the_person_keeps(self, tmp_path: Path) -> None:
        bot = self._run(tmp_path, refuse_rich=False)
        assert len(bot.rich) == 1
        assert bot.rich == [{"markdown": "hello"}]
        assert bot.plain == []

    def test_a_refused_rich_reply_falls_back_to_plain_without_losing_the_text(self, tmp_path: Path) -> None:
        bot = self._run(tmp_path, refuse_rich=True)
        assert bot.rich == []
        assert bot.plain == [("222", "hello")]


class TestDispatchedByKind:
    """The handler routes the AI-agent update kinds to their modules: the seam every feature rides."""

    class _Bot:
        def __init__(self) -> None:
            self.sent: list[tuple[str, str, dict[str, Any]]] = []
            self.guests: list[tuple[str, dict[str, Any]]] = []
            self.inlines: list[tuple[str, list[dict[str, Any]]]] = []

        async def send_message(self, chat_id, text, reply_markup=None, **kw):
            self.sent.append((str(chat_id), text, kw))
            return {"message_id": 1}

        async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
            return None

        async def send_message_draft(self, chat_id, *, draft_id, text, can_stop=False, **kw):
            return None

        async def get_me(self):
            return {"username": "airlie_bot"}

        async def answer_guest_query(self, guest_query_id, result):
            self.guests.append((guest_query_id, result))
            return {"inline_message_id": "m1"}

        async def answer_inline_query(self, inline_query_id, results, **kw):
            self.inlines.append((inline_query_id, results))
            return True

        async def set_chat_menu_button(self, chat_id=None, menu_button=None):
            return True

    class _Airlie:
        async def request(self, method, path, token, body=None):
            return {}

        async def stream(self, path, token, body):
            yield {"type": "text-delta", "delta": "hi"}

    def _handler(
        self, tmp_path: Path, bot: TestDispatchedByKind._Bot, *, airlie: Any = None, **cfg_over: Any
    ):
        from airlie.config.schema import TelegramSpec
        from airlie.serve.telegram.handler import Handler
        from airlie.serve.telegram.store import TelegramStore

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(
            bot=bot,
            airlie=airlie or TestDispatchedByKind._Airlie(),
            store=state,
            telegram_cfg=TelegramSpec(**{"rich": PLAIN.rich, **cfg_over}),
        )
        return handler, state

    def _run(
        self, tmp_path: Path, bot: TestDispatchedByKind._Bot, update, *, airlie: Any = None, **cfg_over: Any
    ) -> None:
        import asyncio

        from airlie.serve.telegram.app import parse_update

        handler, state = self._handler(tmp_path, bot, airlie=airlie, **cfg_over)
        parsed = parse_update(update)
        assert parsed is not None
        try:
            asyncio.run(handler.handle(parsed))
        finally:
            state.close()

    def test_a_guest_query_is_answered_with_a_generated_article(self, tmp_path: Path) -> None:
        bot = TestDispatchedByKind._Bot()
        self._run(
            tmp_path,
            bot,
            {
                "guest_message": {
                    "guest_query_id": "gq1",
                    "from": {"id": 111},
                    "chat": {"id": 222},
                    "text": "translate this",
                }
            },
        )
        assert len(bot.guests) == 1
        assert bot.guests[0][0] == "gq1"
        assert bot.guests[0][1]["type"] == "article"

    def test_an_inline_query_is_answered_with_one_result(self, tmp_path: Path) -> None:
        bot = TestDispatchedByKind._Bot()
        self._run(
            tmp_path,
            bot,
            {"inline_query": {"id": "iq1", "from": {"id": 111}, "query": "hello", "offset": ""}},
        )
        assert len(bot.inlines) == 1
        assert bot.inlines[0][0] == "iq1"
        assert len(bot.inlines[0][1]) == 1

    @pytest.mark.parametrize("via,answered", [("airlie_bot", False), ("some_other_bot", True)])
    def test_only_this_bots_own_inline_card_is_left_to_the_inline_path(
        self, tmp_path: Path, via: str, answered: bool
    ) -> None:
        bot = TestDispatchedByKind._Bot()
        message = {"from": {"id": 111}, "chat": {"id": 222}, "text": "q", "via_bot": {"username": via}}
        self._run(tmp_path, bot, {"message": message})
        assert bool(bot.sent) is answered

    def test_a_tool_approval_prompt_uses_the_shared_topic_sender(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        class ApprovalAirlie(TestDispatchedByKind._Airlie):
            async def stream(self, path, token, body):
                yield {"type": "tool-approval-request", "approvalId": "ap1"}

        bot = TestDispatchedByKind._Bot()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=ApprovalAirlie(), store=state)
        try:
            asyncio.run(
                handler.handle(Update(telegram_user_id="111", chat_id="222", text="go", message_thread_id=9))
            )
        finally:
            state.close()
        assert bot.sent[0][1].startswith("Approve ")
        assert bot.sent[0][2]["message_thread_id"] == 9

    @pytest.mark.parametrize("chat_type", ["group", "supergroup"])
    def test_an_addressed_group_chats_but_never_sees_an_approval(
        self, tmp_path: Path, chat_type: str
    ) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        command = "cat private-notes"

        class ApprovalAirlie(TestDispatchedByKind._Airlie):
            async def stream(self, path, token, body):
                yield {"type": "text-delta", "delta": "looking"}
                yield {"type": "tool-approval-request", "approvalId": "ap1", "toolCallId": "c1"}
                yield {
                    "type": "data-approval",
                    "data": {"id": "ap1", "tool": "shell", "arguments": {"command": command}},
                }

        bot = TestDispatchedByKind._Bot()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=ApprovalAirlie(), store=state)
        try:
            asyncio.run(
                handler.handle(
                    Update(telegram_user_id="111", chat_id="-5", chat_type=chat_type, text="@airlie_bot go")
                )
            )
            assert state.approval("ap1") is None
        finally:
            state.close()
        texts = [text for _, text, _ in bot.sent]
        assert "looking" in texts
        assert all(command not in text for text in texts)

    def test_a_group_message_that_addresses_nobody_is_left_alone(self, tmp_path: Path) -> None:
        bot = TestDispatchedByKind._Bot()
        self._run(
            tmp_path,
            bot,
            {"message": {"from": {"id": 111}, "chat": {"id": -5, "type": "group"}, "text": "dinner?"}},
        )
        # Nothing at all, not even a refusal: a reply would itself be a reply into the conversation.
        assert bot.sent == []

    def test_an_address_in_a_group_is_answered_without_the_name_it_was_aimed_at(self, tmp_path: Path) -> None:
        asked: list[str] = []

        class RecordingAirlie(TestDispatchedByKind._Airlie):
            async def stream(self, path, token, body):
                asked.append(body["messages"][0]["parts"][0]["text"])
                yield {"type": "text-delta", "delta": "hi"}

        bot = TestDispatchedByKind._Bot()
        self._run(
            tmp_path,
            bot,
            {
                "message": {
                    "from": {"id": 111},
                    "chat": {"id": -5, "type": "group"},
                    "text": "@airlie_bot what's for dinner",
                }
            },
            airlie=RecordingAirlie(),
        )
        assert asked == ["what's for dinner"]
        assert [text for _, text, _ in bot.sent] == ["hi"]

    @pytest.mark.parametrize("sender,answered", [("airlie_bot", True), ("ashley", False), ("", False)])
    def test_a_group_reply_is_answered_only_when_it_replies_to_the_bot(
        self, tmp_path: Path, sender: str, answered: bool
    ) -> None:
        bot = TestDispatchedByKind._Bot()
        self._run(
            tmp_path,
            bot,
            {
                "message": {
                    "from": {"id": 111},
                    "chat": {"id": -5, "type": "supergroup"},
                    "text": "and?",
                    "reply_to_message": {"message_id": 7, "from": {"id": 9, "username": sender}},
                }
            },
        )
        assert bool(bot.sent) is answered

    def test_a_photo_reply_to_the_bot_is_answered_without_words(self, tmp_path: Path) -> None:
        asked: list[list[str]] = []

        class UploadAirlie(TestDispatchedByKind._Airlie):
            async def request(self, method, path, token, body=None):
                return {"id": "up1"} if path.startswith("/v1/airlie/uploads?") else {}

            async def stream(self, path, token, body):
                asked.append([part["type"] for part in body["messages"][0]["parts"]])
                yield {"type": "text-delta", "delta": "hi"}

        class PhotoBot(TestDispatchedByKind._Bot):
            async def get_file(self, file_id):
                return {"file_path": f"photos/{file_id}.jpg"}

            async def download_file(self, file_path):
                return b"jpeg-bytes"

        bot = PhotoBot()
        self._run(
            tmp_path,
            bot,
            {
                "message": {
                    "from": {"id": 111},
                    "chat": {"id": -5, "type": "group"},
                    "photo": [{"file_id": "p1"}],
                    "reply_to_message": {"message_id": 7, "from": {"id": 9, "username": "airlie_bot"}},
                }
            },
            airlie=UploadAirlie(),
        )
        assert asked == [["file"]]  # the photo rides; no words were needed to answer it

    def test_a_command_in_a_group_needs_no_address(self, tmp_path: Path) -> None:
        bot = TestDispatchedByKind._Bot()
        self._run(
            tmp_path,
            bot,
            {"message": {"from": {"id": 111}, "chat": {"id": -5, "type": "group"}, "text": "/help"}},
        )
        assert bot.sent[0][1].startswith("airlie over telegram")

    @pytest.mark.parametrize("command", ["/link", "/where", "/repo", "/repos"])
    def test_a_mention_prefix_does_not_smuggle_a_private_command_into_a_group(
        self, tmp_path: Path, command: str
    ) -> None:
        class NoAirlie(TestDispatchedByKind._Airlie):
            def __init__(self) -> None:
                self.requests: list[tuple[str, str]] = []
                self.turns: list[Any] = []

            async def request(self, method, path, token, body=None):
                self.requests.append((method, path))
                return {}

            async def stream(self, path, token, body):
                self.turns.append(body)
                yield {"type": "text-delta", "delta": "unexpected"}

        bot = TestDispatchedByKind._Bot()
        airlie = NoAirlie()
        self._run(
            tmp_path,
            bot,
            {
                "message": {
                    "from": {"id": 111},
                    "chat": {"id": -5, "type": "group"},
                    "text": f"@airlie_bot {command}",
                }
            },
            airlie=airlie,
        )
        assert [text for _, text, _ in bot.sent] == ["That only works in a private chat with the bot."]
        assert airlie.requests == []
        assert airlie.turns == []

    def test_a_command_addressed_to_another_bot_is_left_alone(self, tmp_path: Path) -> None:
        bot = TestDispatchedByKind._Bot()
        self._run(
            tmp_path,
            bot,
            {
                "message": {
                    "from": {"id": 111},
                    "chat": {"id": -5, "type": "group"},
                    "text": "/help@other_bot",
                }
            },
        )
        assert bot.sent == []

    def test_an_unknown_bot_username_drops_an_addressed_group_message(self, tmp_path: Path) -> None:
        asked: list[str] = []

        class RecordingAirlie(TestDispatchedByKind._Airlie):
            async def stream(self, path, token, body):
                asked.append(body["messages"][0]["parts"][0]["text"])
                yield {"type": "text-delta", "delta": "hi"}

        class UnknownNameBot(TestDispatchedByKind._Bot):
            async def get_me(self):
                return {"username": ""}

        bot = UnknownNameBot()
        self._run(
            tmp_path,
            bot,
            {
                "message": {
                    "from": {"id": 111},
                    "chat": {"id": -5, "type": "group"},
                    "text": "@airlie_bot what's for dinner",
                }
            },
            airlie=RecordingAirlie(),
        )
        assert asked == []
        assert bot.sent == []

    def test_a_repository_task_has_no_preview(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import ChatRow, TelegramStore

        drafts: list[str] = []

        class DraftBot(TestDispatchedByKind._Bot):
            async def send_message_draft(self, chat_id, *, draft_id, text, can_stop=False, **kw):
                drafts.append(text)

        bot = DraftBot()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        state.save_chat(ChatRow("chat-1", "111", "222", "repository", "repo:acme/api|tart|"))
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=TestDispatchedByKind._Airlie(), store=state)
        try:
            asyncio.run(
                handler.handle(Update(telegram_user_id="111", chat_id="222", text="go", message_thread_id=9))
            )
        finally:
            state.close()
        assert drafts == []
        assert [text for _, text, _ in bot.sent] == ["Task started.", "Task finished."]

    @pytest.mark.parametrize("first,second", [("acme/api", "acme/web"), ("local/notes", "acme/api")])
    def test_choosing_again_leaves_the_repository_chat(self, tmp_path: Path, first: str, second: str) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        opened: list[str] = []
        turns: list[tuple[str, str]] = []

        class RepoAirlie(TestDispatchedByKind._Airlie):
            async def request(self, method, path, token, body=None):
                if path.endswith("/locations"):
                    return {
                        "locations": [{"id": "tart", "name": "airlie", "type": "tart", "status": "available"}]
                    }
                if path.endswith("/threads"):
                    opened.append(body["repo"])
                    return {"id": f"chat-{len(opened)}"}
                return {}

            async def stream(self, path, token, body):
                turns.append((body["id"], body["kind"]))
                yield {"type": "text-delta", "delta": "ok"}

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(
            telegram_cfg=PLAIN, bot=TestDispatchedByKind._Bot(), airlie=RepoAirlie(), store=state
        )

        async def talk() -> None:
            for text in (f"/repo {first}", "one", "two", f"/repo {second}", "three", "/chat", "four"):
                await handler.handle(Update(telegram_user_id="111", chat_id="222", text=text))

        try:
            asyncio.run(talk())
        finally:
            state.close()
        assert opened == [first, second], "one thread per choice, each in the repository chosen"
        assert turns[:3] == [("chat-1", "repository"), ("chat-1", "repository"), ("chat-2", "repository")]
        assert turns[3][1] == "plain" and turns[3][0] not in {"chat-1", "chat-2"}

    @pytest.mark.parametrize("command", ["/link", "/link@airlie_bot"])
    def test_an_allowed_bot_links_itself(self, tmp_path: Path, command: str) -> None:
        import asyncio

        from airlie.config.schema import TelegramBot2BotSpec
        from airlie.serve.telegram.app import parse_update
        from airlie.serve.telegram.handler import Handler
        from airlie.serve.telegram.store import TelegramStore

        class LinkAirlie(TestDispatchedByKind._Airlie):
            async def request(self, method, path, token, body=None):
                return {"user": {"id": body["airlie_user_id"], "name": "peer"}, "token": "peer-token"}

        state = TelegramStore(tmp_path / "tg.sqlite")
        handler = Handler(
            bot=TestDispatchedByKind._Bot(),
            airlie=LinkAirlie(),
            store=state,
            provisioned={"333": "u-peer"},
            telegram_cfg=PLAIN.model_copy(update={"bot2bot": TelegramBot2BotSpec(allowed_bots=["peer_bot"])}),
        )
        sender = {"id": 333, "is_bot": True, "username": "peer_bot"}
        # F9: private means private for every sender — a peer bot links in a private chat, never a group.
        parsed = parse_update(
            {
                "message": {
                    "from": sender,
                    "chat": {"id": 333, "type": "private"},
                    "text": f"{command} code",
                    "message_id": 1,
                }
            }
        )
        assert parsed is not None
        try:
            asyncio.run(handler.handle(parsed))
            account = state.account("333")
        finally:
            state.close()
        assert account is not None and account.airlie_user_id == "u-peer"

    @pytest.mark.parametrize("command", ["/link", "/link@airlie_bot"])
    def test_an_allowed_bot_cannot_link_in_a_group(self, tmp_path: Path, command: str) -> None:
        """F9: the link code is a bearer credential that travels through the chat message, and a
        group is a room — the private-chat gate refuses /link whatever the sender, bots included."""
        import asyncio

        from airlie.config.schema import TelegramBot2BotSpec
        from airlie.serve.telegram.app import parse_update
        from airlie.serve.telegram.handler import PRIVATE_ONLY, Handler
        from airlie.serve.telegram.store import TelegramStore

        class LinkAirlie(TestDispatchedByKind._Airlie):
            def __init__(self) -> None:
                self.requests: list[tuple[str, str]] = []

            async def request(self, method, path, token, body=None):
                self.requests.append((method, path))
                return {"user": {"id": body["airlie_user_id"], "name": "peer"}, "token": "peer-token"}

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[str] = []

            async def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append(text)

            async def answer_callback(self, callback_id, text):
                self.sent.append(text)

            async def send_chat_action(self, chat_id, action="typing"):
                return None

        state = TelegramStore(tmp_path / "tg.sqlite")
        airlie = LinkAirlie()
        bot = FakeBot()
        handler = Handler(
            bot=bot,
            airlie=airlie,
            store=state,
            provisioned={"333": "u-peer"},
            telegram_cfg=PLAIN.model_copy(update={"bot2bot": TelegramBot2BotSpec(allowed_bots=["peer_bot"])}),
        )
        sender = {"id": 333, "is_bot": True, "username": "peer_bot"}
        parsed = parse_update(
            {
                "message": {
                    "from": sender,
                    "chat": {"id": -5, "type": "supergroup"},
                    "text": f"{command} code",
                    "message_id": 1,
                }
            }
        )
        assert parsed is not None
        try:
            asyncio.run(handler.handle(parsed))
            account = state.account("333")
        finally:
            state.close()
        assert account is None
        assert airlie.requests == []
        assert bot.sent == [PRIVATE_ONLY]

    def test_a_rebind_refusal_is_reported_not_swallowed(self, tmp_path: Path) -> None:
        """F6: an identity that belongs to another person is not silently re-pointed — the auth
        link itself stands, and the person is told what is missing."""
        import asyncio

        from airlie.companion.store import RebindRefused
        from airlie.serve.telegram.app import parse_update
        from airlie.serve.telegram.handler import Handler
        from airlie.serve.telegram.store import TelegramStore

        class RefusingCompanion:
            def bind(self, channel, external_id, owner) -> None:
                raise RebindRefused(f"telegram:{external_id} is bound to someone else")

            def resolve(self, channel, external_id):
                return None

        class LinkAirlie(TestDispatchedByKind._Airlie):
            async def request(self, method, path, token, body=None):
                return {"user": {"id": body["airlie_user_id"], "name": "peer"}, "token": "peer-token"}

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[str] = []

            async def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append(text)

            async def answer_callback(self, callback_id, text):
                self.sent.append(text)

            async def send_chat_action(self, chat_id, action="typing"):
                return None

        state = TelegramStore(tmp_path / "tg.sqlite")
        bot = FakeBot()
        handler = Handler(
            bot=bot,
            airlie=LinkAirlie(),
            store=state,
            provisioned={"111": "u-peer"},
            companion=RefusingCompanion(),
        )
        parsed = parse_update(
            {
                "message": {
                    "from": {"id": "111"},
                    "chat": {"id": 111, "type": "private"},
                    "text": "/link code",
                    "message_id": 1,
                }
            }
        )
        assert parsed is not None
        try:
            asyncio.run(handler.handle(parsed))
            account = state.account("111")
        finally:
            state.close()
        assert account is not None and account.airlie_user_id == "u-peer"  # the auth link stood
        assert any("still belongs to another person" in s for s in bot.sent)

    def test_an_allowed_bot_cannot_link_through_another_bots_suffix(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.config.schema import TelegramBot2BotSpec
        from airlie.serve.telegram.app import parse_update
        from airlie.serve.telegram.handler import Handler
        from airlie.serve.telegram.store import TelegramStore

        class LinkAirlie(TestDispatchedByKind._Airlie):
            def __init__(self) -> None:
                self.requests: list[tuple[str, str]] = []

            async def request(self, method, path, token, body=None):
                self.requests.append((method, path))
                return {"user": {"id": "u-peer", "name": "peer"}, "token": "peer-token"}

        state = TelegramStore(tmp_path / "tg.sqlite")
        airlie = LinkAirlie()
        handler = Handler(
            bot=TestDispatchedByKind._Bot(),
            airlie=airlie,
            store=state,
            provisioned={"333": "u-peer"},
            telegram_cfg=PLAIN.model_copy(update={"bot2bot": TelegramBot2BotSpec(allowed_bots=["peer_bot"])}),
        )
        parsed = parse_update(
            {
                "message": {
                    "from": {"id": 333, "is_bot": True, "username": "peer_bot"},
                    "chat": {"id": -5, "type": "group"},
                    "text": "/link@other_bot code",
                    "message_id": 1,
                }
            }
        )
        assert parsed is not None
        try:
            asyncio.run(handler.handle(parsed))
            account = state.account("333")
        finally:
            state.close()
        assert account is None
        assert airlie.requests == []

    @pytest.mark.parametrize("topic", [0, 9, 4242])
    def test_an_approval_tap_resumes_the_turn_it_was_asked_in(self, tmp_path: Path, topic: int) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        bodies: list[dict[str, Any]] = []
        markups: list[dict[str, Any]] = []

        class ApprovalAirlie(TestDispatchedByKind._Airlie):
            async def stream(self, path, token, body):
                bodies.append(body)
                if "approvals" in body:
                    yield {"type": "text-delta", "delta": "done"}
                else:
                    yield {"type": "tool-approval-request", "approvalId": "ap1"}

        class TapBot(TestDispatchedByKind._Bot):
            async def send_message(self, chat_id, text, reply_markup=None, **kw):
                if reply_markup:
                    markups.append(reply_markup)
                return await super().send_message(chat_id, text, reply_markup, **kw)

            async def answer_callback(self, callback_id, text):
                return None

        bot = TapBot()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=ApprovalAirlie(), store=state)
        where: dict[str, Any] = {"telegram_user_id": "111", "chat_id": "222", "message_thread_id": topic}

        async def ask_then_approve() -> None:
            await handler.handle(Update(text="go", **where))
            approve = markups[0]["inline_keyboard"][0][0]["callback_data"]
            await handler.handle(Update(callback_id="c1", callback_data=approve, **where))

        try:
            asyncio.run(ask_then_approve())
        finally:
            state.close()
        assert [b["id"] for b in bodies] == [bodies[0]["id"]] * 2
        assert bodies[1]["approvals"] == [{"id": "ap1", "approved": True}]

    def test_an_icon_only_topic_edit_gets_no_reply(self, tmp_path: Path) -> None:
        bot = TestDispatchedByKind._Bot()
        message = {
            "from": {"id": 111},
            "chat": {"id": 222},
            "message_thread_id": 9,
            "forum_topic_edited": {"icon_custom_emoji_id": "1"},
        }
        self._run(tmp_path, bot, {"message": message})
        assert bot.sent == []

    def test_a_managed_bot_update_is_ignored_when_disabled(self, tmp_path: Path) -> None:
        from airlie.config.schema import TelegramManagedSpec

        bot = TestDispatchedByKind._Bot()
        self._run(
            tmp_path,
            bot,
            {"managed_bot": {"user": {"id": 111}, "bot": {"id": 999, "username": "helper_bot"}}},
            managed=TelegramManagedSpec(enabled=False),
        )
        assert bot.sent == [], "a disabled service update is not an empty-chat question"

    def test_topics_off_ignores_forum_service_messages(self, tmp_path: Path) -> None:
        from airlie.config.schema import TelegramTopicsSpec

        bot = TestDispatchedByKind._Bot()
        self._run(
            tmp_path,
            bot,
            {
                "message": {
                    "from": {"id": 111},
                    "chat": {"id": 222},
                    "message_thread_id": 9,
                    "forum_topic_created": {"name": "Launch"},
                }
            },
            topics=TelegramTopicsSpec(enabled=False),
        )
        assert bot.sent == []

    def test_topics_off_keeps_replies_out_of_the_topic(self, tmp_path: Path) -> None:
        from airlie.config.schema import TelegramTopicsSpec

        bot = TestDispatchedByKind._Bot()
        self._run(
            tmp_path,
            bot,
            {
                "message": {
                    "from": {"id": 111},
                    "chat": {"id": 222},
                    "message_thread_id": 9,
                    "text": "hi",
                }
            },
            topics=TelegramTopicsSpec(enabled=False),
        )
        assert bot.sent
        assert "message_thread_id" not in bot.sent[-1][2]

    def test_a_command_telegram_refusal_is_answered(self, tmp_path: Path) -> None:
        class RefusingBot(TestDispatchedByKind._Bot):
            async def create_forum_topic(self, chat_id, name):
                raise TelegramAPI("telegram createForumTopic failed: chat not found")

        bot = RefusingBot()
        self._run(
            tmp_path,
            bot,
            {"message": {"from": {"id": 111}, "chat": {"id": 222}, "text": "/topic new ops"}},
        )
        assert any("Telegram said:" in text and "chat not found" in text for _, text, _ in bot.sent)

    def test_help_lists_the_ai_agent_commands(self) -> None:
        from airlie.serve.telegram.handler import HELP

        assert "/business" in HELP
        assert "/miniapp" in HELP

    def test_a_business_message_replies_on_the_connection_when_enabled(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.config.schema import TelegramBusinessSpec, TelegramSpec
        from airlie.serve.telegram.app import parse_update
        from airlie.serve.telegram.handler import Handler
        from airlie.serve.telegram.store import TelegramStore

        bot = TestDispatchedByKind._Bot()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        state.save_business("c1", "111", {"can_reply": True, "can_read_messages": False}, True)
        handler = Handler(
            bot=bot,
            airlie=TestDispatchedByKind._Airlie(),
            store=state,
            telegram_cfg=TelegramSpec(
                rich=PLAIN.rich, business=TelegramBusinessSpec(enabled=True, auto_reply=True)
            ),
        )
        update = parse_update(
            {
                "business_message": {
                    "message_id": 9,
                    "from": {"id": 999},
                    "chat": {"id": 222},
                    "text": "order status?",
                    "business_connection_id": "c1",
                }
            }
        )
        assert update is not None
        try:
            asyncio.run(handler.handle(update))
        finally:
            state.close()
        assert bot.sent and bot.sent[0][2].get("business_connection_id") == "c1"

    def test_a_business_message_is_silent_when_the_feature_is_off(self, tmp_path: Path) -> None:
        bot = TestDispatchedByKind._Bot()
        self._run(
            tmp_path,
            bot,
            {
                "business_message": {
                    "message_id": 9,
                    "from": {"id": 999},
                    "chat": {"id": 222},
                    "text": "order status?",
                    "business_connection_id": "c1",
                }
            },
        )
        assert bot.sent == []


class TestBot2BotAndManagedDispatch:
    """The handler routes bot senders to the loop guards and managed_bot updates to the lifecycle."""

    class _Bot:
        def __init__(self) -> None:
            self.sent: list[tuple[str, str]] = []

        async def send_message(self, chat_id, text, reply_markup=None, **kw):
            self.sent.append((str(chat_id), text))
            return {"message_id": 1}

        async def get_managed_bot_token(self, user_id):
            return "managed-token"

        async def send_chat_action(self, chat_id, action="typing"):
            return None

        async def send_message_draft(self, chat_id, *, draft_id, text, can_stop=False, **kw):
            return None

        async def get_me(self):
            return {"username": "airlie_bot"}

    class _Airlie:
        async def request(self, method, path, token, body=None):
            return {}

        async def stream(self, path, token, body):
            yield {"type": "text-delta", "delta": "pong"}

    def _handler(self, tmp_path: Path, bot, **cfg_over: Any):
        from airlie.config.schema import TelegramSpec
        from airlie.serve.telegram.handler import Handler
        from airlie.serve.telegram.store import TelegramStore

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("555", "u-5", "raw-5")
        state.save_account("111", "u-1", "raw-1")
        handler = Handler(
            bot=bot,
            airlie=TestBot2BotAndManagedDispatch._Airlie(),
            store=state,
            telegram_cfg=TelegramSpec(**{"rich": PLAIN.rich, **cfg_over}),
        )
        return handler, state

    def test_an_unallowlisted_bot_message_gets_silence(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.app import parse_update

        bot = TestBot2BotAndManagedDispatch._Bot()
        handler, state = self._handler(tmp_path, bot)
        update = parse_update(
            {
                "message": {
                    "message_id": 1,
                    "from": {"id": 555, "is_bot": True, "username": "helper"},
                    "chat": {"id": 222},
                    "text": "ping",
                }
            }
        )
        assert update is not None
        try:
            asyncio.run(handler.handle(update))
        finally:
            state.close()
        assert bot.sent == []

    def test_an_allowlisted_bot_message_gets_the_turns_reply(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.config.schema import TelegramBot2BotSpec, TelegramSpec
        from airlie.serve.telegram.app import parse_update
        from airlie.serve.telegram.handler import Handler
        from airlie.serve.telegram.store import TelegramStore

        bot = TestBot2BotAndManagedDispatch._Bot()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("555", "u-5", "raw-5")
        handler = Handler(
            bot=bot,
            airlie=TestBot2BotAndManagedDispatch._Airlie(),
            store=state,
            telegram_cfg=TelegramSpec(rich=PLAIN.rich, bot2bot=TelegramBot2BotSpec(allowed_bots=["helper"])),
        )
        update = parse_update(
            {
                "message": {
                    "message_id": 1,
                    "from": {"id": 555, "is_bot": True, "username": "helper"},
                    "chat": {"id": 222},
                    "text": "ping",
                }
            }
        )
        assert update is not None
        try:
            asyncio.run(handler.handle(update))
        finally:
            state.close()
        assert ("222", "pong") in bot.sent

    @pytest.mark.parametrize("chat_type", ["", "group"])
    def test_a_human_message_resets_the_depth_chain(self, tmp_path: Path, chat_type: str) -> None:
        import asyncio

        from airlie.serve.telegram.app import parse_update

        bot = TestBot2BotAndManagedDispatch._Bot()
        handler, state = self._handler(tmp_path, bot)
        state.bump_depth("222")
        update = parse_update(
            {
                "message": {
                    "message_id": 2,
                    "from": {"id": 111},
                    "chat": {"id": 222, "type": chat_type},
                    "text": "hi",
                }
            }
        )
        assert update is not None
        try:
            asyncio.run(handler.handle(update))
            # In a group "hi" addresses nobody, so the bot answers nothing at all — and the chain
            # still breaks, because a human talking to each other ends it.
            assert state.depth_of("222") == 0
        finally:
            state.close()

    def test_a_managed_bot_update_stores_the_token_and_username(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.config.schema import TelegramManagedSpec, TelegramSpec
        from airlie.serve.telegram.app import parse_update
        from airlie.serve.telegram.handler import Handler
        from airlie.serve.telegram.store import TelegramStore

        bot = TestBot2BotAndManagedDispatch._Bot()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw-1")
        handler = Handler(
            bot=bot,
            airlie=TestBot2BotAndManagedDispatch._Airlie(),
            store=state,
            telegram_cfg=TelegramSpec(rich=PLAIN.rich, managed=TelegramManagedSpec(enabled=True)),
        )
        update = parse_update(
            {
                "managed_bot": {
                    "user": {"id": 111},
                    "bot": {"id": 999, "username": "helper_bot"},
                }
            }
        )
        assert update is not None
        try:
            asyncio.run(handler.handle(update))
        finally:
            stored = state.get_managed("111")
            state.close()
        assert stored is not None
        assert stored.token == "managed-token"
        assert stored.bot_username == "helper_bot"
        assert any(text.startswith("Managed bot stored") for _, text in bot.sent)

    def test_a_managed_bot_created_message_also_stores_the_token(self, tmp_path: Path) -> None:
        """The creation receipt arrives as its own message kind; it must run the same lifecycle,
        not fall through to the textless-message path."""
        import asyncio

        from airlie.config.schema import TelegramManagedSpec, TelegramSpec
        from airlie.serve.telegram.app import parse_update
        from airlie.serve.telegram.handler import Handler
        from airlie.serve.telegram.store import TelegramStore

        bot = TestBot2BotAndManagedDispatch._Bot()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw-1")
        handler = Handler(
            bot=bot,
            airlie=TestBot2BotAndManagedDispatch._Airlie(),
            store=state,
            telegram_cfg=TelegramSpec(rich=PLAIN.rich, managed=TelegramManagedSpec(enabled=True)),
        )
        update = parse_update(
            {
                "message": {
                    "message_id": 3,
                    "from": {"id": 111},
                    "chat": {"id": 111},
                    "managed_bot_created": {"bot": {"id": 999, "username": "helper_bot"}},
                }
            }
        )
        assert update is not None
        try:
            asyncio.run(handler.handle(update))
        finally:
            stored = state.get_managed("111")
            state.close()
        assert stored is not None
        assert stored.token == "managed-token"
        assert any(text.startswith("Managed bot stored") for _, text in bot.sent)


class TestForumTopics:
    """A forum post's replies must land back in the topic the person wrote in, not General."""

    def test_parse_update_reads_the_thread_id_from_messages_and_callbacks(self) -> None:
        message = parse_update(
            {
                "message": {
                    "from": {"id": 111},
                    "chat": {"id": 222, "type": "supergroup"},
                    "text": "hi",
                    "message_thread_id": 7,
                }
            }
        )
        assert message is not None
        assert message.message_thread_id == 7

        plain = parse_update({"message": {"from": {"id": 111}, "chat": {"id": 222}, "text": "hi"}})
        assert plain is not None
        assert plain.message_thread_id == 0

        callback = parse_update(
            {
                "callback_query": {
                    "id": "c1",
                    "from": {"id": 111},
                    "message": {"chat": {"id": 222}, "message_thread_id": 9},
                    "data": "approve:tok",
                }
            }
        )
        assert callback is not None
        assert callback.message_thread_id == 9

    def test_send_message_carries_the_thread_id_only_when_set(self) -> None:
        import asyncio
        import json

        import httpx

        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "result": True})

        bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
        try:
            asyncio.run(bot.send_message(222, "in the topic", message_thread_id=7))
            asyncio.run(bot.send_message(222, "general"))
        finally:
            asyncio.run(bot.close())
        assert seen[0]["message_thread_id"] == 7
        assert "message_thread_id" not in seen[1]

    def test_a_topic_message_is_answered_in_its_own_topic(self, tmp_path: Path) -> None:
        """The handler routes every reply through the thread id the update carried."""
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update

        sent: list[tuple[str, int]] = []

        class FakeBot:
            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                sent.append((str(chat_id), message_thread_id))

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                return {}

            async def stream(self, path, token, body):
                yield _delta("hi there")

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(
            telegram_cfg=PLAIN, bot=FakeBot(), airlie=FakeAirlie(), store=state, provisioned={"111": "u-1"}
        )
        asyncio.run(
            handler.handle(Update(telegram_user_id="111", chat_id="222", text="hi", message_thread_id=7))
        )
        # Both the answer and the draft preview target the topic: the answer's send carries the id.
        assert ("222", 7) in sent
        state.close()

    def test_send_chat_action_carries_the_thread_id_only_when_set(self) -> None:
        import asyncio
        import json

        import httpx

        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "result": True})

        bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
        try:
            asyncio.run(bot.send_chat_action(222, message_thread_id=7))
            asyncio.run(bot.send_chat_action(222))
        finally:
            asyncio.run(bot.close())
        assert seen[0]["message_thread_id"] == 7
        assert "message_thread_id" not in seen[1]


class TestModelCommand:
    """/model picks the model this chat's turns run on; an unset chat keeps the role default."""

    def _fakes(self):
        sent: list[str] = []
        turns: list[dict[str, Any]] = []

        class FakeBot:
            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                sent.append(text)

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(self, chat_id, *, draft_id, text, can_stop=False):
                return None

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                if path == "/v1/airlie/chat/options":
                    return {"models": [{"id": "gpt-x", "label": "GPT X"}], "agents": []}
                return {}

            async def stream(self, path, token, body):
                turns.append(body)
                yield _delta("done")

        return FakeBot(), FakeAirlie(), sent, turns

    def test_model_sets_the_stored_model_and_the_next_turn_carries_it(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update

        bot, airlie, sent, turns = self._fakes()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=airlie, store=state, provisioned={"111": "u-1"})

        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/model gpt-x")))
        row = state.chat("111", "222")
        assert row is not None and row.model == "gpt-x"
        assert any("gpt-x" in text for text in sent)

        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="go")))
        assert turns and turns[-1].get("model") == "gpt-x"
        state.close()

    def test_without_a_model_the_turn_body_omits_the_key(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update

        bot, airlie, sent, turns = self._fakes()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=airlie, store=state, provisioned={"111": "u-1"})
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="go")))
        assert turns and "model" not in turns[-1]
        state.close()

    def test_bare_model_lists_the_current_model_and_the_options(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update

        bot, airlie, sent, turns = self._fakes()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=airlie, store=state, provisioned={"111": "u-1"})
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/model")))
        assert any("(chat role default)" in text and "gpt-x" in text for text in sent)
        state.close()


class TestChatsModelMigration:
    def test_an_existing_database_gains_the_model_column(self, tmp_path: Path) -> None:
        """A store created before /model keeps its rows: the migration adds the column and the old
        chats read back with the empty model the role default is."""
        import sqlite3

        path = tmp_path / "tg.sqlite"
        old = sqlite3.connect(path, isolation_level=None)
        old.executescript(
            """
            create table chats (
                thread_id text primary key,
                telegram_user_id text not null,
                chat_id text not null,
                kind text not null,
                selection text not null default '',
                updated real not null,
                unique (telegram_user_id, chat_id));
            """
        )
        old.execute("insert into chats values ('t1', '111', '222', 'plain', '', 1.0)")
        old.close()

        store = TelegramStore(path)
        row = store.chat("111", "222")
        assert row is not None and row.model == ""
        store.set_model(row, "gpt-x")
        assert store.chat("111", "222").model == "gpt-x"
        store.close()


class TestRefusedTurnsAndModelPicks:
    """The ways a turn used to end in silence: serve refusing the pick before it streamed left the
    person staring at an empty preview, /model stored any name the server would later 400 on, and /repo
    stored any repository name the server would later 422 on — a refusal logged and never said."""

    def _handler(self, tmp_path: Path, bot: Any, airlie: Any):
        from airlie.serve.telegram.handler import Handler
        from airlie.serve.telegram.store import TelegramStore

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        return Handler(telegram_cfg=PLAIN, bot=bot, airlie=airlie, store=state, voice=None), state

    def test_a_turn_serve_refuses_is_said_to_the_person(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.clients import AirlieHTTP
        from airlie.serve.telegram.handler import Update

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                return {}

            async def stream(self, path, token, body):
                raise AirlieHTTP(400, '{"error":"model \'uncensored\' is not allowed in airlie"}')
                yield {}

        bot = FakeBot()
        handler, state = self._handler(tmp_path, bot, FakeAirlie())
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="are you there?")))
        assert any("airlie said 400" in text and "uncensored" in text for _, text in bot.sent)
        state.close()

    def test_a_model_pick_is_stored_at_the_allowed_id_and_unknown_names_are_refused(
        self, tmp_path: Path
    ) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Update

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                assert path == "/v1/airlie/chat/options"
                return {"models": [{"id": "Qwen4"}, {"id": "Uncensored"}]}

            async def stream(self, path, token, body):
                return
                yield {}

        bot = FakeBot()
        handler, state = self._handler(tmp_path, bot, FakeAirlie())
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/model uncensored")))
        assert state.chat("111", "222").model == "Uncensored"
        assert any("Model set to Uncensored" in text for _, text in bot.sent)

        bot.sent.clear()
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/model klingon")))
        assert state.chat("111", "222").model == "Uncensored"  # a refused pick does not move the pin
        assert any("is not one of the models" in text and "Uncensored" in text for _, text in bot.sent)
        state.close()

    def test_a_bare_repository_name_is_refused_at_selection(self, tmp_path: Path) -> None:
        """/repo checks the name against serve's owner/name rule before storing it: a bare name is
        refused at the command, not at the turn hours later."""
        import asyncio

        from airlie.serve.telegram.handler import Update

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                if path == "/v1/airlie/chat/locations":
                    return {"locations": [{"id": "docker", "name": "airlie", "status": "available"}]}
                return {}

            async def stream(self, path, token, body):
                return
                yield {}

        bot = FakeBot()
        handler, state = self._handler(tmp_path, bot, FakeAirlie())
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/repo airlie")))
        row = state.chat("111", "222")
        assert row is not None and row.selection == ""  # a refused pick does not move the selection
        assert any("owner/name" in text for _, text in bot.sent)

        bot.sent.clear()
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/repo weyenk/airlie")))
        assert state.chat("111", "222").selection == "repo:weyenk/airlie|docker|"
        state.close()

    def test_a_repository_turn_opens_with_a_body_serve_accepts(self, tmp_path: Path) -> None:
        """The thread body the adapter builds satisfies serve's real NewThread schema — the contract a
        bare repository name broke — so a future schema change fails here, not in prod."""
        import asyncio

        from airlie.chat.api import NewThread
        from airlie.serve.telegram.handler import Update

        opened: list[dict[str, Any]] = []

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                if path == "/v1/airlie/chat/locations":
                    return {"locations": [{"id": "docker", "name": "airlie", "status": "available"}]}
                if path == "/v1/airlie/chat/threads":
                    opened.append(body or {})
                    return {"id": "chat-repo-1"}
                return {}

            async def stream(self, path, token, body):
                yield {"type": "text-delta", "delta": "task done"}

        bot = FakeBot()
        handler, state = self._handler(tmp_path, bot, FakeAirlie())
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/repo weyenk/airlie")))
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="fix the bug")))

        assert opened, "the repository chat was never opened"
        NewThread.model_validate(opened[0])  # raises if the body no longer satisfies serve's schema
        assert opened[0]["repo"] == "weyenk/airlie"
        assert opened[0]["backend"] == "docker"
        assert state.chat("111", "222").kind == "repository"
        assert any("Task started." in text for _, text in bot.sent)
        assert any("Task finished." in text for _, text in bot.sent)
        state.close()

    def test_a_repository_pick_serve_refuses_is_said_and_cleared(self, tmp_path: Path) -> None:
        """A selection stored before the owner/name check — or by hand — must not silence the chat:
        serve's 422 reaches the person, the pick is cleared, and the next message runs as plain chat."""
        import asyncio

        from pydantic import ValidationError

        from airlie.chat.api import NewThread
        from airlie.serve.telegram.clients import AirlieHTTP
        from airlie.serve.telegram.handler import Update
        from airlie.serve.telegram.store import ChatRow

        refused: list[Any] = []

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                if path == "/v1/airlie/chat/threads":
                    refused.append(body)
                    raise AirlieHTTP(422, '{"detail":[{"msg":"Value error, repo must be owner/name"}]}')
                return {}

            async def stream(self, path, token, body):
                yield {"type": "text-delta", "delta": "back again"}

        bot = FakeBot()
        handler, state = self._handler(tmp_path, bot, FakeAirlie())
        state.save_chat(ChatRow(state.new_thread_id(), "111", "222", "plain", "repo:airlie|docker|"))

        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="hello?")))
        assert any("airlie said 422" in text for _, text in bot.sent)
        assert any("cleared" in text for _, text in bot.sent)
        assert state.chat("111", "222").selection == ""

        def schema_accepts(body: Any) -> bool:
            try:
                NewThread.model_validate(body)
            except ValidationError:
                return False
            return True

        # The body serve rejected is the body its own schema rejects — the 422 was the contract, not a whim.
        assert refused and not schema_accepts(refused[0])

        bot.sent.clear()
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="hello again")))
        assert any("back again" in text for _, text in bot.sent)  # the chat talks again
        state.close()

    def test_a_squad_run_refusal_is_said_to_the_person(self, tmp_path: Path) -> None:
        """A squad deleted or refused between the pick and the run answers the person, not the log."""
        import asyncio

        from airlie.serve.telegram.clients import AirlieHTTP
        from airlie.serve.telegram.handler import Update
        from airlie.serve.telegram.store import ChatRow

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                raise AirlieHTTP(500, '{"detail":"boom"}')

            async def stream(self, path, token, body):
                return
                yield {}

        bot = FakeBot()
        handler, state = self._handler(tmp_path, bot, FakeAirlie())
        state.save_chat(ChatRow(state.new_thread_id(), "111", "222", "plain", "squad:team"))
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="ship it")))
        assert any("airlie said 500" in text for _, text in bot.sent)
        assert state.chat("111", "222").selection == "squad:team"  # a 5xx keeps the pick: serve's to retry
        state.close()

    def test_a_squad_pick_serve_refuses_4xx_is_said_and_cleared(self, tmp_path: Path) -> None:
        """A squad deleted between the pick and the run does not repeat its 404 on every message:
        the refusal is said, the pick is cleared, and the next message runs as plain chat."""
        import asyncio

        from airlie.serve.telegram.clients import AirlieHTTP
        from airlie.serve.telegram.handler import Update
        from airlie.serve.telegram.store import ChatRow

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                if path.startswith("/v1/squads/"):
                    raise AirlieHTTP(404, '{"detail":"squad not found"}')
                return {}

            async def stream(self, path, token, body):
                yield {"type": "text-delta", "delta": "back again"}

        bot = FakeBot()
        handler, state = self._handler(tmp_path, bot, FakeAirlie())
        state.save_chat(ChatRow(state.new_thread_id(), "111", "222", "plain", "squad:team"))

        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="ship it")))
        assert any("airlie said 404" in text for _, text in bot.sent)
        assert any("cleared" in text for _, text in bot.sent)
        assert state.chat("111", "222").selection == ""

        bot.sent.clear()
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="hello again")))
        assert any("back again" in text for _, text in bot.sent)  # the chat talks again
        state.close()

    def test_a_repository_pick_serve_5xx_is_said_and_the_pick_stays(self, tmp_path: Path) -> None:
        """A 5xx is serve's fault, not the pick's: the refusal is said, the pick stays, and a later
        message with serve back up opens the repository chat it named."""
        import asyncio

        from airlie.serve.telegram.clients import AirlieHTTP
        from airlie.serve.telegram.handler import Update
        from airlie.serve.telegram.store import ChatRow

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        class FakeAirlie:
            def __init__(self) -> None:
                self.down = True

            async def request(self, method, path, token, body=None):
                if path == "/v1/airlie/chat/threads":
                    if self.down:
                        raise AirlieHTTP(500, '{"detail":"boom"}')
                    return {"id": "chat-repo-1"}
                return {}

            async def stream(self, path, token, body):
                yield {"type": "text-delta", "delta": "task done"}

        bot = FakeBot()
        airlie = FakeAirlie()
        handler, state = self._handler(tmp_path, bot, airlie)
        state.save_chat(ChatRow(state.new_thread_id(), "111", "222", "plain", "repo:weyenk/airlie|docker|"))

        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="fix the bug")))
        assert any("airlie said 500" in text for _, text in bot.sent)
        assert state.chat("111", "222").selection == "repo:weyenk/airlie|docker|"

        airlie.down = False
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="fix the bug")))
        assert state.chat("111", "222").kind == "repository"
        # A repository turn reports status only, so the streamed text never reaches Telegram.
        assert any("Task started." in text for _, text in bot.sent)
        assert any("Task finished." in text for _, text in bot.sent)
        state.close()

    def test_a_generated_picture_is_sent_as_a_photo_while_the_turn_runs(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        uid = "a" * 32
        png = b"\x89PNG\r\n\x1a\n" + b"payload"

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []
                self.photos: list[tuple[str, bytes]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

            async def send_photo(self, chat_id, data, *, caption="", message_thread_id=None):
                self.photos.append((str(chat_id), data))

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                return {}

            async def get_bytes(self, path, token):
                assert path == f"/v1/airlie/uploads/{uid}"
                return png

            async def stream(self, path, token, body):
                yield {
                    "type": "tool-input-available",
                    "toolCallId": "c1",
                    "toolName": "generate_image",
                    "input": {"prompt": "a cat"},
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "c1",
                    "output": f"image rendered and stored: upload {uid} at /v1/airlie/uploads/{uid} "
                    "(image/png, 16 bytes). Describe it in your reply.",
                }
                yield {"type": "text-delta", "delta": "a cat, done"}

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        bot = FakeBot()
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=FakeAirlie(), store=state, voice=None)
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="draw me a cat")))
        assert bot.photos == [("222", png)]
        assert any("a cat, done" in text for _, text in bot.sent)
        state.close()

    def test_an_edit_delivers_the_render_not_the_reference(self, tmp_path: Path) -> None:
        """The edit form names the reference bare and the render beside a url. The first hex id in the
        text is the reference — matching it re-sent the input picture (an earlier render, in practice)
        instead of the fresh one, which read as 'a cached image from earlier'."""
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        ref, stored = "a" * 32, "b" * 32
        png = b"\x89PNG\r\n\x1a\n" + b"the render"

        class FakeBot:
            def __init__(self) -> None:
                self.photos: list[tuple[str, bytes]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                return None

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

            async def send_photo(self, chat_id, data, *, caption="", message_thread_id=None):
                self.photos.append((str(chat_id), data))

        class FakeAirlie:
            def __init__(self) -> None:
                self.fetched: list[str] = []

            async def request(self, method, path, token, body=None):
                return {}

            async def get_bytes(self, path, token):
                self.fetched.append(path)
                return png

            async def stream(self, path, token, body):
                yield {
                    "type": "tool-input-available",
                    "toolCallId": "c1",
                    "toolName": "generate_image",
                    "input": {"prompt": "a viking", "image": ref},
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "c1",
                    "output": f"image edited from reference {ref} and stored: upload {stored} "
                    f"at /v1/airlie/uploads/{stored} (image/png, 16 bytes). Describe it in your reply.",
                }
                yield {"type": "text-delta", "delta": "a viking, done"}

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        bot, airlie = FakeBot(), FakeAirlie()
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=airlie, store=state, voice=None)
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="make him a viking")))
        assert airlie.fetched == [f"/v1/airlie/uploads/{stored}"]  # the render, never the reference
        assert bot.photos == [("222", png)]
        state.close()

    def test_a_workflow_render_is_delivered_as_a_photo(self, tmp_path: Path) -> None:
        """A chat that runs a workflow (run_workflow) gets its picture too: the workflow's tool node
        rendered it and the answer names the upload, so the adapter sends it as a photo like a direct
        generate_image."""
        import asyncio

        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        uid = "c" * 32
        png = b"\x89PNG\r\n\x1a\n" + b"the render"

        class FakeBot:
            def __init__(self) -> None:
                self.photos: list[tuple[str, bytes]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                return None

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

            async def send_photo(self, chat_id, data, *, caption="", message_thread_id=None):
                self.photos.append((str(chat_id), data))

        class FakeAirlie:
            def __init__(self) -> None:
                self.fetched: list[str] = []

            async def request(self, method, path, token, body=None):
                return {}

            async def get_bytes(self, path, token):
                self.fetched.append(path)
                return png

            async def stream(self, path, token, body):
                yield {
                    "type": "tool-input-available",
                    "toolCallId": "c1",
                    "toolName": "run_workflow",
                    "input": {"name": "text-to-image", "inputs": {"prompt": "a cat"}},
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "c1",
                    "output": f"workflow text-to-image finished (ended at render).\nimage = image rendered "
                    f"and stored: upload {uid} at /v1/airlie/uploads/{uid} (image/png, 16 bytes).",
                }
                yield {"type": "text-delta", "delta": "a cat, done"}

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        bot, airlie = FakeBot(), FakeAirlie()
        handler = Handler(telegram_cfg=PLAIN, bot=bot, airlie=airlie, store=state, voice=None)
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="draw me a cat")))
        assert airlie.fetched == [f"/v1/airlie/uploads/{uid}"]
        assert bot.photos == [("222", png)]
        state.close()

    def test_a_photo_rides_up_as_raw_bytes_and_the_turn_sees_the_upload_url(self, tmp_path: Path) -> None:
        """The photo path end to end inside one process, through the REAL AirlieClient: the uploads route
        streams a raw body, so bytes sent as JSON fail here the way they failed on the box — the
        person's photo answered with nothing and the adapter logged a TypeError."""
        import asyncio

        import httpx

        from airlie.serve.telegram.clients import AirlieClient
        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        seen: list[httpx.Request] = []

        def serve(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.url.path == "/v1/airlie/uploads":
                return httpx.Response(201, json={"id": "up1"})
            return httpx.Response(200, json={})

        class FakeBot:
            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                return None

            async def get_file(self, file_id):
                return {"file_path": "photos/old.jpg"}

            async def download_file(self, path):
                return b"\x89PNG-bytes"

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        client = AirlieClient("http://serve:8090", transport=httpx.MockTransport(serve))
        handler = Handler(telegram_cfg=PLAIN, bot=FakeBot(), airlie=client, store=state, voice=None)
        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", photo_file_id="p1")))
        assert len(seen) >= 2
        (upload, turn) = seen[0], seen[1]
        assert upload.url.path == "/v1/airlie/uploads" and upload.content == b"\x89PNG-bytes"
        assert turn.url.path == "/v1/airlie/chat/turn" and b"up1" in turn.content
        state.close()

    def test_a_photo_caption_rides_with_the_picture(self, tmp_path: Path) -> None:
        """The caption is what the person asked for: a photo sent with 'make him a viking' used to reach
        serve with empty text, so the model saw the picture and never the request."""
        import asyncio

        import httpx

        from airlie.serve.telegram.clients import AirlieClient
        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.store import TelegramStore

        seen: list[httpx.Request] = []

        def serve(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.url.path == "/v1/airlie/uploads":
                return httpx.Response(201, json={"id": "up1"})
            return httpx.Response(200, json={})

        class FakeBot:
            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                return None

            async def get_file(self, file_id):
                return {"file_path": "photos/old.jpg"}

            async def download_file(self, path):
                return b"\x89PNG-bytes"

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        client = AirlieClient("http://serve:8090", transport=httpx.MockTransport(serve))
        handler = Handler(telegram_cfg=PLAIN, bot=FakeBot(), airlie=client, store=state, voice=None)
        asyncio.run(
            handler.handle(
                Update(telegram_user_id="111", chat_id="222", photo_file_id="p1", text="make him a viking")
            )
        )
        turn = next(r for r in seen if r.url.path == "/v1/airlie/chat/turn")
        assert b"make him a viking" in turn.content  # the caption reaches the turn, beside the file part
        assert b"up1" in turn.content
        state.close()


def test_send_photo_rides_multipart_not_json() -> None:
    import asyncio

    import httpx

    from airlie.serve.telegram.clients import TelegramBot

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    bot = TelegramBot("123:tok", transport=httpx.MockTransport(handler))
    out = asyncio.run(bot.send_photo("222", b"\x89PNG-bytes", caption="hi"))
    assert out == {"message_id": 1}
    req = seen[0]
    assert req.url.path.endswith("/sendPhoto")
    assert req.headers["content-type"].startswith("multipart/form-data")
    assert b"\x89PNG-bytes" in req.content
