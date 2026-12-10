"""Общие мелочи: время, ссылки, форматирование, проверка админа."""

import html
from datetime import datetime, timezone

import pandas as pd
from telegram.constants import ChatMemberStatus
from telegram.error import TelegramError

from tg_analysis.questions import question_summary, top_helpers

LOOKBACK_DAYS = 8          # сколько истории хранить (неделя для сводки + запас)
MAX_REMIND_AGE_HOURS = 48  # о совсем старых вопросах уже не напоминаем


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_quiet(spec: str | None) -> tuple[int, int] | None:
    """'23-9' -> (23, 9); пустая строка или 'off' -> None."""
    if not spec or spec.lower() == "off":
        return None
    start, end = spec.split("-")
    return int(start), int(end)


def fmt_quiet(quiet: tuple[int, int] | None) -> str:
    return "нет" if quiet is None else f"{quiet[0]}:00–{quiet[1]}:00"


def is_quiet(hour: int, quiet: tuple[int, int] | None) -> bool:
    if quiet is None:
        return False
    start, end = quiet
    return start <= hour < end if start < end else hour >= start or hour < end


def fmt_hours(h: float) -> str:
    if not h:
        return "выкл"
    return f"{h * 60:.0f} мин" if h < 1 else f"{h:g} ч"


def message_link(chat_id: int, username: str | None, msg_id: int) -> str | None:
    if username:
        return f"https://t.me/{username}/{msg_id}"
    if str(chat_id).startswith("-100"):          # приватная супергруппа
        return f"https://t.me/c/{str(chat_id)[4:]}/{msg_id}"
    return None                                  # в обычных группах ссылок нет


def short(text: str, n: int = 80) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def ago(ts, now) -> str:
    hours = (pd.Timestamp(now) - ts).total_seconds() / 3600
    return f"{hours:.0f} ч" if hours >= 1 else f"{hours * 60:.0f} мин"


def fmt_min(m) -> str:
    if m is None or pd.isna(m):
        return "—"
    return f"{m:.0f} мин" if m < 90 else f"{m / 60:.1f} ч"


def esc(text) -> str:
    return html.escape(str(text))


def question_line(q, settings, now, n: int | None = None) -> str:
    link = message_link(settings.chat_id, settings.username, int(q.id)) if settings else None
    quote = esc(short(q.text))
    quote = f'<a href="{link}">{quote}</a>' if link else f"«{quote}»"
    bullet = f"{n}." if n else "•"
    return f"{bullet} {esc(q.author)}: {quote} — {ago(q.date, now)}"


def stats_text(q: pd.DataFrame, days: int) -> str | None:
    s = question_summary(q)
    if s["total"] == 0:
        return None
    lines = [f"За {days} дн.: вопросов — {s['total']}, с ответом — {s['answered']} ({s['answered_pct']:g}%).",
             f"Обычно ответ приходит через {fmt_min(s['median_wait_min'])}."]
    helpers = top_helpers(q)
    if not helpers.empty:
        lines.append("\nЧаще всех помогают 🙌")
        lines += [f"{n}. {esc(r.author)} — {r.answers} (≈{fmt_min(r.median_wait_min)})"
                  for n, r in enumerate(helpers.itertuples(), 1)]
    return "\n".join(lines)


async def is_admin(bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
    except TelegramError:
        return False
    return member.status in (ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR)
