"""變更提案的儲存（SQLite）。

MCP Server 與 API 是不同的行程，透過同一個 SQLite 檔案共享提案狀態。
狀態流轉：pending → executed / rejected / failed，executed → rolled_back。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS changes (
    id           TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,          -- automation | service_call
    status       TEXT NOT NULL,
    summary      TEXT NOT NULL,
    reason       TEXT NOT NULL,
    payload      TEXT NOT NULL,          -- JSON
    backup       TEXT,                   -- JSON，執行前的狀態，用於回滾
    result       TEXT,                   -- JSON
    created_at   TEXT NOT NULL,
    decided_by   TEXT,
    decided_at   TEXT,
    executed_at  TEXT
);
"""
JSON_FIELDS = ("payload", "backup", "result")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ChangeStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        data = dict(row)
        for key in JSON_FIELDS:
            if data.get(key) is not None:
                data[key] = json.loads(data[key])
        return data

    def create(self, kind: str, payload: dict, summary: str, reason: str) -> dict:
        change_id = f"chg_{uuid.uuid4().hex[:10]}"
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO changes (id, kind, status, summary, reason, payload, created_at)"
                " VALUES (?, ?, 'pending', ?, ?, ?, ?)",
                (change_id, kind, summary, reason, json.dumps(payload, ensure_ascii=False), now_iso()),
            )
        return self.get(change_id)  # type: ignore[return-value]

    def get(self, change_id: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM changes WHERE id = ?", (change_id,)).fetchone()
        return self._row(row)

    def list(self, status: str | None = None, limit: int = 50) -> list[dict]:
        sql, args = "SELECT * FROM changes", []
        if status:
            sql += " WHERE status = ?"
            args.append(status)
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(limit)
        with self._conn() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [self._row(r) for r in rows]  # type: ignore[misc]

    def update(self, change_id: str, *, expect_status: str | None = None, **fields: Any) -> dict:
        """更新欄位。expect_status 用來避免同一個提案被重複核准（樂觀鎖）。"""
        for key in JSON_FIELDS:
            if key in fields and fields[key] is not None:
                fields[key] = json.dumps(fields[key], ensure_ascii=False)
        assignments = ", ".join(f"{k} = ?" for k in fields)
        sql = f"UPDATE changes SET {assignments} WHERE id = ?"
        args = [*fields.values(), change_id]
        if expect_status:
            sql += " AND status = ?"
            args.append(expect_status)
        with self._conn() as conn:
            cur = conn.execute(sql, args)
            if cur.rowcount == 0:
                raise ValueError(f"提案 {change_id} 不存在或狀態已改變（預期 {expect_status}）")
        return self.get(change_id)  # type: ignore[return-value]
