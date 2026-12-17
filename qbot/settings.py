"""Меню настроек в личке бота.

Попасть в него можно тремя путями: кнопка «⚙️ Настроить» в приветствии
бота в группе, команда /settings в группе или /start в личке. Менять
настройки может только админ группы — это проверяется при каждом нажатии.

При первом открытии — быстрая настройка: тип чата → часовой пояс → готово.

callback_data: m:<действие>:<chat_id>[:<значение>…]
  m:list                     список групп
  m:c:<id>                   главное меню группы
  m:wz / m:pre:<key> / m:man быстрая настройка: выбор типа чата / «настрою сам»
  m:r / m:rs:<ч> / m:ri      когда напоминать / своё значение текстом
  m:q / m:qs:<23-9>          тихие часы; m:qa → m:qb:<с> → m:qe:<с>:<до> — свои часы
  m:t / m:ts:<мин>[:w]       часовой пояс (w — шаг быстрой настройки)
  m:w / m:ws:<мин>           что считать ответом
  m:d / m:dt / m:dd:<день> / m:dh:<час>   итоги недели
  m:p / m:ps:<код> / m:pr    пауза / снять паузу
  m:e                        пример напоминания
  m:x / m:xy                 сброс настроек
  m:o / m:s                  висящие вопросы / статистика
"""

import re
from datetime import timedelta

from telegram import InlineKeyboardButton as Btn
from telegram import InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from tg_analysis.questions import open_questions

from .common import (LOOKBACK_DAYS, MAX_REMIND_AGE_HOURS, esc, fmt_hours, is_admin, now_utc, parse_quiet,
                     question_line, stats_text)
from .reminders import chat_questions, reminder_keyboard, single_reminder_html
from .store import ChatSettings, Store

INTRO = ("Я слежу, чтобы вопросы в группе не терялись: если на вопрос никто не ответил, "
         "напоминаю о нём, и ответить можно прямо из напоминания.")

REMIND_OPTIONS = [0.25, 0.5, 1, 2, 3, 6, 12, 24]
REMIND_VALUES = {f"{h:g}": float(h) for h in [0, *REMIND_OPTIONS]}
QUIET_OPTIONS = ["off", "22-8", "23-9", "0-8", "21-9", "23-10"]
WINDOW_OPTIONS = [10, 30, 60, 0]
DIGEST_HOURS = [8, 9, 10, 12, 18, 20]
DAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
DAYS_FULL = ["понедельник", "вторник", "среду", "четверг", "пятницу", "субботу", "воскресенье"]
# Целые часы от UTC−12 до UTC+14 и распространённые «нецелые» пояса (Индия, Иран, Непал…).
TZ_OFFSETS = sorted([h * 60 for h in range(-12, 15)] + [210, 270, 330, 345, 390, 570, 630])
PAUSE_OPTIONS = {"1h": "на 1 час", "3h": "на 3 часа", "morning": "до утра", "1d": "на сутки", "7d": "на неделю"}

PRESETS = {
    "study": ("🎓 Учебная группа", "напоминать через 2 ч, ночью 22–8 молчать, итоги по понедельникам",
              {"remind_hours": 2, "quiet": "22-8", "window_min": 30, "digest": 1}),
    "work": ("💼 Работа или поддержка", "через 1 ч, вне рабочего времени 20–9 молчать, ответ — в течение 10 мин",
             {"remind_hours": 1, "quiet": "20-9", "window_min": 10, "digest": 1}),
    "community": ("🏘 Соседи, сообщество", "через 3 ч, ночью 23–9 молчать, итоги по понедельникам",
                  {"remind_hours": 3, "quiet": "23-9", "window_min": 30, "digest": 1}),
    "friends": ("👨‍👩‍👧 Друзья, семья", "через 6 ч, ночью 23–10 молчать, без итогов недели",
                {"remind_hours": 6, "quiet": "23-10", "window_min": 60, "digest": 0}),
}


# ---------- форматирование ----------

def fmt_tz(offset_min: int) -> str:
    sign = "+" if offset_min >= 0 else "−"
    h, m = divmod(abs(offset_min), 60)
    return f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


def fmt_quiet(quiet) -> str:
    return "выкл" if quiet is None else f"{quiet[0]}:00–{quiet[1]}:00"


