"""The auth store's Telegram tables: one-time link codes, per-user bearer credentials, unlink."""

from __future__ import annotations

from pathlib import Path

import pytest

from airlie.auth.store import AuthStore, TelegramLinkConflict
from tests.support.auth_store import Clock


@pytest.fixture
def store(tmp_path: Path):
    s = AuthStore(tmp_path / "auth.sqlite", now=Clock())
    yield s
    s.close()


def test_a_link_code_binds_once_and_issues_a_credential(store: AuthStore) -> None:
    u = store.add_user("Noah", "admin")
    code = store.make_telegram_link(u.id)
    found = store.take_telegram_link(code, "111")
    assert found is not None
    user, token = found
    assert user.id == u.id
    assert store.telegram_user_by_token(token) == user
    assert store.telegram_user("111") == user
    assert store.take_telegram_link(code, "111") is None  # spent: the code is gone


def test_an_expired_code_is_refused(store: AuthStore) -> None:
    u = store.add_user("Noah", "admin")
    code = store.make_telegram_link(u.id, hours=-1)
    assert store.take_telegram_link(code, "111") is None


def test_a_code_for_another_person_is_refused(store: AuthStore) -> None:
    u = store.add_user("Noah", "admin")
    other = store.add_user("Pat", "member")
    code = store.make_telegram_link(u.id)
    assert store.take_telegram_link(code, "111", expected_user_id=other.id) is None
    assert store.take_telegram_link(code, "111", expected_user_id=u.id) is not None


def test_one_account_or_person_holds_one_link(store: AuthStore) -> None:
    u = store.add_user("Noah", "admin")
    v = store.add_user("Pat", "admin")
    store.take_telegram_link(store.make_telegram_link(u.id), "111")
    with pytest.raises(TelegramLinkConflict):
        store.take_telegram_link(store.make_telegram_link(u.id), "222")  # a second account, same person
    with pytest.raises(TelegramLinkConflict):
        store.take_telegram_link(store.make_telegram_link(v.id), "111")  # same account, other person


def test_unlink_kills_the_credential(store: AuthStore) -> None:
    u = store.add_user("Noah", "admin")
    _, token = store.take_telegram_link(store.make_telegram_link(u.id), "111")
    assert store.unlink_telegram("111") is True
    assert store.telegram_user_by_token(token) is None
    assert store.unlink_telegram("111") is False
    assert store.unlink_telegram_user(u.id) is False


def test_deleting_a_user_deletes_their_link(store: AuthStore) -> None:
    u = store.add_user("Noah", "admin")
    _, token = store.take_telegram_link(store.make_telegram_link(u.id), "111")
    store.delete_user(u.id)
    assert store.telegram_user_by_token(token) is None


def test_the_raw_credential_never_lands_in_the_store(store: AuthStore) -> None:
    u = store.add_user("Noah", "admin")
    _, token = store.take_telegram_link(store.make_telegram_link(u.id), "111")
    rows = store.conn.execute("select digest from telegram_tokens").fetchall()
    assert all(row[0] != token for row in rows)
    assert store.conn.execute("select count(*) from telegram_links").fetchone() == (1,)
