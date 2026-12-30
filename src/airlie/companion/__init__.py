"""Companion, per-owner state for the companion — owned by airlie, not by any interface.

One Postgres database holds what every front end shares: which external identity (a Telegram user
id, a web session, ...) acts as which airlie person, and each person's opaque memory blobs. The
store names no channel in its schema beyond the `channel` column adapters pass in, so a new
interface binds to an owner without touching this package. SQLite keeps the fast, per-process
state (threads, auth, adapter turns); Postgres is only for what must survive every surface.
"""

from airlie.companion.store import (
    Actor,
    CompanionError,
    CompanionStore,
    RebindRefused,
    open_companion,
)

__all__ = ["Actor", "CompanionError", "CompanionStore", "RebindRefused", "open_companion"]
