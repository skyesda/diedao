"""本地 SQLite 历史记录存储。

工作台队列（in_queue=1）与历史归档保存在同一张表中：
- 新检测记录写入 events 表并进入工作台队列；
- 清空工作台只把记录移出队列，历史记录仍保留在数据库中；
- 历史记录可重新载入工作台查看；
- 规则设置与当前选中记录保存在 settings / meta 表。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


class HistoryStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._conn() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY,
                    seq INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT '待复核',
                    channel TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    score REAL NOT NULL DEFAULT 0,
                    in_queue INTEGER NOT NULL DEFAULT 1,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_queue ON events(in_queue, seq DESC);
                CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at DESC, seq DESC);
                CREATE TABLE IF NOT EXISTS settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
                """
            )

    @staticmethod
    def _now() -> str:
        return datetime.now().isoformat(timespec="seconds")

    def _next_seq(self, db) -> int:
        row = db.execute("SELECT COALESCE(MAX(seq), 0) + 1 AS nxt FROM events").fetchone()
        return int(row["nxt"])

    def save_event(self, event: dict, *, summary: str, score: float, in_queue: bool | None = None) -> None:
        now = self._now()
        payload = json.dumps(event, ensure_ascii=False)
        with self._lock, self._conn() as db:
            row = db.execute("SELECT seq, created_at, in_queue FROM events WHERE id = ?", (event["id"],)).fetchone()
            if row is None:
                db.execute(
                    "INSERT INTO events (id, seq, created_at, updated_at, status, channel, location, summary, score,"
                    " in_queue, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        event["id"],
                        self._next_seq(db),
                        now,
                        now,
                        event.get("status") or "待复核",
                        event.get("channel") or "",
                        event.get("location") or "",
                        summary,
                        float(score or 0),
                        1 if in_queue is None else int(bool(in_queue)),
                        payload,
                    ),
                )
            else:
                queue = row["in_queue"] if in_queue is None else int(bool(in_queue))
                db.execute(
                    "UPDATE events SET updated_at = ?, status = ?, channel = ?, location = ?, summary = ?, score = ?,"
                    " in_queue = ?, payload = ? WHERE id = ?",
                    (
                        now,
                        event.get("status") or "待复核",
                        event.get("channel") or "",
                        event.get("location") or "",
                        summary,
                        float(score or 0),
                        queue,
                        payload,
                        event["id"],
                    ),
                )

    def load_queue(self) -> list[dict]:
        with self._lock, self._conn() as db:
            rows = db.execute(
                "SELECT payload FROM events WHERE in_queue = 1 ORDER BY seq DESC"
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def load_event(self, event_id: str) -> dict | None:
        with self._lock, self._conn() as db:
            row = db.execute("SELECT payload FROM events WHERE id = ?", (event_id,)).fetchone()
        return json.loads(row["payload"]) if row else None

    def restore_event(self, event_id: str) -> dict | None:
        """把历史记录重新放回工作台队列并置顶，返回记录内容。"""
        with self._lock, self._conn() as db:
            row = db.execute("SELECT payload FROM events WHERE id = ?", (event_id,)).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE events SET in_queue = 1, seq = ?, updated_at = ? WHERE id = ?",
                (self._next_seq(db), self._now(), event_id),
            )
        return json.loads(row["payload"])

    def archive_queue(self) -> None:
        """清空工作台队列，但保留数据库中的历史记录。"""
        with self._lock, self._conn() as db:
            db.execute("UPDATE events SET in_queue = 0 WHERE in_queue = 1")

    def count_queue(self) -> int:
        with self._lock, self._conn() as db:
            return int(db.execute("SELECT COUNT(*) AS n FROM events WHERE in_queue = 1").fetchone()["n"])

    def history(
        self,
        *,
        keyword: str = "",
        status: str = "",
        channel: str = "",
        page: int = 1,
        page_size: int = 10,
    ) -> dict:
        where, args = [], []
        if keyword:
            like = f"%{keyword}%"
            where.append(
                "(id LIKE ? OR location LIKE ? OR summary LIKE ? OR channel LIKE ? OR payload LIKE ?)"
            )
            args.extend([like] * 5)
        if status:
            where.append("status = ?")
            args.append(status)
        if channel:
            where.append("channel LIKE ?")
            args.append(channel + "%")
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        page_size = max(1, min(50, int(page_size)))
        with self._lock, self._conn() as db:
            total = int(
                db.execute(f"SELECT COUNT(*) AS n FROM events{clause}", args).fetchone()["n"]
            )
            pages = max(1, (total + page_size - 1) // page_size)
            page = max(1, min(pages, int(page)))
            rows = db.execute(
                "SELECT id, created_at, updated_at, status, channel, location, summary, score, in_queue"
                f" FROM events{clause} ORDER BY created_at DESC, seq DESC LIMIT ? OFFSET ?",
                [*args, page_size, (page - 1) * page_size],
            ).fetchall()
            total_all = int(db.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"])
            in_queue = int(
                db.execute("SELECT COUNT(*) AS n FROM events WHERE in_queue = 1").fetchone()["n"]
            )
        items = [
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "status": row["status"],
                "channel": row["channel"],
                "location": row["location"],
                "summary": row["summary"],
                "score": round(float(row["score"] or 0), 4),
                "in_queue": bool(row["in_queue"]),
            }
            for row in rows
        ]
        return {
            "items": items,
            "total": total,
            "page": page,
            "pages": pages,
            "page_size": page_size,
            "total_all": total_all,
            "in_queue": in_queue,
        }

    def save_settings(self, settings: dict) -> None:
        with self._lock, self._conn() as db:
            db.execute(
                "INSERT INTO settings (id, payload, updated_at) VALUES (1, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at",
                (json.dumps(settings, ensure_ascii=False), self._now()),
            )

    def load_settings(self) -> dict | None:
        with self._lock, self._conn() as db:
            row = db.execute("SELECT payload FROM settings WHERE id = 1").fetchone()
        if row is None:
            return None
        try:
            return json.loads(row["payload"])
        except ValueError:
            return None

    def save_selected(self, event_id: str | None) -> None:
        with self._lock, self._conn() as db:
            db.execute(
                "INSERT INTO meta (key, value) VALUES ('selected', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (event_id or "",),
            )

    def load_selected(self) -> str | None:
        with self._lock, self._conn() as db:
            row = db.execute("SELECT value FROM meta WHERE key = 'selected'").fetchone()
        if row is None or not row["value"]:
            return None
        return row["value"]
