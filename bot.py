"""Telegram-бот «Вопрос без ответа».

Сидит в групповом чате, запоминает сообщения и, если на вопрос никто
не ответил за N часов, напоминает о нём в чате. Логика «что такое вопрос
и ответ» — в tg_analysis/questions.py, здесь только Telegram и хранение.

Запуск:
    export TELEGRAM_BOT_TOKEN=123:ABC   # или строкой в файле .env
    python bot.py

Настройки (переменные окружения или .env):
    TELEGRAM_BOT_TOKEN  токен от @BotFather (обязательно)
    BOT_DB              путь к базе SQLite, по умолчанию data/bot.sqlite
    REMIND_HOURS        через сколько часов напоминать, по умолчанию 3
    QUIET_HOURS         когда молчать (местное время), по умолчанию 23-9
"""

import html
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatMemberStatus, ChatType, ParseMode
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

from tg_analysis.questions import find_questions, open_questions, question_summary, top_helpers

ROOT = Path(__file__).resolve().parent
log = logging.getLogger("qbot")

CHECK_EVERY_MIN = 10       # как часто проверять висящие вопросы
LOOKBACK_HOURS = 72        # сколько истории держать в анализе
MAX_REMIND_AGE_HOURS = 48  # о совсем старых вопросах уже не напоминаем
MAX_IN_ONE_REMINDER = 5

HELP = (
    "Я слежу, чтобы вопросы в чате не терялись.\n\n"
    "Если на вопрос никто не ответил за {hours} ч, я напомню о нём в чате. "
    "Вопрос считается отвеченным, если на него ответили реплаем или кто-то "
    "другой написал сразу после него.\n\n"
    "/open — висящие вопросы\n"
    "/stats [дни] — сколько вопросов закрыто и кто чаще всех помогает\n"
    "/done — реплаем на вопрос: отметить решённым\n"
    "/remind 3 — напоминать через 3 ч (/remind off — выключить), только админы\n\n"
    "Сообщения хранятся только на компьютере владельца бота и только за последние "
    f"{LOOKBACK_HOURS // 24} дня."
)


# ---------- настройки ----------

def load_env(path: Path = ROOT / ".env") -> None:
    """Минимальное чтение .env: строки KEY=VALUE, без перезаписи уже заданных."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def parse_quiet(spec: str) -> tuple[int, int] | None:
    """'23-9' -> (23, 9); пустая строка или 'off' -> None."""
    if not spec or spec.lower() == "off":
        return None
    start, end = spec.split("-")
    return int(start), int(end)


def is_quiet(hour: int, quiet: tuple[int, int] | None) -> bool:
    if quiet is None:
        return False
    start, end = quiet
    return start <= hour < end if start < end else hour >= start or hour < end


# ---------- хранилище ----------

class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS messages (
                chat_id INTEGER, id INTEGER, thread INTEGER, date TEXT,
                author TEXT, author_id INTEGER, text TEXT, reply_to INTEGER,
                is_forwarded INTEGER, PRIMARY KEY (chat_id, id));
            CREATE TABLE IF NOT EXISTS chats (
                chat_id INTEGER PRIMARY KEY, title TEXT, username TEXT,
                remind_hours REAL);
            CREATE TABLE IF NOT EXISTS flags (
                chat_id INTEGER, id INTEGER, kind TEXT,  -- 'reminded' | 'closed'
                PRIMARY KEY (chat_id, id, kind));
        """)

    def save_message(self, m) -> None:
        reply = m.reply_to_message
        # В форумах каждое сообщение «отвечает» на служебное «тема создана» — это не реплай.
        reply_to = reply.message_id if reply and not reply.forum_topic_created else None
        user = m.from_user
        self.db.execute(
            "INSERT OR REPLACE INTO messages VALUES (?,?,?,?,?,?,?,?,?)",
            (m.chat_id, m.message_id, m.message_thread_id if m.is_topic_message else None,
             m.date.astimezone(timezone.utc).isoformat(), user.full_name if user else "unknown",
             user.id if user else None, m.text or m.caption or "", reply_to,
             int(m.forward_origin is not None)))
        self.db.execute("INSERT OR IGNORE INTO chats(chat_id, title, username) VALUES (?,?,?)",
                        (m.chat_id, m.chat.title, m.chat.username))
        self.db.commit()

    def frame(self, chat_id: int, since: datetime) -> pd.DataFrame:
        df = pd.read_sql_query(
            "SELECT * FROM messages WHERE chat_id = ? AND date >= ? ORDER BY date, id",
            self.db, params=(chat_id, since.isoformat()))
        df["date"] = pd.to_datetime(df["date"], utc=True, format="ISO8601")
        df["reply_to"] = df["reply_to"].astype("Int64")
        df["is_forwarded"] = df["is_forwarded"].astype(bool)
        return df

    def flagged(self, chat_id: int, kind: str) -> set[int]:
        rows = self.db.execute("SELECT id FROM flags WHERE chat_id = ? AND kind = ?", (chat_id, kind))
        return {r[0] for r in rows}

    def flag(self, chat_id: int, ids, kind: str) -> None:
        self.db.executemany("INSERT OR IGNORE INTO flags VALUES (?,?,?)",
                            [(chat_id, int(i), kind) for i in ids])
        self.db.commit()

    def chats(self) -> list[tuple]:
        return self.db.execute("SELECT chat_id, title, username, remind_hours FROM chats").fetchall()

    def chat(self, chat_id: int) -> tuple | None:
        return self.db.execute("SELECT chat_id, title, username, remind_hours FROM chats WHERE chat_id = ?",
                               (chat_id,)).fetchone()

    def set_remind(self, chat_id: int, hours: float | None) -> None:
        # 0 — напоминания выключены, NULL — значение по умолчанию.
        self.db.execute("INSERT INTO chats(chat_id, remind_hours) VALUES (?, ?) "
                        "ON CONFLICT(chat_id) DO UPDATE SET remind_hours = excluded.remind_hours",
                        (chat_id, hours))
        self.db.commit()

    def cleanup(self, older_than: datetime) -> None:
        self.db.execute("DELETE FROM messages WHERE date < ?", (older_than.isoformat(),))
        self.db.execute("DELETE FROM flags WHERE NOT EXISTS (SELECT 1 FROM messages m "
                        "WHERE m.chat_id = flags.chat_id AND m.id = flags.id)")
        self.db.commit()


