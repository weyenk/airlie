"""Every operation the Mac runs is recorded by id, so a reconnect never runs it twice."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


class Journal:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.conn.execute(
            "create table if not exists ops (id text primary key, state text not null, result text)"
        )
        # A crash leaves a running row. It is interrupted, and it is not run again.
        self.conn.execute("update ops set state = 'interrupted' where state = 'running'")

    def begin(self, op_id: str) -> dict[str, Any] | None:
        """None when this id may run. Otherwise the stored outcome, which must be returned as is."""
        row = self.conn.execute("select state, result from ops where id = ?", (op_id,)).fetchone()
        if row is None:
            self.conn.execute("insert into ops (id, state, result) values (?, 'running', null)", (op_id,))
            return None
        state, raw = row
        if state == "done" and raw:
            loaded = json.loads(raw)
            return loaded if isinstance(loaded, dict) else {"ok": False, "error": "bad journal", "output": ""}
        if state == "interrupted":
            return {"ok": False, "error": "interrupted", "output": ""}
        return {"ok": False, "error": "already running", "output": ""}

    def recent(self, limit: int = 8) -> list[str]:
        """The latest operation ids and whether each finished, without the command output."""
        rows = self.conn.execute(
            "select id, state from ops order by rowid desc limit ?",
            (limit,),
        ).fetchall()
        return [f"{row[0]} {row[1]}" for row in rows]

    def finish(self, op_id: str, result: dict[str, Any]) -> None:
        self.conn.execute(
            "update ops set state = 'done', result = ? where id = ?",
            (json.dumps(result), op_id),
        )

    def close(self) -> None:
        self.conn.close()