def fmt_window(minutes: int) -> str:
    return "только реплай" if not minutes else f"реплай или сообщение в течение {minutes} мин"


def fmt_digest(s: ChatSettings, short: bool = False) -> str:
    if not s.digest:
        return "выкл"
    if short:
        return f"{DAYS[s.digest_day]} {s.digest_hour}:00"
    return f"в {DAYS_FULL[s.digest_day]} в {s.digest_hour}:00"


def mark(selected: bool, label: str) -> str:
    return f"✅ {label}" if selected else label


def back(chat_id: int, to: str = "c") -> list:
    return [Btn("« Назад", callback_data=f"m:{to}:{chat_id}")]


def settings_link(bot_username: str, chat_id: int) -> str:
    return f"https://t.me/{bot_username}?start=cfg_{chat_id}"


def parse_delay(text: str) -> float | None:
    """'45 мин' → 0.75, '2 ч' → 2, '1,5' → 1.5 ч, '90' → 90 мин. Вне 5 мин…48 ч — None."""
    m = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*([a-zа-яё.]*)\s*", text.lower())
    if not m:
        return None
    value, unit = float(m.group(1).replace(",", ".")), m.group(2).rstrip(".")
    if unit.startswith(("м", "m")):
        hours = value / 60
    elif unit.startswith(("ч", "h")):
        hours = value
    elif unit:
        return None
    else:
        hours = value if value <= 12 else value / 60   # «2» — часы, «45» — минуты
    return hours if 5 / 60 <= hours <= MAX_REMIND_AGE_HOURS else None


def pause_until(s: ChatSettings, code: str, now):
    if code == "morning":
        local = s.local(now)
        target = local.replace(hour=s.quiet[1] if s.quiet else 9, minute=0, second=0, microsecond=0)
        if target <= local:
            target += timedelta(days=1)
        return target
    return now + {"1h": timedelta(hours=1), "3h": timedelta(hours=3),
                  "1d": timedelta(days=1), "7d": timedelta(days=7)}[code]


# ---------- экраны ----------

def main_menu(s: ChatSettings, header: str = "") -> tuple[str, InlineKeyboardMarkup]:
    now = now_utc()
    c = s.chat_id
    status = ""
    if s.paused(now):
        status = f"\n⏸ <b>На паузе до {s.local(s.paused_until):%d.%m %H:%M}</b>"
    elif not s.remind_hours:
        status = "\n🔕 <b>Напоминания выключены</b>"
    text = (header + f"⚙️ <b>{esc(s.title)}</b>\n"
            f"🕐 Время группы: {s.local(now):%H:%M} ({fmt_tz(s.tz_offset)}){status}\n\n"
            f"⏰ Напоминать о вопросе без ответа: <b>{'через ' if s.remind_hours else ''}"
            f"{fmt_hours(s.remind_hours)}</b>\n"
            f"🌙 Не беспокоить: <b>{fmt_quiet(s.quiet)}</b>\n"
            f"💬 Ответом считается: <b>{fmt_window(s.window_min)}</b>\n"
            f"📊 Итоги недели: <b>{fmt_digest(s)}</b>")
    pause = (Btn("▶️ Снять паузу", callback_data=f"m:pr:{c}") if s.paused(now)
             else Btn("⏸ Пауза", callback_data=f"m:p:{c}"))
    kb = [
        [Btn(f"⏰ {fmt_hours(s.remind_hours)}", callback_data=f"m:r:{c}"),
         Btn(f"🌙 {fmt_quiet(s.quiet)}", callback_data=f"m:q:{c}")],
        [Btn("💬 Что считать ответом", callback_data=f"m:w:{c}"),
         Btn(f"🕐 {fmt_tz(s.tz_offset)}", callback_data=f"m:t:{c}")],
        [Btn(f"📊 Итоги: {fmt_digest(s, short=True)}", callback_data=f"m:d:{c}"), pause],
        [Btn("❓ Висящие вопросы", callback_data=f"m:o:{c}"),
         Btn("📈 Статистика", callback_data=f"m:s:{c}")],
        [Btn("👁 Пример напоминания", callback_data=f"m:e:{c}"),
         Btn("⚡ Быстрая настройка", callback_data=f"m:wz:{c}")],
        [Btn("♻️ Сбросить", callback_data=f"m:x:{c}"), Btn("« Мои группы", callback_data="m:list")],
    ]
    return text, InlineKeyboardMarkup(kb)


