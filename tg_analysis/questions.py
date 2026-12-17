"""F12: вопросы в чате — какие заданы, на какие ответили, какие повисли.

Работает с той же таблицей, что и остальные модули (load.messages_to_frame):
id / date / author / author_id / text / reply_to. Поэтому одна и та же логика
используется и для экспорта, и для живого Telegram-бота (bot.py).

Как решаем, что вопрос «отвечен»:
  1. Явный ответ: другой человек нажал «Ответить» на этом сообщении.
  2. Неявный ответ: в течение window_minutes после вопроса написал другой
     человек (не реплаем на что-то третье и не свой вопрос), и между ними
     не влез чужой вопрос.
     Если автор задал два вопроса подряд — ответ закрывает оба.
Всё остальное — «висящие» вопросы, о них и напоминает бот.

Это эвристика: «ок» в ответ на вопрос засчитается как ответ, а вопрос,
который потерялся в параллельной ветке, — нет. Для группы это нормальный
компромисс: лучше одно лишнее напоминание, чем молча забытый вопрос.
"""

import re

import pandas as pd

DEFAULT_WINDOW_MINUTES = 30

# Фразы-просьбы, которые часто пишут без знака вопроса.
_ASK_PREFIXES = re.compile(
    r"^(не\s+)?подскаж|^кто[- ]?(нибудь|то)?\s+знает|^есть\s+ли\b|^у\s+кого\s+(есть|нибудь)"
    r"|^можно\s+ли\b|^кто\s+может\b|^посоветуйте|^помогите",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://\S+|www\.\S+")
_LETTER = re.compile(r"[a-zа-яё]", re.IGNORECASE)

QUESTION_COLUMNS = ["id", "date", "author", "author_id", "thread", "text",
                    "answered", "answered_at", "answered_by", "wait_min"]


def _empty() -> pd.DataFrame:
    return pd.DataFrame({"id": pd.Series(dtype="int64"), "date": pd.Series(dtype="datetime64[ns, UTC]"),
                         "author": pd.Series(dtype=object), "author_id": pd.Series(dtype=object),
                         "thread": pd.Series(dtype=object), "text": pd.Series(dtype=object), "answered": pd.Series(dtype=bool),
                         "answered_at": pd.Series(dtype="datetime64[ns, UTC]"),
                         "answered_by": pd.Series(dtype=object), "wait_min": pd.Series(dtype=float)})


def is_question(text: str) -> bool:
    """Похоже ли сообщение на настоящий вопрос к чату.

    Отсекаем короткое «а?», «чё??», «?» — это реплики, а не вопросы,
    на которые кто-то обязан ответить.
    """
    if not isinstance(text, str):
        return False
    clean = _URL.sub(" ", text).strip()
    if len(_LETTER.findall(clean)) < 6 or len(clean.split()) < 2:
        return False
    if "?" in clean:
        return True
    return bool(_ASK_PREFIXES.search(clean.lstrip("«\"'(-— ")))


def find_questions(df: pd.DataFrame, window_minutes: int = DEFAULT_WINDOW_MINUTES,
                   closed_ids=frozenset()) -> pd.DataFrame:
    """Находит вопросы и для каждого определяет, ответили ли на него.

    Args:
        df: сообщения, отсортированные по времени. Если есть колонка thread
            (ветка форума), каждая ветка обрабатывается отдельно.
        window_minutes: сколько ждать неявного ответа; 0 — засчитывать только реплаи.
        closed_ids: id вопросов, закрытых вручную (кнопкой «уже решено»):
            они считаются отвеченными, answered_by = None.

    Returns:
        Таблица с колонками QUESTION_COLUMNS, по одной строке на вопрос.
    """
    if df.empty:
        return _empty()
    if "thread" in df.columns:
        parts = [_find_in_thread(g, window_minutes, closed_ids)
                 for _, g in df.groupby("thread", dropna=False, sort=False)]
        result = pd.concat(parts, ignore_index=True)
        return result.sort_values("date", kind="stable").reset_index(drop=True)
    return _find_in_thread(df, window_minutes, closed_ids)


def _person(author_id, author):
    """Кто написал: по id, если он есть (две «Саши» — разные люди), иначе по имени."""
    return author_id if pd.notna(author_id) else author


def _find_in_thread(df: pd.DataFrame, window_minutes: int, closed_ids) -> pd.DataFrame:
    window = pd.Timedelta(minutes=window_minutes)
    is_fwd = df["is_forwarded"] if "is_forwarded" in df.columns else pd.Series(False, index=df.index)
    asks_all = df["text"].map(is_question) & ~is_fwd.astype(bool)
    threads = df["thread"] if "thread" in df.columns else pd.Series(None, index=df.index, dtype=object)

    questions: dict = {}   # id -> строка результата
    pending: list = []     # id вопросов, ждущих неявного ответа (по порядку)

    def answer(qid, row):
        q = questions[qid]
        if q["answered"]:
            return
        q.update(answered=True, answered_at=row.date, answered_by=row.author,
                 wait_min=round((row.date - q["date"]).total_seconds() / 60, 1))

    for row, asks, thread in zip(df.itertuples(index=False), asks_all, threads):
        who = _person(row.author_id, row.author)
        # Явный ответ реплаем.
        target = row.reply_to
        has_target = pd.notna(target) and target in questions
        if has_target and questions[target]["who"] != who:
            answer(target, row)

        # Неявный ответ: сообщение без реплая на что-то другое и не новый вопрос
        # (встречный вопрос без реплая обычно про своё, а не ответ).
        pending = [q for q in pending if row.date - questions[q]["date"] <= window] if window_minutes > 0 else []
        if pending and not asks and (pd.isna(target) or has_target):
            asker = questions[pending[-1]]["who"]
            if asker != who:
                for q in pending:
                    if questions[q]["who"] == asker:
                        answer(q, row)
                pending = []

        if asks:
            questions[row.id] = {
                "id": row.id, "date": row.date, "author": row.author, "author_id": row.author_id,
                "thread": thread, "text": row.text, "who": who,
                "answered": False, "answered_at": pd.NaT, "answered_by": None, "wait_min": None,
            }
            # Чужой вопрос сбивает очередь: старые вопросы теперь ждут только явного ответа.
            pending = [q for q in pending if questions[q]["who"] == who] + [row.id]

    for qid in closed_ids:
        if qid in questions and not questions[qid]["answered"]:
            questions[qid]["answered"] = True

    if not questions:
        return _empty()
    result = pd.DataFrame(list(questions.values()), columns=QUESTION_COLUMNS)
    result["answered"] = result["answered"].astype(bool)
    result["wait_min"] = pd.to_numeric(result["wait_min"])
    return result


def open_questions(questions: pd.DataFrame, now, min_age_hours: float = 0,
                   max_age_hours: float | None = None) -> pd.DataFrame:
    """Неотвеченные вопросы, которым от min_age_hours до max_age_hours часов."""
    q = questions[~questions["answered"].astype(bool)]
    if q.empty:
        return q
    age = pd.Timestamp(now) - q["date"]
    mask = age >= pd.Timedelta(hours=min_age_hours)
    if max_age_hours is not None:
        mask &= age <= pd.Timedelta(hours=max_age_hours)
    return q[mask]


def question_summary(questions: pd.DataFrame) -> dict:
    """Сводка: сколько вопросов, какая доля отвечена, медианное ожидание ответа."""
    total = len(questions)
    answered = int(questions["answered"].sum()) if total else 0
    waits = questions["wait_min"].dropna()
    return {
        "total": total,
        "answered": answered,
        "answered_pct": round(answered / total * 100, 1) if total else 0.0,
        "median_wait_min": round(float(waits.median()), 1) if len(waits) else None,
    }


def top_helpers(questions: pd.DataFrame, n: int = 5) -> pd.DataFrame:
    """Кто чаще всех отвечает на чужие вопросы: author / answers / median_wait_min."""
    cols = ["author", "answers", "median_wait_min"]
    done = questions.dropna(subset=["answered_by"])
    if done.empty:
        return pd.DataFrame(columns=cols)
    result = done.groupby("answered_by")["wait_min"].agg(answers="size", median_wait_min="median")
    result = result.round(1).sort_values("answers", ascending=False).head(n)
    return result.rename_axis("author").reset_index()
