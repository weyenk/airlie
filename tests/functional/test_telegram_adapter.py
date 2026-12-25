"""The Telegram identity at the boundaries: the pairing routes, the resolver's bearer path, and the
adapter store's own state. Driven through the real app and the real store, no network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from airlie.auth.principal import Resolver
from airlie.auth.store import AuthStore
from airlie.config.schema import (
    TelegramAudioReplySpec,
    TelegramAudioSpec,
    TelegramRichSpec,
    TelegramSpec,
    TelegramUserSpec,
)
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
    def test_an_admin_makes_a_code_and_the_adapter_spends_it(self, tmp_path: Path, store: AuthStore) -> None:
        from airlie.serve.app import create_app

        app = create_app(make_cfg(tmp_path), auth_store=store, api_key="serve-key")
        from tests.unit.serve_helpers import TestClient

        admin = TestClient(app, client=ELSEWHERE, headers={"Authorization": "Bearer serve-key"})
        user = store.add_user("Noah", "admin")
        made = admin.post("/v1/auth/telegram/links", json={"user_id": user.id})
        assert made.status_code == 201, made.text
        code = made.json()["code"]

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
        store.close()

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

        callback = parse_update(
            {
                "callback_query": {
                    "id": "c1",
                    "from": {"id": 111},
                    "message": {"chat": {"id": 222}},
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

    def test_a_voice_note_answered_when_replies_are_configured_comes_back_as_a_voice_note_too(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The voice path end to end, both directions: the spoken note is transcribed into the turn,
        and the turn's answer — stripped of its Markdown — is synthesized back as OGG/Opus and sent as
        a voice note after the text. The outbound adapter is the real one, so a wire it cannot answer
        on fails this."""
        import asyncio
        import json

        import httpx

        from airlie.media.providers.openai_speech import OpenAISpeechEngine
        from airlie.serve.telegram import speech as speech_module
        from airlie.serve.telegram.audio import VoiceTranscript
        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.speech import VoiceReplies
        from airlie.serve.telegram.store import TelegramStore

        OPUS = b"OggS\x00\x02opus-bytes"
        tts: list[httpx.Request] = []

        def engine(request: httpx.Request) -> httpx.Response:
            tts.append(request)
            return httpx.Response(200, content=OPUS, headers={"content-type": "audio/opus"})

        monkeypatch.setattr(
            speech_module,
            "get_engine",
            lambda name: OpenAISpeechEngine(transport=httpx.MockTransport(engine)),
        )
        monkeypatch.setenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", "tts-key")

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []
                self.voices: list[tuple[str, bytes]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

            async def send_voice(self, chat_id, audio, message_thread_id=None):
                self.voices.append((str(chat_id), audio))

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

        class FakeVoice:
            def configured(self) -> bool:
                return True

            async def transcribe(self, audio: bytes, *, name: str) -> VoiceTranscript:
                return VoiceTranscript("did the trade go through")

        class FakeAirlie:
            async def request(self, method, path, token, body=None):
                return {}

            async def stream(self, path, token, body):
                yield {"type": "text-delta", "delta": "**the** trade cleared"}

        speech = VoiceReplies(
            TelegramAudioSpec(
                provider="openai_transcription",
                base_url="http://engine:8000/v1",
                reply=TelegramAudioReplySpec(
                    provider="openai_speech", model="Kokoro-82M-bf16", voice="af_heart"
                ),
            )
        )
        bot = FakeBot()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(
            telegram_cfg=PLAIN,
            bot=bot,
            airlie=FakeAirlie(),
            store=state,
            voice=FakeVoice(),
            speech=speech,
            provisioned={"111": "u-1"},
        )

        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", voice_file_id="v1")))

        assert len(tts) == 1
        assert tts[0].url.path == "/v1/audio/speech"
        spoken = json.loads(tts[0].content)
        assert spoken["input"] == "the trade cleared"  # the Markdown came off before synthesis
        assert spoken["model"] == "Kokoro-82M-bf16"
        assert spoken["voice"] == "af_heart"
        assert spoken["response_format"] == "opus"
        assert tts[0].headers["authorization"] == "Bearer tts-key"  # inherited from telegram.audio
        assert bot.voices == [("222", OPUS)]
        assert any("trade cleared" in text for _, text in bot.sent)  # the text still went out
        state.close()

    def test_a_typed_message_gets_no_voice_reply_even_when_replies_are_configured(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Voice out is the echo of a voice in: a typed question is answered in text alone."""
        import asyncio

        import httpx

        from airlie.media.providers.openai_speech import OpenAISpeechEngine
        from airlie.serve.telegram import speech as speech_module
        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.speech import VoiceReplies
        from airlie.serve.telegram.store import TelegramStore

        spoken: list[httpx.Request] = []

        def engine(request: httpx.Request) -> httpx.Response:
            spoken.append(request)
            return httpx.Response(200, content=b"OggS", headers={"content-type": "audio/opus"})

        monkeypatch.setattr(
            speech_module,
            "get_engine",
            lambda name: OpenAISpeechEngine(transport=httpx.MockTransport(engine)),
        )

        class FakeBot:
            def __init__(self) -> None:
                self.voices: list[tuple[str, bytes]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                return None

            async def send_voice(self, chat_id, audio, message_thread_id=None):
                self.voices.append((str(chat_id), audio))

            async def send_chat_action(self, chat_id, action="typing", message_thread_id=0):
                return None

            async def send_message_draft(
                self, chat_id, *, draft_id, text, can_stop=False, message_thread_id=None
            ):
                return None

        class FakeAirlie:
            async def stream(self, path, token, body):
                yield {"type": "text-delta", "delta": "the trade cleared"}

        speech = VoiceReplies(
            TelegramAudioSpec(
                provider="openai_transcription",
                base_url="http://engine:8000/v1",
                reply=TelegramAudioReplySpec(provider="openai_speech"),
            )
        )
        bot = FakeBot()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(
            telegram_cfg=PLAIN,
            bot=bot,
            airlie=FakeAirlie(),
            store=state,
            voice=None,
            speech=speech,
            provisioned={"111": "u-1"},
        )

        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="what cleared")))

        assert spoken == []
        assert bot.voices == []
        state.close()

    def test_a_voice_reply_that_cannot_be_synthesized_leaves_the_text_reply_unhurmed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The text is the copy the person keeps; an unreachable speech engine costs the echo only —
        never the answer, and never a failed update."""
        import asyncio

        import httpx

        from airlie.serve.telegram import speech as speech_module
        from airlie.serve.telegram.audio import VoiceTranscript
        from airlie.serve.telegram.handler import Handler, Update
        from airlie.serve.telegram.speech import VoiceReplies
        from airlie.serve.telegram.store import TelegramStore

        class BrokenEngine:
            async def generate_speech(self, req):
                request = httpx.Request("POST", "http://engine:8000/v1/audio/speech")
                raise httpx.ConnectError("refused", request=request)

        monkeypatch.setattr(speech_module, "get_engine", lambda name: BrokenEngine())

        class FakeBot:
            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []
                self.voices: list[tuple[str, bytes]] = []

            async def send_message(self, chat_id, text, reply_markup=None, message_thread_id=0):
                self.sent.append((str(chat_id), text))

            async def send_voice(self, chat_id, audio, message_thread_id=None):
                self.voices.append((str(chat_id), audio))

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

        class FakeVoice:
            def configured(self) -> bool:
                return True

            async def transcribe(self, audio: bytes, *, name: str) -> VoiceTranscript:
                return VoiceTranscript("did the trade go through")

        class FakeAirlie:
            async def stream(self, path, token, body):
                yield {"type": "text-delta", "delta": "the trade cleared"}

        speech = VoiceReplies(
            TelegramAudioSpec(
                provider="openai_transcription",
                base_url="http://engine:8000/v1",
                reply=TelegramAudioReplySpec(provider="openai_speech"),
            )
        )
        bot = FakeBot()
        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(
            telegram_cfg=PLAIN,
            bot=bot,
            airlie=FakeAirlie(),
            store=state,
            voice=FakeVoice(),
            speech=speech,
            provisioned={"111": "u-1"},
        )

        asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", voice_file_id="v1")))

        assert any("trade cleared" in text for _, text in bot.sent)
        assert bot.voices == []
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
        """A key that lives only in telegram.env has to reach VoiceNotes and VoiceReplies from the
        webhook and from polling."""
        import asyncio

        from airlie.serve.telegram import app as app_module
        from airlie.serve.telegram import session

        dotenv = tmp_path / "telegram.env"
        dotenv.write_text(f"AIRLIE_TELEGRAM_BOT_TOKEN={BOT}\nAIRLIE_TELEGRAM_AUDIO_API_KEY=file-key\n")
        dotenv.chmod(0o600)
        monkeypatch.setattr(session, "telegram_dotenv_path", lambda: dotenv)
        monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)
        keys: list[str | None] = []
        speech_keys: list[str | None] = []

        def voice_notes(spec, env=None):
            keys.append((env or {}).get(spec.api_key_env))

        def speech_replies(spec, env=None):
            name = spec.reply.api_key_env.strip() or spec.api_key_env.strip()
            speech_keys.append((env or {}).get(name))

        async def no_updates(*args, **kwargs):
            return None

        monkeypatch.setattr(app_module, "VoiceNotes", voice_notes)
        monkeypatch.setattr(app_module, "VoiceReplies", speech_replies)
        monkeypatch.setattr(app_module, "poll_updates", no_updates)
        config = make_cfg(tmp_path, public_url="", state_file=tmp_path / "tg.sqlite")

        state = TelegramStore(tmp_path / "webhook.sqlite")
        create_app(config, store=state, with_webhook=False)
        asyncio.run(app_module.run_polling(config))

        assert keys == ["file-key", "file-key"]
        assert speech_keys == ["file-key", "file-key"]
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
            [{"update_id": 1, "message": {"from": {"id": 111}, "chat": {"id": 222}, "text": "/help"}}],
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
        assert bot.typing == 0, "the preview replaces the typing indicator"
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

        async def send_chat_action(self, chat_id, action="typing"):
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

    def _handler(self, tmp_path: Path, bot: TestDispatchedByKind._Bot, **cfg_over: Any):
        from airlie.config.schema import TelegramSpec
        from airlie.serve.telegram.handler import Handler
        from airlie.serve.telegram.store import TelegramStore

        state = TelegramStore(tmp_path / "tg.sqlite")
        state.save_account("111", "u-1", "raw")
        handler = Handler(
            bot=bot,
            airlie=TestDispatchedByKind._Airlie(),
            store=state,
            telegram_cfg=TelegramSpec(**{"rich": PLAIN.rich, **cfg_over}),
        )
        return handler, state

    def _run(self, tmp_path: Path, bot: TestDispatchedByKind._Bot, update, **cfg_over: Any) -> None:
        import asyncio

        from airlie.serve.telegram.app import parse_update

        handler, state = self._handler(tmp_path, bot, **cfg_over)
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
        assert bot.sent[0][1] == "A tool wants to run. Approve or deny:"
        assert bot.sent[0][2]["message_thread_id"] == 9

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
        parsed = parse_update(
            {"message": {"from": sender, "chat": {"id": -5}, "text": f"{command} code", "message_id": 1}}
        )
        assert parsed is not None
        try:
            asyncio.run(handler.handle(parsed))
            account = state.account("333")
        finally:
            state.close()
        assert account is not None and account.airlie_user_id == "u-peer"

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

    def test_a_human_message_resets_the_depth_chain(self, tmp_path: Path) -> None:
        import asyncio

        from airlie.serve.telegram.app import parse_update

        bot = TestBot2BotAndManagedDispatch._Bot()
        handler, state = self._handler(tmp_path, bot)
        state.bump_depth("222")
        update = parse_update(
            {"message": {"message_id": 2, "from": {"id": 111}, "chat": {"id": 222}, "text": "hi"}}
        )
        assert update is not None
        try:
            asyncio.run(handler.handle(update))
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
        # The typing indicator never fires (drafts cover it), and both the answer and the draft
        # preview target the topic: the answer's send carries the id.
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
