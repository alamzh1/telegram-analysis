"""Сборка бота: обработчики, команды в группе, приветствие, периодические задачи."""

import logging
import os
from datetime import datetime, time, timedelta
from pathlib import Path

from telegram import (BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats,
                      InlineKeyboardButton, InlineKeyboardMarkup, Update)
from telegram.constants import ChatMemberStatus, ParseMode
from telegram.error import NetworkError, TimedOut
from telegram.ext import (Application, CallbackQueryHandler, ChatMemberHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

from tg_analysis.questions import is_question, open_questions

from .common import LOOKBACK_DAYS, fmt_hours, is_admin, now_utc, question_line, stats_text
from .reminders import (chat_questions, check_all, on_answer_button, on_done_button, refresh_reminders,
                        relay_answer, weekly_digest)
from .settings import INTRO, cmd_start, on_menu, settings_link
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("qbot")

CHECK_EVERY_MIN = 5
DIGEST_TIME = time(10, 0)  # понедельник, 10:00 по времени компьютера

GROUP_HELP = (
    INTRO + "\n\n"
    "Вопрос считается отвеченным, если на него ответили реплаем или кто-то другой "
    "написал сразу после него. Иначе через {hours} я напомню о нём.\n\n"
    "/open — висящие вопросы\n"
    "/stats [дни] — сколько вопросов закрыто и кто чаще всех помогает\n"
    "/done — реплаем на вопрос: отметить решённым\n"
    "/settings — настройки (для админов)"
)


def settings_button(context, chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(
        "⚙️ Настроить", url=settings_link(context.bot.username, chat_id))]])


# ---------- группа ----------

async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    m = update.effective_message
    if not m or not m.from_user or m.from_user.is_bot:
        return
    context.bot_data["store"].save_message(m)
    if update.message:  # не правка
        await relay_answer(update, context)


async def on_migrate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Группа стала супергруппой: переносим настройки на новый id."""
    m = update.effective_message
    if m.migrate_to_chat_id:
        log.info("Чат %s стал супергруппой %s", m.chat_id, m.migrate_to_chat_id)
        context.bot_data["store"].migrate_chat(m.chat_id, m.migrate_to_chat_id)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обрывы сети (Mac уснул, Wi-Fi пропал) — нормальная ситуация: одна строка в лог, без трейсбека."""
    if isinstance(context.error, (NetworkError, TimedOut)):
        log.warning("Сеть: %s", context.error.__class__.__name__)
        return
    log.error("Ошибка при обработке обновления", exc_info=context.error)


async def on_my_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Бота добавили в группу или удалили из неё."""
    change = update.my_chat_member
    chat = change.chat
    if chat.type not in ("group", "supergroup"):
        return
    store: Store = context.bot_data["store"]
    was = change.old_chat_member.status
    now = change.new_chat_member.status
    joined = (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR)
    if now in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
        store.deactivate(chat.id)
        return
    store.register_chat(chat.id, chat.title, chat.username)
    if now in joined and was not in joined:
        s = store.settings(chat.id)
        await context.bot.send_message(
            chat.id,
            "👋 Привет! " + INTRO + "\n\n"
            f"Сейчас напоминаю через {fmt_hours(s.remind_hours)}. "
            "Админы могут поменять это и другие настройки в личке со мной:",
            reply_markup=settings_button(context, chat.id))


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store: Store = context.bot_data["store"]
    chat = update.effective_chat
    store.register_chat(chat.id, chat.title, chat.username)
    s = store.settings(chat.id)
    await update.effective_message.reply_text(GROUP_HELP.format(hours=fmt_hours(s.remind_hours)))


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    context.bot_data["store"].register_chat(chat.id, chat.title, chat.username)
    await update.effective_message.reply_text("Настройки открываются в личке со мной:",
                                              reply_markup=settings_button(context, chat.id))


async def cmd_open(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store: Store = context.bot_data["store"]
    chat_id = update.effective_chat.id
    now = now_utc()
    q = chat_questions(store, chat_id, now - timedelta(days=LOOKBACK_DAYS))
    still = open_questions(q, now, min_age_hours=0.25).tail(10)
    if still.empty:
        await update.effective_message.reply_text("Висящих вопросов нет 👌")
        return
    s = store.settings(chat_id)
    await update.effective_message.reply_text(
        "Вопросы без ответа:\n" + "\n".join(question_line(r, s, now) for r in still.itertuples()),
        parse_mode=ParseMode.HTML, disable_web_page_preview=True)


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    days = 7
    if context.args and context.args[0].isdigit():
        days = max(1, min(int(context.args[0]), LOOKBACK_DAYS))
    q = chat_questions(context.bot_data["store"], update.effective_chat.id, now_utc() - timedelta(days=days))
    text = stats_text(q, days) or f"За {days} дн. вопросов не было (или я их ещё не видел)."
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    m = update.effective_message
    if not m.reply_to_message:
        await m.reply_text("Ответьте этой командой (реплаем) на вопрос, который уже решён.")
        return
    store: Store = context.bot_data["store"]
    target = m.reply_to_message
    qid = store.question_for(m.chat_id, target.message_id) or target.message_id
    q = store.message(m.chat_id, qid)
    if q is None or not is_question(q["text"]):
        await m.reply_text("Это сообщение не похоже на вопрос (или оно старше 8 дней).")
        return
    author_id = q["author_id"]
    if author_id != m.from_user.id and not await is_admin(context.bot, m.chat_id, m.from_user.id):
        await m.reply_text("Закрыть вопрос может его автор или админ.")
        return
    store.flag(m.chat_id, [qid], "closed")
    await refresh_reminders(context.bot, store, m.chat_id, {qid: None})
    await m.reply_text("Отметил как решённый ✅")


# ---------- запуск ----------

async def cleanup(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.bot_data["store"].cleanup(now_utc() - timedelta(days=LOOKBACK_DAYS))


def load_env(path: Path = ROOT / ".env") -> None:
    """Минимальное чтение .env: строки KEY=VALUE, без перезаписи уже заданных."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


