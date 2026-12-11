"""Меню настроек в личке бота.

Попасть в него можно тремя путями: кнопка «⚙️ Настроить» в приветствии
бота в группе, команда /settings в группе или /start в личке. Менять
настройки может только админ группы — это проверяется при каждом нажатии.

callback_data: m:<действие>:<chat_id>[:<значение>]
  m:list              список групп
  m:c:<id>            главное меню группы
  m:r:<id> / m:rs:<id>:<часы>   когда напоминать
  m:q:<id> / m:qs:<id>:<23-9>   тихие часы
  m:d:<id>            сводка по понедельникам вкл/выкл
  m:o:<id> / m:s:<id> висящие вопросы / статистика
"""

from datetime import timedelta

from telegram import InlineKeyboardButton as Btn
from telegram import InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from tg_analysis.questions import open_questions

from .common import (LOOKBACK_DAYS, esc, fmt_hours, fmt_quiet, is_admin, now_utc, parse_quiet,
                     question_line, stats_text)
from .reminders import chat_questions
from .store import Store

REMIND_OPTIONS = [0.25, 1, 2, 3, 6, 12]
QUIET_OPTIONS = ["off", "22-8", "23-9", "0-8"]
REMIND_VALUES = {f"{h:g}": float(h) for h in [0, *REMIND_OPTIONS]}

INTRO = ("Я слежу, чтобы вопросы в группе не терялись: если на вопрос никто не ответил, "
         "напоминаю о нём, и ответить можно прямо из напоминания.")


def settings_link(bot_username: str, chat_id: int) -> str:
    return f"https://t.me/{bot_username}?start=cfg_{chat_id}"


def back(chat_id: int) -> list:
    return [Btn("« Назад", callback_data=f"m:c:{chat_id}")]


def main_menu(s) -> tuple[str, InlineKeyboardMarkup]:
    text = (f"⚙️ <b>{esc(s.title)}</b>\n\n"
            f"Напоминать о вопросе без ответа: <b>{fmt_hours(s.remind_hours)}</b>\n"
            f"Тихие часы: <b>{fmt_quiet(s.quiet)}</b>\n"
            f"Итоги недели по понедельникам: <b>{'вкл' if s.digest else 'выкл'}</b>")
    c = s.chat_id
    kb = [
        [Btn(f"⏰ Напоминать: {fmt_hours(s.remind_hours)}", callback_data=f"m:r:{c}")],
        [Btn(f"🌙 Тихие часы: {fmt_quiet(s.quiet)}", callback_data=f"m:q:{c}")],
        [Btn(f"📊 Итоги недели: {'вкл ✅' if s.digest else 'выкл'}", callback_data=f"m:d:{c}")],
        [Btn("❓ Висящие вопросы", callback_data=f"m:o:{c}"),
         Btn("📈 Статистика", callback_data=f"m:s:{c}")],
        [Btn("« Мои группы", callback_data="m:list")],
    ]
    return text, InlineKeyboardMarkup(kb)


def remind_menu(s) -> tuple[str, InlineKeyboardMarkup]:
    def mark(h):
        return ("• " if h == s.remind_hours else "") + fmt_hours(h)
    row1 = [Btn(mark(h), callback_data=f"m:rs:{s.chat_id}:{h:g}") for h in REMIND_OPTIONS[:3]]
    row2 = [Btn(mark(h), callback_data=f"m:rs:{s.chat_id}:{h:g}") for h in REMIND_OPTIONS[3:]]
    off = [Btn(("• " if not s.remind_hours else "") + "Выключить", callback_data=f"m:rs:{s.chat_id}:0")]
    return ("Через сколько напоминать о вопросе, на который никто не ответил?",
            InlineKeyboardMarkup([row1, row2, off, back(s.chat_id)]))


