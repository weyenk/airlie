"""scripts/ingest_health.py: one Apple Health export file into the ingest endpoint.

The HTTP call is a fake: the only thing under test is what the script sends and how it
reads the answer. No server, no Postgres.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ingest_health.py"
spec = importlib.util.spec_from_file_location("ingest_health", SCRIPT)
assert spec and spec.loader
mp = importlib.util.module_from_spec(spec)
sys.modules["ingest_health"] = mp
spec.loader.exec_module(mp)


class FakeResponse:
    def __init__(self, status_code: int = 201, payload: dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self._payload = payload or {}
        self.text = "nope" if status_code != 201 else ""

    def json(self) -> dict[str, Any]:
        return self._payload


def recorder(calls: list[dict[str, Any]], response: FakeResponse):
    def fake_post(url: str, **kwargs: Any) -> FakeResponse:
        calls.append({"url": url, **kwargs})
        return response

    return fake_post


def export_file(tmp_path: Path, body: bytes = b"<HealthData/>") -> Path:
    path = tmp_path / "apple_health_export.xml"
    path.write_bytes(body)
    return path


def test_ingest_posts_the_file_bytes_as_the_person(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []
    post = recorder(calls, FakeResponse(payload={"owner": "u-1", "key": "health:exp-1", "bytes": 13}))
    assert (
        mp.main(
            ["--file", str(export_file(tmp_path)), "--export-id", "exp-1"],
            env={"AIRLIE_HEALTH_TOKEN": "person-token"},
            post=post,
        )
        == 0
    )
    assert calls[0]["url"] == "http://127.0.0.1:8090/v1/airlie/health/samples"
    assert calls[0]["params"] == {"export_id": "exp-1"}
    assert calls[0]["headers"] == {"Authorization": "Bearer person-token"}
    assert calls[0]["content"] == b"<HealthData/>"


def test_serve_url_and_token_env_are_configurable(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []
    post = recorder(calls, FakeResponse(payload={"owner": "u-2", "key": "health:exp-2", "bytes": 1}))
    assert (
        mp.main(
            [
                "--file",
                str(export_file(tmp_path, b"x")),
                "--export-id",
                "exp-2",
                "--serve-url",
                "https://bot.example:8443/",
                "--token-env",
                "MY_TOKEN",
            ],
            env={"MY_TOKEN": "tok"},
            post=post,
        )
        == 0
    )
    assert calls[0]["url"] == "https://bot.example:8443/v1/airlie/health/samples"


def test_missing_token_makes_no_request(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []
    assert (
        mp.main(
            ["--file", str(export_file(tmp_path)), "--export-id", "exp-1"],
            env={},
            post=recorder(calls, FakeResponse()),
        )
        == 2
    )
    assert calls == []


def test_bad_export_id_and_empty_file_make_no_request(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []
    post = recorder(calls, FakeResponse())
    env = {"AIRLIE_HEALTH_TOKEN": "tok"}
    assert mp.main(["--file", str(export_file(tmp_path)), "--export-id", "a/b"], env=env, post=post) == 2
    assert (
        mp.main(["--file", str(export_file(tmp_path, b"")), "--export-id", "exp-1"], env=env, post=post) == 2
    )
    assert mp.main(["--file", str(tmp_path / "nope.xml"), "--export-id", "exp-1"], env=env, post=post) == 2
    assert calls == []


def test_a_refused_ingest_is_a_failure_not_a_success(tmp_path: Path) -> None:
    post = recorder([], FakeResponse(status_code=403))
    assert (
        mp.main(
            ["--file", str(export_file(tmp_path)), "--export-id", "exp-1"],
            env={"AIRLIE_HEALTH_TOKEN": "admin-key"},
            post=post,
        )
        == 1
    )
