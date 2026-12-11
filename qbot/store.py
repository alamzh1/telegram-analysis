"""Хранилище бота в SQLite: сообщения, настройки чатов, отметки и сообщения-напоминания."""

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .common import parse_quiet

# Колонки, которые появились после первой версии: при запуске недостающие
# добавляются, поэтому старая база продолжает работать.
MIGRATIONS = {
    "chats": {
        "title": "TEXT",
        "username": "TEXT",
        "remind_hours": "REAL",      # NULL — по умолчанию, 0 — выключено
        "quiet": "TEXT",             # NULL — по умолчанию, 'off' или '23-9'
        "digest": "INTEGER",         # NULL — по умолчанию (вкл), 0/1
        "active": "INTEGER DEFAULT 1",
        "last_reminder": "TEXT",     # когда бот последний раз напоминал (UTC, ISO)
    },
    "prompts": {
        "user_id": "INTEGER",        # для приглашений: кого пригласили ответить
        "created": "TEXT",
    },
}


@dataclass
class ChatSettings:
    chat_id: int
    title: str
    username: str | None
    remind_hours: float          # 0 — напоминания выключены
    quiet: tuple[int, int] | None
    digest: bool
    last_reminder: datetime | None = None


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


class Store:
    def __init__(self, path: Path, default_remind: float = 3, default_quiet: str = "23-9"):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.default_remind = default_remind
        self.default_quiet = default_quiet
        self._known: dict[int, tuple] = {}   # chat_id -> (title, username): чтобы не писать на каждое сообщение
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS messages (
                chat_id INTEGER, id INTEGER, thread INTEGER, date TEXT,
                author TEXT, author_id INTEGER, text TEXT, reply_to INTEGER,
                is_forwarded INTEGER, PRIMARY KEY (chat_id, id));
            CREATE INDEX IF NOT EXISTS messages_by_date ON messages (chat_id, date);
            CREATE TABLE IF NOT EXISTS chats (chat_id INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS flags (
                chat_id INTEGER, id INTEGER, kind TEXT,  -- 'reminded' | 'closed'
                PRIMARY KEY (chat_id, id, kind));
            -- Сообщения бота, связанные с вопросом: напоминания и приглашения ответить.
            CREATE TABLE IF NOT EXISTS prompts (
                chat_id INTEGER, msg_id INTEGER, kind TEXT,  -- 'reminder' | 'prompt'
                question_id INTEGER, pos INTEGER, html TEXT,
                done INTEGER DEFAULT 0, done_by TEXT,
                PRIMARY KEY (chat_id, msg_id, question_id));
        """)
        for table, columns in MIGRATIONS.items():
            have = {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name not in have:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        self.db.commit()

    # ----- сообщения -----

    def save_message(self, m) -> None:
        reply = m.reply_to_message
        # В форумах каждое сообщение «отвечает» на служебное «тема создана» — это не реплай.
        reply_to = reply.message_id if reply and not reply.forum_topic_created else None
        # Ответ на напоминание или приглашение бота — это ответ на сам вопрос.
        if reply_to is not None:
            reply_to = self.question_for(m.chat_id, reply_to) or reply_to
        user = m.from_user
        self.db.execute(
            "INSERT OR REPLACE INTO messages VALUES (?,?,?,?,?,?,?,?,?)",
            (m.chat_id, m.message_id, m.message_thread_id if m.is_topic_message else None,
             _iso(m.date), user.full_name if user else "unknown",
             user.id if user else None, m.text or m.caption or "", reply_to,
             int(m.forward_origin is not None)))
        if self._known.get(m.chat_id) != (m.chat.title, m.chat.username):
            self.register_chat(m.chat_id, m.chat.title, m.chat.username)   # коммитит
        else:
            self.db.commit()

    def frame(self, chat_id: int, since: datetime) -> pd.DataFrame:
        df = pd.read_sql_query(
            "SELECT * FROM messages WHERE chat_id = ? AND date >= ? ORDER BY date, id",
            self.db, params=(chat_id, _iso(since)))
        df["date"] = pd.to_datetime(df["date"], utc=True, format="ISO8601")
        df["reply_to"] = df["reply_to"].astype("Int64")
        df["is_forwarded"] = df["is_forwarded"].astype(bool)
        return df

    def message(self, chat_id: int, msg_id: int) -> dict | None:
        row = self.db.execute("SELECT author, author_id, text, thread FROM messages WHERE chat_id = ? AND id = ?",
                              (chat_id, msg_id)).fetchone()
        return dict(zip(("author", "author_id", "text", "thread"), row)) if row else None

    # ----- отметки -----

    def flagged(self, chat_id: int, kind: str) -> set[int]:
        rows = self.db.execute("SELECT id FROM flags WHERE chat_id = ? AND kind = ?", (chat_id, kind))
        return {r[0] for r in rows}

    def flag(self, chat_id: int, ids, kind: str) -> None:
        self.db.executemany("INSERT OR IGNORE INTO flags VALUES (?,?,?)",
                            [(chat_id, int(i), kind) for i in ids])
        self.db.commit()

    # ----- чаты и настройки -----

    def register_chat(self, chat_id: int, title: str | None, username: str | None) -> None:
        self.db.execute(
            "INSERT INTO chats(chat_id, title, username, active) VALUES (?,?,?,1) "
            "ON CONFLICT(chat_id) DO UPDATE SET title = COALESCE(excluded.title, title), "
            "username = excluded.username, active = 1",
            (chat_id, title, username))
        self.db.commit()
        self._known[chat_id] = (title, username)

    def deactivate(self, chat_id: int) -> None:
        self.db.execute("UPDATE chats SET active = 0 WHERE chat_id = ?", (chat_id,))
        self.db.commit()
        self._known.pop(chat_id, None)

    def migrate_chat(self, old_id: int, new_id: int) -> None:
        """Группа стала супергруппой: у неё новый id и новая нумерация сообщений.

        Переносим только настройки; старые сообщения к новому чату не относятся.
        """
        self.db.execute("INSERT INTO chats(chat_id) VALUES (?) ON CONFLICT(chat_id) DO NOTHING", (new_id,))
        self.db.execute(
            "UPDATE chats SET (title, username, remind_hours, quiet, digest, active) = "
            "(SELECT title, username, remind_hours, quiet, digest, 1 FROM chats WHERE chat_id = ?) "
            "WHERE chat_id = ?", (old_id, new_id))
        for table in ("messages", "flags", "prompts"):
            self.db.execute(f"DELETE FROM {table} WHERE chat_id = ?", (old_id,))
        self.db.execute("DELETE FROM chats WHERE chat_id = ?", (old_id,))
        self.db.commit()
        self._known.pop(old_id, None)
        self._known.pop(new_id, None)

    def set(self, chat_id: int, key: str, value) -> None:
        if key not in ("remind_hours", "quiet", "digest", "last_reminder"):
            raise ValueError(key)
        if isinstance(value, datetime):
            value = _iso(value)
        self.db.execute("INSERT INTO chats(chat_id) VALUES (?) ON CONFLICT(chat_id) DO NOTHING", (chat_id,))
        self.db.execute(f"UPDATE chats SET {key} = ? WHERE chat_id = ?", (value, chat_id))
        self.db.commit()

    def settings(self, chat_id: int) -> ChatSettings | None:
        row = self.db.execute("SELECT chat_id, title, username, remind_hours, quiet, digest, last_reminder "
                              "FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        if not row:
            return None
        chat_id, title, username, remind, quiet, digest, last = row
        return ChatSettings(
            chat_id=chat_id, title=title or "группа", username=username,
            remind_hours=self.default_remind if remind is None else remind,
            quiet=parse_quiet(self.default_quiet if quiet is None else quiet),
            digest=True if digest is None else bool(digest),
            last_reminder=datetime.fromisoformat(last) if last else None)

    def active_chats(self) -> list[ChatSettings]:
        ids = [r[0] for r in self.db.execute("SELECT chat_id FROM chats WHERE active = 1")]
        return [self.settings(i) for i in ids]

    # ----- сообщения бота про вопросы -----

    def add_prompt(self, chat_id: int, msg_id: int, kind: str, question_ids, html: str = "",
                   user_id: int | None = None) -> None:
        created = _iso(datetime.now(timezone.utc))
        self.db.executemany(
            "INSERT OR REPLACE INTO prompts(chat_id, msg_id, kind, question_id, pos, html, user_id, created) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [(chat_id, msg_id, kind, int(q), n, html, user_id, created) for n, q in enumerate(question_ids, 1)])
        self.db.commit()

    def question_for(self, chat_id: int, msg_id: int) -> int | None:
        """Если msg_id — сообщение бота ровно про один вопрос, возвращает id этого вопроса."""
        rows = self.db.execute("SELECT question_id FROM prompts WHERE chat_id = ? AND msg_id = ?",
                               (chat_id, msg_id)).fetchall()
        return rows[0][0] if len(rows) == 1 else None

    def prompts_for(self, chat_id: int, question_id: int, kind: str, user_id: int | None = None) -> list[int]:
        sql = "SELECT msg_id FROM prompts WHERE chat_id = ? AND question_id = ? AND kind = ?"
        params = [chat_id, question_id, kind]
        if user_id is not None:
            sql += " AND user_id = ?"
            params.append(user_id)
        return [r[0] for r in self.db.execute(sql, params)]

    def stale_prompts(self, older_than: datetime) -> list[tuple[int, int]]:
        """Приглашения ответить, на которые так и не ответили: (chat_id, msg_id)."""
        return self.db.execute("SELECT chat_id, msg_id FROM prompts WHERE kind = 'prompt' AND created < ?",
                               (_iso(older_than),)).fetchall()

    def pending_reminder_questions(self, chat_id: int) -> set[int]:
        rows = self.db.execute("SELECT question_id FROM prompts WHERE chat_id = ? AND kind = 'reminder' "
                               "AND done = 0", (chat_id,))
        return {r[0] for r in rows}

    def mark_done(self, chat_id: int, question_id: int, by: str | None) -> list[int]:
        """Отмечает вопрос решённым во всех напоминаниях; возвращает id затронутых напоминаний."""
        msgs = [r[0] for r in self.db.execute(
            "SELECT msg_id FROM prompts WHERE chat_id = ? AND question_id = ? AND kind = 'reminder' AND done = 0",
            (chat_id, question_id))]
        self.db.execute("UPDATE prompts SET done = 1, done_by = ? WHERE chat_id = ? AND question_id = ? "
                        "AND kind = 'reminder' AND done = 0", (by, chat_id, question_id))
        self.db.commit()
        return msgs

    def reminder_rows(self, chat_id: int, msg_id: int) -> list[tuple]:
        """(question_id, pos, html, done, done_by) для одного напоминания."""
        return self.db.execute("SELECT question_id, pos, html, done, done_by FROM prompts "
                               "WHERE chat_id = ? AND msg_id = ? AND kind = 'reminder' ORDER BY pos",
                               (chat_id, msg_id)).fetchall()

    def delete_prompt(self, chat_id: int, msg_id: int) -> None:
        self.db.execute("DELETE FROM prompts WHERE chat_id = ? AND msg_id = ?", (chat_id, msg_id))
        self.db.commit()

    # ----- уборка -----

    def cleanup(self, older_than: datetime) -> None:
        self.db.execute("DELETE FROM messages WHERE date < ?", (_iso(older_than),))
        for table, col in (("flags", "id"), ("prompts", "question_id")):
            self.db.execute(f"DELETE FROM {table} WHERE NOT EXISTS (SELECT 1 FROM messages m "
                            f"WHERE m.chat_id = {table}.chat_id AND m.id = {table}.{col})")
        self.db.commit()