def wizard_menu(s: ChatSettings) -> tuple[str, InlineKeyboardMarkup]:
    lines = "\n".join(f"{title} — {desc}" for title, desc, _ in PRESETS.values())
    text = (f"⚡ <b>Быстрая настройка: {esc(s.title)}</b>\n\n"
            f"Шаг 1 из 2. Что это за чат? Я подберу настройки, потом любую можно поменять.\n\n{lines}")
    kb = [[Btn(title, callback_data=f"m:pre:{s.chat_id}:{key}")] for key, (title, _, _) in PRESETS.items()]
    kb.append([Btn("🛠 Настрою сам", callback_data=f"m:man:{s.chat_id}")])
    return text, InlineKeyboardMarkup(kb)


def remind_menu(s: ChatSettings) -> tuple[str, InlineKeyboardMarkup]:
    c = s.chat_id
    btns = [Btn(mark(h == s.remind_hours, fmt_hours(h)), callback_data=f"m:rs:{c}:{h:g}") for h in REMIND_OPTIONS]
    custom = bool(s.remind_hours) and s.remind_hours not in REMIND_OPTIONS
    kb = [btns[:4], btns[4:],
          [Btn(mark(custom, "✏️ Своё" + (f": {fmt_hours(s.remind_hours)}" if custom else "")),
               callback_data=f"m:ri:{c}"),
           Btn(mark(not s.remind_hours, "🔕 Не напоминать"), callback_data=f"m:rs:{c}:0")],
          back(c)]
    return ("⏰ Через сколько напоминать о вопросе, на который никто не ответил?\n\n"
            "Короче — вопросы не успевают потеряться, длиннее — меньше сообщений от бота.",
            InlineKeyboardMarkup(kb))


def quiet_menu(s: ChatSettings) -> tuple[str, InlineKeyboardMarkup]:
    c = s.chat_id
    btns = [Btn(mark(parse_quiet(o) == s.quiet, fmt_quiet(parse_quiet(o))), callback_data=f"m:qs:{c}:{o}")
            for o in QUIET_OPTIONS]
    custom = s.quiet is not None and s.quiet not in [parse_quiet(o) for o in QUIET_OPTIONS]
    kb = [btns[:3], btns[3:],
          [Btn(mark(custom, "✏️ Свои часы" + (f": {fmt_quiet(s.quiet)}" if custom else "")),
               callback_data=f"m:qa:{c}")],
          back(c)]
    return (f"🌙 Когда не присылать напоминания? Время группы: {fmt_tz(s.tz_offset)}.\n\n"
            "Вопросы, заданные ночью, я напомню утром.", InlineKeyboardMarkup(kb))


def hour_grid(prefix: str, skip: int | None = None) -> list:
    hours = [h for h in range(24) if h != skip]
    btns = [Btn(f"{h}:00", callback_data=f"{prefix}:{h}") for h in hours]
    return [btns[i:i + 6] for i in range(0, len(btns), 6)]