async def set_commands(app: Application) -> None:
    """Список команд для кнопки «Меню» рядом с полем ввода."""
    await app.bot.set_my_commands([
        BotCommand("open", "Вопросы без ответа"),
        BotCommand("stats", "Статистика за неделю"),
        BotCommand("done", "Реплаем на вопрос: отметить решённым"),
        BotCommand("settings", "Настройки бота (для админов)"),
        BotCommand("help", "Что я умею"),
    ], scope=BotCommandScopeAllGroupChats())
    await app.bot.set_my_commands([
        BotCommand("settings", "Настроить бота в моих группах"),
    ], scope=BotCommandScopeAllPrivateChats())


def build_app(token: str, store: Store) -> Application:
    app = Application.builder().token(token).post_init(set_commands).build()
    app.bot_data["store"] = store
    groups, private = filters.ChatType.GROUPS, filters.ChatType.PRIVATE

    app.add_handler(ChatMemberHandler(on_my_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CommandHandler("start", cmd_start, filters=private))
    app.add_handler(CommandHandler(["settings", "help"], cmd_start, filters=private))
    app.add_handler(CommandHandler(["help", "start"], cmd_help, filters=groups))
    app.add_handler(CommandHandler("settings", cmd_settings, filters=groups))
    app.add_handler(CommandHandler("open", cmd_open, filters=groups))
    app.add_handler(CommandHandler("stats", cmd_stats, filters=groups))
    app.add_handler(CommandHandler("done", cmd_done, filters=groups))
    app.add_handler(CallbackQueryHandler(on_answer_button, pattern=r"^ans:\d+$"))
    app.add_handler(CallbackQueryHandler(on_done_button, pattern=r"^done:\d+$"))
    app.add_handler(CallbackQueryHandler(on_menu, pattern=r"^m:"))
    app.add_handler(MessageHandler(filters.StatusUpdate.MIGRATE, on_migrate))
    # Все обычные сообщения, включая голосовые, фото и стикеры: ими тоже отвечают.
    app.add_handler(MessageHandler(groups & ~filters.COMMAND & ~filters.StatusUpdate.ALL, on_message))
    app.add_error_handler(on_error)

    app.job_queue.run_repeating(check_all, interval=CHECK_EVERY_MIN * 60, first=20)
    app.job_queue.run_repeating(cleanup, interval=6 * 3600, first=60)
    tz = datetime.now().astimezone().tzinfo
    app.job_queue.run_daily(weekly_digest, time=DIGEST_TIME.replace(tzinfo=tz), days=(1,))  # 1 = понедельник
    return app


def main() -> None:
    load_env()
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    for noisy in ("httpx", "apscheduler"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Нет токена. Создайте бота в @BotFather и задайте TELEGRAM_BOT_TOKEN "
                         "(в окружении или в файле .env).")
    db = Path(os.environ.get("BOT_DB", ROOT / "data" / "bot.sqlite"))
    store = Store(db, default_remind=float(os.environ.get("REMIND_HOURS", 3)),
                  default_quiet=os.environ.get("QUIET_HOURS", "23-9"))
    app = build_app(token, store)
    log.info("Бот запущен, база %s", db)
    app.run_polling(allowed_updates=["message", "edited_message", "callback_query", "my_chat_member"])
