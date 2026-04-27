from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any


class ChatHistoryStore:
    def __init__(self, config_dir: str | Path):
        self.path = Path(config_dir) / "chat_history.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._ensure_schema()

    def _ensure_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chat_sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                provider TEXT,
                model TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                metadata_json TEXT
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
                seq INTEGER NOT NULL,
                role TEXT NOT NULL,
                content_text TEXT NOT NULL,
                thinking_text TEXT,
                finish_reason TEXT,
                usage_json TEXT,
                request_id TEXT,
                created_at INTEGER NOT NULL,
                is_partial INTEGER NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_chat_messages_session_seq
                ON chat_messages(session_id, seq);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def ensure_session(
        self,
        session_id: str,
        *,
        title: str = "New Chat",
        source: str = "local_chat_window",
        model: str | None = None,
        provider: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO chat_sessions (id, title, source, provider, model, created_at, updated_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    updated_at=excluded.updated_at,
                    title=CASE
                        WHEN chat_sessions.title IN ('New Chat', 'Untitled Chat') THEN excluded.title
                        ELSE chat_sessions.title
                    END,
                    model=COALESCE(excluded.model, chat_sessions.model),
                    provider=COALESCE(excluded.provider, chat_sessions.provider)
                """,
                (
                    session_id,
                    title,
                    source,
                    provider,
                    model,
                    now,
                    now,
                    json.dumps(metadata or {}, ensure_ascii=True),
                ),
            )
            self._conn.commit()

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        thinking: str | None = None,
        is_partial: bool = False,
        request_id: str | None = None,
        finish_reason: str | None = None,
        usage: dict[str, Any] | None = None,
    ) -> str:
        now = int(time.time())
        with self._lock:
            seq = self._next_seq(session_id)
            message_id = uuid.uuid4().hex
            self._conn.execute(
                """
                INSERT INTO chat_messages (
                    id, session_id, seq, role, content_text, thinking_text,
                    finish_reason, usage_json, request_id, created_at, is_partial
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    session_id,
                    seq,
                    role,
                    content,
                    thinking,
                    finish_reason,
                    json.dumps(usage, ensure_ascii=True) if usage else None,
                    request_id,
                    now,
                    1 if is_partial else 0,
                ),
            )
            self._conn.execute("UPDATE chat_sessions SET updated_at=? WHERE id=?", (now, session_id))
            self._conn.commit()
            return message_id

    def _next_seq(self, session_id: str) -> int:
        row = self._conn.execute(
            "SELECT COALESCE(MAX(seq), -1) + 1 AS next_seq FROM chat_messages WHERE session_id=?",
            (session_id,),
        ).fetchone()
        return int(row["next_seq"] if row else 0)

    def list_sessions(self, query: str = "") -> list[dict[str, Any]]:
        query = str(query or "").strip()
        with self._lock:
            if query:
                like = f"%{query}%"
                rows = self._conn.execute(
                    """
                    SELECT DISTINCT s.*
                    FROM chat_sessions s
                    LEFT JOIN chat_messages m ON m.session_id = s.id
                    WHERE s.title LIKE ? OR m.content_text LIKE ? OR COALESCE(m.thinking_text, '') LIKE ?
                    ORDER BY s.updated_at DESC
                    """,
                    (like, like, like),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM chat_sessions ORDER BY updated_at DESC"
                ).fetchall()
        return [dict(row) for row in rows]

    def get_messages(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM chat_messages WHERE session_id=? ORDER BY seq ASC",
                (session_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def rename_session(self, session_id: str, title: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE chat_sessions SET title=?, updated_at=? WHERE id=?",
                (str(title or "").strip() or "Untitled Chat", int(time.time()), session_id),
            )
            self._conn.commit()

    def export_markdown(self, session_id: str) -> str:
        sessions = {row["id"]: row for row in self.list_sessions()}
        session = sessions.get(session_id) or {"title": "Chat"}
        lines = [f"# {session.get('title') or 'Chat'}", ""]
        for message in self.get_messages(session_id):
            role = str(message.get("role") or "").title() or "Message"
            lines.append(f"## {role}")
            thinking = str(message.get("thinking_text") or "").strip()
            if thinking:
                lines.append("")
                lines.append("<details><summary>Thinking</summary>")
                lines.append("")
                lines.append(thinking)
                lines.append("")
                lines.append("</details>")
            lines.append("")
            lines.append(str(message.get("content_text") or ""))
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"