def tz_menu(s: ChatSettings, wizard: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    now = now_utc()
    suffix = ":w" if wizard else ""
    btns = []
    for off in TZ_OFFSETS:
        local = now + timedelta(minutes=off)
        btns.append(Btn(mark(off == s.tz_offset, f"{local:%H:%M}"),
                        callback_data=f"m:ts:{s.chat_id}:{off}{suffix}"))
    kb = [btns[i:i + 4] for i in range(0, len(btns), 4)]
    if not wizard:
        kb.append(back(s.chat_id))
    step = "Шаг 2 из 2. " if wizard else ""
    return (f"🕐 {step}Сколько сейчас времени у участников группы?\n\n"
            "Нажмите кнопку с вашим текущим временем — по нему я буду считать тихие часы "
            f"и время итогов недели. Сейчас выбрано: {fmt_tz(s.tz_offset)}.", InlineKeyboardMarkup(kb))


def window_menu(s: ChatSettings) -> tuple[str, InlineKeyboardMarkup]:
    c = s.chat_id
    kb = [[Btn(mark(w == s.window_min, fmt_window(w)[0].upper() + fmt_window(w)[1:]),
               callback_data=f"m:ws:{c}:{w}")] for w in WINDOW_OPTIONS]
    kb.append(back(c))
    return ("💬 Когда считать, что на вопрос ответили?\n\n"
            "• <b>Реплай или сообщение в течение N минут</b> — для живых чатов, "
            "где отвечают просто следующим сообщением.\n"
            "• <b>Только реплай</b> — строже: ответом считается только «Ответить» на вопрос. "
            "Для больших чатов, где обсуждают много всего одновременно.",
            InlineKeyboardMarkup(kb))


def digest_menu(s: ChatSettings) -> tuple[str, InlineKeyboardMarkup]:
    c = s.chat_id
    kb = [[Btn("🟢 Присылать" if s.digest else "⚪️ Не присылать", callback_data=f"m:dt:{c}")]]
    if s.digest:
        kb.append([Btn(mark(d == s.digest_day, name), callback_data=f"m:dd:{c}:{d}")
                   for d, name in enumerate(DAYS)])
        kb.append([Btn(mark(h == s.digest_hour, f"{h}:00"), callback_data=f"m:dh:{c}:{h}") for h in DIGEST_HOURS])
    kb.append(back(c))
    return ("📊 Итоги недели: сколько было вопросов, какая доля получила ответ и кто чаще всех помогал.\n\n"
            f"Сейчас: <b>{fmt_digest(s)}</b> (время группы).", InlineKeyboardMarkup(kb))


def pause_menu(s: ChatSettings) -> tuple[str, InlineKeyboardMarkup]:
    c = s.chat_id
    btns = [Btn(label, callback_data=f"m:ps:{c}:{code}") for code, label in PAUSE_OPTIONS.items()]
    return ("⏸ На сколько поставить напоминания на паузу? Вопросы я продолжу замечать, "
            "а после паузы напомню о тех, что ещё актуальны.",
            InlineKeyboardMarkup([btns[:3], btns[3:], back(c)]))


def reset_menu(s: ChatSettings) -> tuple[str, InlineKeyboardMarkup]:
    return ("♻️ Вернуть стандартные настройки для этой группы? Висящие вопросы и статистика сохранятся.",
            InlineKeyboardMarkup([[Btn("Да, сбросить", callback_data=f"m:xy:{s.chat_id}"),
                                   Btn("Отмена", callback_data=f"m:c:{s.chat_id}")]]))


def await_delay_screen(s: ChatSettings) -> tuple[str, InlineKeyboardMarkup]:
    return ("✏️ Напишите в ответ, через сколько напоминать.\n\n"
            "Например: <code>45 мин</code>, <code>2 ч</code>, <code>1,5 ч</code>. "
            "Можно от 5 минут до 48 часов.",
            InlineKeyboardMarkup([[Btn("Отмена", callback_data=f"m:r:{s.chat_id}")]]))


# ---------- список групп и вход ----------

async def admin_chats(context, user_id: int) -> list:
    store: Store = context.bot_data["store"]
    return [s for s in store.active_chats() if await is_admin(context.bot, s.chat_id, user_id)]


def add_to_group_button(bot_username: str) -> list:
    return [Btn("➕ Добавить в группу", url=f"https://t.me/{bot_username}?startgroup=true")]


def chat_icon(s: ChatSettings) -> str:
    if s.paused(now_utc()):
        return "⏸"
    return "🔔" if s.remind_hours else "🔕"


async def groups_list(context, user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    chats = await admin_chats(context, user_id)
    add = add_to_group_button(context.bot.username)
    if not chats:
        return (INTRO + "\n\nПока нет групп, где вы админ и где есть я. Добавьте меня в группу:",
                InlineKeyboardMarkup([add]))
    kb = [[Btn(f"{chat_icon(s)} {s.title}", callback_data=f"m:c:{s.chat_id}")] for s in chats] + [add]
    return "Выберите группу для настройки:", InlineKeyboardMarkup(kb)


def entry_screen(s: ChatSettings) -> tuple[str, InlineKeyboardMarkup]:
    """Первый раз — быстрая настройка, дальше — главное меню."""
    return main_menu(s) if s.configured else wizard_menu(s)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/start и /settings в личке, в том числе по ссылке ?start=cfg_<chat_id>."""
    user = update.effective_user
    store: Store = context.bot_data["store"]
    context.user_data.pop("await", None)
    arg = context.args[0] if context.args else ""
    if arg.startswith("cfg_") and arg[4:].lstrip("-").isdigit():
        chat_id = int(arg[4:])
        s = store.settings(chat_id)
        if s and await is_admin(context.bot, chat_id, user.id):
            text, kb = entry_screen(s)
            await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
            return
        await update.effective_message.reply_text("Настраивать бота могут только админы этой группы.")
        return
    chats = await admin_chats(context, user.id)
    if len(chats) == 1:                       # одна группа — сразу в её настройки
        text, kb = entry_screen(chats[0])
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return
    text, kb = await groups_list(context, user.id)
    await update.effective_message.reply_text(text, reply_markup=kb)


async def on_private_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Текст в личке: ответ на «✏️ Своё значение»."""
    m = update.effective_message
    pending = context.user_data.get("await")
    if not pending:
        await m.reply_text("Чтобы настроить бота, нажмите /settings.")
        return
    store: Store = context.bot_data["store"]
    chat_id = pending["chat"]
    if not await is_admin(context.bot, chat_id, m.from_user.id):
        context.user_data.pop("await", None)
        await m.reply_text("Настраивать бота могут только админы этой группы.")
        return
    hours = parse_delay(m.text or "")
    if hours is None:
        await m.reply_text("Не понял 🤔 Напишите, например, <code>45 мин</code> или <code>2 ч</code> "
                           "(от 5 минут до 48 часов).", parse_mode=ParseMode.HTML)
        return
    context.user_data.pop("await", None)
    store.set(chat_id, "remind_hours", round(hours, 4))
    store.set(chat_id, "configured", 1)
    text, kb = main_menu(store.settings(chat_id), header=f"✅ Буду напоминать через {fmt_hours(hours)}.\n\n")
    await m.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)


# ---------- кнопки ----------

async def edit(cq, text: str, kb) -> None:
    try:
        await cq.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
    except BadRequest as e:
        if "not modified" not in str(e).lower():   # нажали уже выбранный вариант
            raise


def apply_choice(store: Store, s: ChatSettings, action: str, args: list[str], now) -> str | None:
    """Сохраняет выбор из кнопки. Возвращает экран, на который перейти, или None, если значение негодное.

    Все значения сверяются со списками: callback_data присылает клиент, ему нельзя доверять.
    """
    c = s.chat_id
    v = args[0] if args else None

    def save(**values):
        for key, value in values.items():
            store.set(c, key, value)
        store.set(c, "configured", 1)

    def num(x, allowed=None, below=None):
        if x is None or not x.lstrip("-").isdigit():
            return None
        n = int(x)
        if (allowed is not None and n not in allowed) or (below is not None and not 0 <= n < below):
            return None
        return n

    if action == "rs" and v in REMIND_VALUES:
        save(remind_hours=REMIND_VALUES[v])
    elif action == "qs" and v in QUIET_OPTIONS:
        save(quiet=v)
    elif action == "qe" and len(args) == 2 and None not in (num(args[0], below=24), num(args[1], below=24)) \
            and int(args[0]) != int(args[1]):
        save(quiet=f"{int(args[0])}-{int(args[1])}")
    elif action == "ts" and num(v, TZ_OFFSETS) is not None:
        save(tz_offset=int(v))
        return "done" if args[1:] == ["w"] else "c"
    elif action == "ws" and num(v, WINDOW_OPTIONS) is not None:
        save(window_min=int(v))
    elif action == "dt":
        save(digest=int(not s.digest))
        return "d"
    elif action == "dd" and num(v, below=7) is not None:
        save(digest=1, digest_day=int(v))
        return "d"
    elif action == "dh" and num(v, DIGEST_HOURS) is not None:
        save(digest=1, digest_hour=int(v))
        return "d"
    elif action == "ps" and v in PAUSE_OPTIONS:
        save(paused_until=pause_until(s, v, now))
    elif action == "pr":
        save(paused_until=None)
    elif action == "pre" and v in PRESETS:
        save(**PRESETS[v][2])
        return "twz"
    elif action == "man":
        save()
    elif action == "xy":
        store.reset(c)
    else:
        return None
    return "c"


CHOICES = {"rs", "qs", "qe", "ts", "ws", "dt", "dd", "dh", "ps", "pr", "pre", "man", "xy"}
TOASTS = {"xy": "Настройки сброшены", "ps": "Пауза включена", "pr": "Пауза снята"}


async def on_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cq = update.callback_query
    store: Store = context.bot_data["store"]
    parts = cq.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    context.user_data.pop("await", None)       # любое нажатие отменяет ввод своего значения

    if action == "list":
        text, kb = await groups_list(context, cq.from_user.id)
        await cq.edit_message_text(text, reply_markup=kb)
        await cq.answer()
        return
    if action == "noop":
        await cq.answer("Это пример — в группе кнопки будут работать 🙂")
        return

    if len(parts) < 3 or not parts[2].lstrip("-").isdigit():
        await cq.answer()
        return
    chat_id = int(parts[2])
    s = store.settings(chat_id)
    if s is None or not await is_admin(context.bot, chat_id, cq.from_user.id):
        await cq.answer("Настраивать бота могут только админы этой группы.", show_alert=True)
        return

    now = now_utc()
    toast = None
    screen = action
    if action in CHOICES:
        screen = apply_choice(store, s, action, parts[3:], now)
        if screen is None:
            await cq.answer()
            return
        toast = TOASTS.get(action, "Сохранено ✓")
        s = store.settings(chat_id)

    if screen == "c":
        text, kb = main_menu(s)
    elif screen == "done":
        text, kb = main_menu(s, header="✅ <b>Готово!</b> Вот что получилось — любой пункт можно поменять.\n\n")
    elif screen == "wz":
        text, kb = wizard_menu(s)
    elif screen == "twz":
        text, kb = tz_menu(s, wizard=True)
    elif screen == "r":
        text, kb = remind_menu(s)
    elif screen == "ri":
        context.user_data["await"] = {"kind": "remind", "chat": chat_id}
        text, kb = await_delay_screen(s)
    elif screen == "q":
        text, kb = quiet_menu(s)
    elif screen == "qa":
        text = "🌙 Со скольки не беспокоить?"
        kb = InlineKeyboardMarkup(hour_grid(f"m:qb:{chat_id}") + [back(chat_id, "q")])
    elif screen == "qb" and len(parts) > 3 and parts[3].isdigit() and int(parts[3]) < 24:
        start = int(parts[3])
        text = f"🌙 Не беспокоить с {start}:00 и до скольки?"
        kb = InlineKeyboardMarkup(hour_grid(f"m:qe:{chat_id}:{start}", skip=start) + [back(chat_id, "qa")])
    elif screen == "t":
        text, kb = tz_menu(s)
    elif screen == "w":
        text, kb = window_menu(s)
    elif screen == "d":
        text, kb = digest_menu(s)
    elif screen == "p":
        text, kb = pause_menu(s)
    elif screen == "x":
        text, kb = reset_menu(s)
    elif screen == "e":
        await send_preview(context.bot, cq.message.chat_id, s)
        await cq.answer()
        return
    elif screen in ("o", "s"):
        days = 7 if screen == "s" else LOOKBACK_DAYS
        q = chat_questions(store, chat_id, now - timedelta(days=days))
        if screen == "o":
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

    await edit(cq, text, kb)
    await cq.answer(toast)


async def send_preview(bot, dm_chat_id: int, s: ChatSettings) -> None:
    """Пример напоминания в личку (кнопки неактивны), затем меню снова внизу."""
    sample = single_reminder_html("Аня", "Кто-нибудь знает, где купить билеты на матч в субботу?",
                                  fmt_hours(s.remind_hours or 3))
    noop = InlineKeyboardMarkup([[Btn(b.text, callback_data="m:noop") for b in row]
                                 for row in reminder_keyboard([(0, 1)], single=True).inline_keyboard])
    await bot.send_message(dm_chat_id, "👁 Так будет выглядеть напоминание в группе (реплаем на сам вопрос):")
    await bot.send_message(dm_chat_id, sample, parse_mode=ParseMode.HTML, reply_markup=noop)
    text, kb = main_menu(s)
    await bot.send_message(dm_chat_id, text, parse_mode=ParseMode.HTML, reply_markup=kb)
