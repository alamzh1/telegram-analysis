"""Напоминания о вопросах без ответа и ответ прямо из напоминания.

Сценарий:
  1. Вопрос висит N часов → бот присылает напоминание реплаем на вопрос
     с кнопками «✍️ Ответить» и «✅ Уже решено».
  2. «✍️ Ответить» → бот присылает приглашение с ForceReply: у нажавшего
     сразу открывается поле ввода, привязанное к этому вопросу.
  3. Ответ (на приглашение или реплаем на напоминание) бот пересылает
     реплаем на исходный вопрос — автор вопроса получает уведомление.
  4. Напоминание обновляется: «✅ Ответ от …», кнопки исчезают.
     Если на вопрос ответили обычным способом, бот обновит его сам.
"""

import logging
from datetime import datetime, timedelta

import pandas as pd
from telegram import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from tg_analysis.questions import find_questions, open_questions

from .common import (LOOKBACK_DAYS, MAX_REMIND_AGE_HOURS, ago, esc, is_admin, is_quiet, now_utc,
                     question_line, short, stats_text)
from .store import ChatSettings, Store

log = logging.getLogger("qbot")

MAX_IN_ONE_REMINDER = 5


def chat_questions(store: Store, chat_id: int, since: datetime) -> pd.DataFrame:
    return find_questions(store.frame(chat_id, since), closed_ids=store.flagged(chat_id, "closed"))


def reminder_keyboard(open_items: list[tuple[int, int]], single: bool) -> InlineKeyboardMarkup | None:
    """open_items: (question_id, номер в напоминании) для ещё не решённых вопросов."""
    if not open_items:
        return None
    if single:
        qid = open_items[0][0]
        return InlineKeyboardMarkup([[InlineKeyboardButton("✍️ Ответить", callback_data=f"ans:{qid}"),
                                      InlineKeyboardButton("✅ Уже решено", callback_data=f"done:{qid}")]])
    return InlineKeyboardMarkup([[InlineKeyboardButton(f"✍️ Ответить на №{n}", callback_data=f"ans:{qid}"),
                                  InlineKeyboardButton(f"✅ №{n} решён", callback_data=f"done:{qid}")]
                                 for qid, n in open_items])


def render_reminder(rows: list[tuple]) -> tuple[str, InlineKeyboardMarkup | None]:
    """Текст и кнопки напоминания по его строкам из Store.reminder_rows."""
    html = rows[0][2]
    single = len(rows) == 1
    done_lines = []
    for qid, pos, _, done, by in rows:
        if done:
            who = f"ответ от {esc(by)}" if by else "решено"
            done_lines.append(f"✅ {who[0].upper() + who[1:]}" if single else f"✅ №{pos} — {who}")
    if done_lines:
        html += "\n\n" + "\n".join(done_lines)
    open_items = [(qid, pos) for qid, pos, _, done, _ in rows if not done]
    return html, reminder_keyboard(open_items, single)


async def refresh_reminders(bot, store: Store, chat_id: int, answered: dict[int, str | None]) -> None:
    """Отмечает вопросы решёнными и перерисовывает затронутые напоминания."""
    touched = set()
    for qid, by in answered.items():
        touched.update(store.mark_done(chat_id, qid, by))
    for msg_id in touched:
        text, keyboard = render_reminder(store.reminder_rows(chat_id, msg_id))
        try:
            await bot.edit_message_text(text, chat_id=chat_id, message_id=msg_id, parse_mode=ParseMode.HTML,
                                        reply_markup=keyboard, disable_web_page_preview=True)
        except TelegramError as e:
            log.info("Не удалось обновить напоминание %s: %s", msg_id, e)


async def send_reminder(bot, store: Store, settings: ChatSettings, due: pd.DataFrame, now) -> None:
    ids = [int(i) for i in due["id"]]
    if len(ids) == 1:
        q = due.iloc[0]
        html = (f"❓ Вопрос от <b>{esc(q.author)}</b> ждёт ответа уже {ago(q.date, now)}:\n"
                f"«{esc(short(q.text, 200))}»\n\nЗнаете ответ? Нажмите «Ответить» 👇")
        msg = await bot.send_message(settings.chat_id, html, parse_mode=ParseMode.HTML,
                                     reply_to_message_id=ids[0], allow_sending_without_reply=True,
                                     reply_markup=reminder_keyboard([(ids[0], 1)], single=True))
    else:
        lines = [question_line(r, settings, now, n) for n, r in enumerate(due.itertuples(), 1)]
        html = "❓ Эти вопросы пока без ответа:\n" + "\n".join(lines) + "\n\nЗнаете ответ? Нажмите кнопку 👇"
        msg = await bot.send_message(settings.chat_id, html, parse_mode=ParseMode.HTML,
                                     disable_web_page_preview=True,
                                     reply_markup=reminder_keyboard([(q, n) for n, q in enumerate(ids, 1)],
                                                                    single=False))
    store.add_prompt(settings.chat_id, msg.message_id, "reminder", ids, html)
    store.flag(settings.chat_id, ids, "reminded")