def quiet_menu(s) -> tuple[str, InlineKeyboardMarkup]:
    buttons = [Btn(("• " if parse_quiet(o) == s.quiet else "") + fmt_quiet(parse_quiet(o)),
                   callback_data=f"m:qs:{s.chat_id}:{o}") for o in QUIET_OPTIONS]
    return ("В какое время не присылать напоминания (время компьютера, где запущен бот)?",
            InlineKeyboardMarkup([buttons[:2], buttons[2:], back(s.chat_id)]))


async def admin_chats(context, user_id: int) -> list:
    store: Store = context.bot_data["store"]
    return [s for s in store.active_chats() if await is_admin(context.bot, s.chat_id, user_id)]


def add_to_group_button(bot_username: str) -> list:
    return [Btn("➕ Добавить в группу", url=f"https://t.me/{bot_username}?startgroup=true")]


async def groups_list(context, user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    chats = await admin_chats(context, user_id)
    add = add_to_group_button(context.bot.username)
    if not chats:
        return (INTRO + "\n\nПока нет групп, где вы админ и где есть я. Добавьте меня в группу:",
                InlineKeyboardMarkup([add]))
    kb = [[Btn(s.title, callback_data=f"m:c:{s.chat_id}")] for s in chats] + [add]
    return "Выберите группу для настройки:", InlineKeyboardMarkup(kb)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/start в личке, в том числе по ссылке ?start=cfg_<chat_id>."""
    user = update.effective_user
    store: Store = context.bot_data["store"]
    arg = context.args[0] if context.args else ""
    if arg.startswith("cfg_") and arg[4:].lstrip("-").isdigit():
        chat_id = int(arg[4:])
        s = store.settings(chat_id)
        if s and await is_admin(context.bot, chat_id, user.id):
            text, kb = main_menu(s)
            await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
            return
        await update.effective_message.reply_text("Настраивать бота могут только админы этой группы.")
        return
    text, kb = await groups_list(context, user.id)
    await update.effective_message.reply_text(text, reply_markup=kb)


async def on_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cq = update.callback_query
    store: Store = context.bot_data["store"]
    parts = cq.data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "list":
        text, kb = await groups_list(context, cq.from_user.id)
        await cq.edit_message_text(text, reply_markup=kb)
        await cq.answer()
        return

    if len(parts) < 3 or not parts[2].lstrip("-").isdigit():
        await cq.answer()
        return
    chat_id = int(parts[2])
    s = store.settings(chat_id)
    if s is None or not await is_admin(context.bot, chat_id, cq.from_user.id):
        await cq.answer("Настраивать бота могут только админы этой группы.", show_alert=True)
        return

    toast = None
    value = parts[3] if len(parts) > 3 else None
    # Значения сверяем со списком: callback_data присылает клиент, ему нельзя доверять.
    if action == "rs" and value in REMIND_VALUES:
        store.set(chat_id, "remind_hours", REMIND_VALUES[value])
        toast, action = "Сохранено", "c"
    elif action == "qs" and value in QUIET_OPTIONS:
        store.set(chat_id, "quiet", value)
        toast, action = "Сохранено", "c"
    elif action == "d":
        store.set(chat_id, "digest", int(not s.digest))
        toast, action = "Сохранено", "c"
    s = store.settings(chat_id)

    if action == "c":
        text, kb = main_menu(s)
    elif action == "r":
        text, kb = remind_menu(s)
    elif action == "q":
        text, kb = quiet_menu(s)
    elif action in ("o", "s"):
        now = now_utc()
        days = 7 if action == "s" else LOOKBACK_DAYS
        q = chat_questions(store, chat_id, now - timedelta(days=days))
        if action == "o":
            still = open_questions(q, now, min_age_hours=0.25).tail(10)
            text = ("Вопросы без ответа:\n" + "\n".join(question_line(r, s, now) for r in still.itertuples())
                    if not still.empty else "Висящих вопросов нет 👌")
        else:
            text = stats_text(q, 7) or "За неделю вопросов не было (или я их ещё не видел)."
        text = f"<b>{esc(s.title)}</b>\n\n" + text
        kb = InlineKeyboardMarkup([back(chat_id)])
    else:
        await cq.answer()
        return

    await cq.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
    await cq.answer(toast)