# ---------- вспомогательное ----------

def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def remind_hours_for(app: Application, chat_row) -> float:
    if chat_row and chat_row[3] is not None:
        return chat_row[3]
    return app.bot_data["remind_hours"]


def message_link(chat_id: int, username: str | None, msg_id: int) -> str | None:
    if username:
        return f"https://t.me/{username}/{msg_id}"
    if str(chat_id).startswith("-100"):          # приватная супергруппа
        return f"https://t.me/c/{str(chat_id)[4:]}/{msg_id}"
    return None                                  # в обычных группах ссылок нет


def short(text: str, n: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def ago(ts, now) -> str:
    hours = (pd.Timestamp(now) - ts).total_seconds() / 3600
    return f"{hours:.0f} ч" if hours >= 1 else f"{hours * 60:.0f} мин"


def fmt_min(m) -> str:
    if m is None or pd.isna(m):
        return "—"
    return f"{m:.0f} мин" if m < 90 else f"{m / 60:.1f} ч"


def chat_questions(app: Application, chat_id: int, since: datetime) -> pd.DataFrame:
    store: Store = app.bot_data["store"]
    df = store.frame(chat_id, since)
    return find_questions(df, closed_ids=store.flagged(chat_id, "closed"))


def question_line(q, chat_row, now) -> str:
    link = message_link(chat_row[0], chat_row[2], int(q.id)) if chat_row else None
    quote = html.escape(short(q.text))
    quote = f'<a href="{link}">{quote}</a>' if link else f"«{quote}»"
    return f"• {html.escape(q.author)}: {quote} — {ago(q.date, now)}"


def done_keyboard(ids) -> InlineKeyboardMarkup:
    if len(ids) == 1:
        buttons = [[InlineKeyboardButton("✅ Уже решено", callback_data=f"done:{ids[0]}")]]
    else:
        buttons = [[InlineKeyboardButton(f"✅ Решено №{n}", callback_data=f"done:{i}")]
                   for n, i in enumerate(ids, 1)]
    return InlineKeyboardMarkup(buttons)


async def is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    if update.effective_chat.type == ChatType.PRIVATE:
        return True
    member = await context.bot.get_chat_member(update.effective_chat.id, user_id)
    return member.status in (ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR)


# ---------- обработчики ----------

async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    m = update.effective_message
    if m and m.from_user and not m.from_user.is_bot:
        context.bot_data["store"].save_message(m)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_row = context.bot_data["store"].chat(update.effective_chat.id)
    hours = remind_hours_for(context.application, chat_row)
    text = HELP.format(hours=f"{hours:g}" if hours else "N")
    if update.effective_chat.type == ChatType.PRIVATE:
        text = ("Добавьте меня в групповой чат — и я начну работать.\n"
                "Важно: в @BotFather → /setprivacy → Disable, иначе я не вижу обычные сообщения.\n\n"
                + text)
    await update.effective_message.reply_text(text)


async def cmd_open(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    now = now_utc()
    q = chat_questions(context.application, chat_id, now - timedelta(hours=LOOKBACK_HOURS))
    still = open_questions(q, now, min_age_hours=0.25).tail(10)
    if still.empty:
        await update.effective_message.reply_text("Висящих вопросов нет 👌")
        return
    chat_row = context.bot_data["store"].chat(chat_id)
    lines = [question_line(r, chat_row, now) for r in still.itertuples()]
    await update.effective_message.reply_text(
        "Вопросы без ответа:\n" + "\n".join(lines),
        parse_mode=ParseMode.HTML, disable_web_page_preview=True)


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    days = 3
    if context.args and context.args[0].isdigit():
        days = max(1, min(int(context.args[0]), LOOKBACK_HOURS // 24))
    q = chat_questions(context.application, update.effective_chat.id, now_utc() - timedelta(days=days))
    s = question_summary(q)
    if s["total"] == 0:
        await update.effective_message.reply_text(f"За {days} дн. вопросов не было (или я их ещё не видел).")
        return
    lines = [f"За {days} дн.: вопросов — {s['total']}, с ответом — {s['answered']} ({s['answered_pct']:g}%).",
             f"Обычно ответ приходит через {fmt_min(s['median_wait_min'])}."]
    helpers = top_helpers(q)
    if not helpers.empty:
        lines.append("\nЧаще всех помогают 🙌")
        lines += [f"{n}. {html.escape(r.author)} — {r.answers} (≈{fmt_min(r.median_wait_min)})"
                  for n, r in enumerate(helpers.itertuples(), 1)]
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    m = update.effective_message
    if not m.reply_to_message:
        await m.reply_text("Ответьте этой командой (реплаем) на вопрос, который уже решён.")
        return
    target = m.reply_to_message
    if target.from_user and target.from_user.id != m.from_user.id and not await is_admin(update, context, m.from_user.id):
        await m.reply_text("Закрыть вопрос может его автор или админ.")
        return
    context.bot_data["store"].flag(m.chat_id, [target.message_id], "closed")
    await m.reply_text("Отметил как решённый ✅")


async def cmd_remind(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    m = update.effective_message
    if not await is_admin(update, context, m.from_user.id):
        await m.reply_text("Менять настройку могут только админы чата.")
        return
    arg = (context.args or [""])[0].replace(",", ".").lower()
    store: Store = context.bot_data["store"]
    if arg in ("off", "выкл", "0"):
        store.set_remind(m.chat_id, 0)
        await m.reply_text("Напоминания выключены. /remind 3 — включить снова.")
        return
    try:
        hours = float(arg)
        assert 0.25 <= hours <= MAX_REMIND_AGE_HOURS
    except (ValueError, AssertionError):
        current = remind_hours_for(context.application, store.chat(m.chat_id))
        state = f"сейчас {current:g} ч" if current else "сейчас выключены"
        await m.reply_text(f"Напоминания: {state}. Пример: /remind 2 или /remind off")
        return
    store.set_remind(m.chat_id, hours)
    await m.reply_text(f"Буду напоминать о вопросах без ответа через {hours:g} ч.")


async def on_done_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cq = update.callback_query
    qid = int(cq.data.split(":")[1])
    chat_id = cq.message.chat_id
    store: Store = context.bot_data["store"]
    row = store.db.execute("SELECT author_id FROM messages WHERE chat_id = ? AND id = ?",
                           (chat_id, qid)).fetchone()
    if row and row[0] != cq.from_user.id and not await is_admin(update, context, cq.from_user.id):
        await cq.answer("Закрыть вопрос может его автор или админ.", show_alert=True)
        return
    store.flag(chat_id, [qid], "closed")
    await cq.answer("Отмечено ✅")
    keyboard = cq.message.reply_markup
    rest = [[b for b in r if b.callback_data != cq.data] for r in keyboard.inline_keyboard] if keyboard else []
    rest = [r for r in rest if r]
    if rest:
        await cq.edit_message_reply_markup(InlineKeyboardMarkup(rest))
    else:
        await cq.edit_message_text(cq.message.text_html + "\n\n✅ Решено", parse_mode=ParseMode.HTML,
                                   disable_web_page_preview=True)


# ---------- периодическая проверка ----------

async def check_all(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    store: Store = app.bot_data["store"]
    now = now_utc()
    if is_quiet(datetime.now().hour, app.bot_data["quiet"]):
        return
    for chat_row in store.chats():
        chat_id = chat_row[0]
        hours = remind_hours_for(app, chat_row)
        if not hours:
            continue
        try:
            q = chat_questions(app, chat_id, now - timedelta(hours=LOOKBACK_HOURS))
            due = open_questions(q, now, min_age_hours=hours, max_age_hours=MAX_REMIND_AGE_HOURS)
            due = due[~due["id"].isin(store.flagged(chat_id, "reminded"))].head(MAX_IN_ONE_REMINDER)
            if due.empty:
                continue
            ids = [int(i) for i in due["id"]]
            if len(due) == 1:
                q1 = due.iloc[0]
                await context.bot.send_message(
                    chat_id, f"❓ Этот вопрос ждёт ответа уже {ago(q1.date, now)}. "
                             "Если знаете — ответьте реплаем 🙏",
                    reply_to_message_id=ids[0], allow_sending_without_reply=True,
                    reply_markup=done_keyboard(ids))
            else:
                lines = [question_line(r, chat_row, now).replace("•", f"{n}.", 1)
                         for n, r in enumerate(due.itertuples(), 1)]
                await context.bot.send_message(
                    chat_id, "❓ Эти вопросы пока без ответа:\n" + "\n".join(lines)
                    + "\n\nЕсли знаете — ответьте реплаем на вопрос 🙏",
                    parse_mode=ParseMode.HTML, disable_web_page_preview=True,
                    reply_markup=done_keyboard(ids))
            store.flag(chat_id, ids, "reminded")
        except Exception:
            log.exception("Не удалось проверить чат %s", chat_id)


async def cleanup(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.bot_data["store"].cleanup(now_utc() - timedelta(hours=LOOKBACK_HOURS))


# ---------- запуск ----------

def build_app(token: str, db_path: Path, remind_hours: float, quiet) -> Application:
    app = Application.builder().token(token).build()
    app.bot_data.update(store=Store(db_path), remind_hours=remind_hours, quiet=quiet)
    groups = filters.ChatType.GROUPS
    app.add_handler(CommandHandler(["start", "help"], cmd_help))
    app.add_handler(CommandHandler("open", cmd_open, filters=groups))
    app.add_handler(CommandHandler("stats", cmd_stats, filters=groups))
    app.add_handler(CommandHandler("done", cmd_done, filters=groups))
    app.add_handler(CommandHandler("remind", cmd_remind, filters=groups))
    app.add_handler(CallbackQueryHandler(on_done_button, pattern=r"^done:\d+$"))
    app.add_handler(MessageHandler(groups & ~filters.COMMAND & (filters.TEXT | filters.CAPTION), on_message))
    app.job_queue.run_repeating(check_all, interval=CHECK_EVERY_MIN * 60, first=30)
    app.job_queue.run_repeating(cleanup, interval=6 * 3600, first=60)
    return app


def main() -> None:
    load_env()
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Нет токена. Создайте бота в @BotFather и задайте TELEGRAM_BOT_TOKEN "
                         "(в окружении или в файле .env).")
    db = Path(os.environ.get("BOT_DB", ROOT / "data" / "bot.sqlite"))
    app = build_app(token, db, float(os.environ.get("REMIND_HOURS", 3)),
                    parse_quiet(os.environ.get("QUIET_HOURS", "23-9")))
    log.info("Бот запущен, база %s", db)
    app.run_polling(allowed_updates=["message", "edited_message", "callback_query"])


if __name__ == "__main__":
    main()