async def check_chat(bot, store: Store, settings: ChatSettings, now, local_hour: int) -> None:
    q = chat_questions(store, settings.chat_id, now - timedelta(days=LOOKBACK_DAYS))
    if q.empty:
        return
    # 1. Вопросы из старых напоминаний, на которые уже ответили, — отмечаем.
    waiting = store.pending_reminder_questions(settings.chat_id)
    answered = q[q["answered"] & q["id"].isin(waiting)]
    if not answered.empty:
        await refresh_reminders(bot, store, settings.chat_id,
                                {int(r.id): r.answered_by for r in answered.itertuples()})
    # 2. Новые напоминания.
    if not settings.remind_hours or is_quiet(local_hour, settings.quiet):
        return
    due = open_questions(q, now, min_age_hours=settings.remind_hours, max_age_hours=MAX_REMIND_AGE_HOURS)
    due = due[~due["id"].isin(store.flagged(settings.chat_id, "reminded"))].head(MAX_IN_ONE_REMINDER)
    if not due.empty:
        await send_reminder(bot, store, settings, due, now)


async def check_all(context: ContextTypes.DEFAULT_TYPE) -> None:
    store: Store = context.bot_data["store"]
    now, hour = now_utc(), datetime.now().hour
    for settings in store.active_chats():
        try:
            await check_chat(context.bot, store, settings, now, hour)
        except Exception:
            log.exception("Не удалось проверить чат %s", settings.chat_id)


async def weekly_digest(context: ContextTypes.DEFAULT_TYPE) -> None:
    store: Store = context.bot_data["store"]
    for settings in store.active_chats():
        if not settings.digest:
            continue
        try:
            q = chat_questions(store, settings.chat_id, now_utc() - timedelta(days=7))
            text = stats_text(q, 7)
            if text:
                await context.bot.send_message(settings.chat_id, "📊 Итоги недели\n\n" + text,
                                               parse_mode=ParseMode.HTML)
        except Exception:
            log.exception("Не удалось отправить сводку в чат %s", settings.chat_id)


# ---------- кнопки и ответы ----------

async def on_answer_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«✍️ Ответить»: открываем нажавшему поле ввода, привязанное к вопросу."""
    cq = update.callback_query
    qid = int(cq.data.split(":")[1])
    chat_id = cq.message.chat_id
    store: Store = context.bot_data["store"]
    q = store.message(chat_id, qid)
    if q is None:
        await cq.answer("Этот вопрос уже слишком старый.", show_alert=True)
        return
    if q["author_id"] == cq.from_user.id:
        await cq.answer("Это ваш вопрос 🙂 Если он решён — нажмите «Уже решено».", show_alert=True)
        return
    # selective + упоминание: поле ввода откроется только у нажавшего.
    prompt = await context.bot.send_message(
        chat_id,
        f"{cq.from_user.mention_html()}, напишите ответ для {esc(q['author'])} 👇\n"
        f"<i>«{esc(short(q['text'], 120))}»</i>",
        parse_mode=ParseMode.HTML,
        reply_markup=ForceReply(selective=True, input_field_placeholder="Ваш ответ…"))
    store.add_prompt(chat_id, prompt.message_id, "prompt", [qid])
    await cq.answer("Напишите ответ в поле ввода 👇")


async def on_done_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cq = update.callback_query
    qid = int(cq.data.split(":")[1])
    chat_id = cq.message.chat_id
    store: Store = context.bot_data["store"]
    q = store.message(chat_id, qid)
    if q and q["author_id"] != cq.from_user.id and not await is_admin(context.bot, chat_id, cq.from_user.id):
        await cq.answer("Закрыть вопрос может его автор или админ.", show_alert=True)
        return
    store.flag(chat_id, [qid], "closed")
    await refresh_reminders(context.bot, store, chat_id, {qid: None})
    await cq.answer("Отмечено ✅")


async def relay_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Если сообщение — ответ на напоминание/приглашение, пересылаем его к вопросу.

    Вызывается из on_message после сохранения. Возвращает True, если это был такой ответ.
    """
    m = update.effective_message
    store: Store = context.bot_data["store"]
    if not m.reply_to_message:
        return False
    target = m.reply_to_message.message_id
    qid = store.question_for(m.chat_id, target)
    if qid is None:
        return False
    q = store.message(m.chat_id, qid)
    if q is None or q["author_id"] == m.from_user.id:
        return False
    text = m.text or m.caption or ""
    await context.bot.send_message(
        m.chat_id, f"💬 {m.from_user.mention_html()} отвечает:\n{esc(text)}",
        parse_mode=ParseMode.HTML, reply_to_message_id=qid, allow_sending_without_reply=True)
    # Приглашения больше не нужны.
    for p in store.prompts_for(m.chat_id, qid, "prompt"):
        try:
            await context.bot.delete_message(m.chat_id, p)
        except TelegramError:
            pass
        store.delete_prompt(m.chat_id, p)
    # Текстовый ответ человека уже продублирован у вопроса — убираем, если боту
    # это разрешено (админ с правом удаления). Фото/файлы не трогаем.
    if m.text:
        try:
            await m.delete()
        except TelegramError:
            pass
    await refresh_reminders(context.bot, store, m.chat_id, {qid: m.from_user.full_name})
    return True
