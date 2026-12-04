"""F9: взаимодействие участников — кто начинает разговор, как быстро отвечают, кто кому пишет.

Ключевое понятие — «разговор» (сессия). Переписку режем на разговоры по паузам:
если между двумя соседними сообщениями прошло больше gap_minutes минут,
со второго сообщения начинается новый разговор.

Сколько ставить gap — вопрос договорённости. 60 минут — разумно для личного
чата; для медленной переписки можно взять несколько часов.
"""

import pandas as pd

DEFAULT_GAP_MINUTES = 60


def split_sessions(df: pd.DataFrame, gap_minutes: int = DEFAULT_GAP_MINUTES) -> pd.DataFrame:
    """Добавляет колонку session — номер разговора (0, 1, 2, …).

    Таблица должна быть отсортирована по времени (load.messages_to_frame так и делает).
    """
    out = df.copy()
    pause = out["date"].diff()
    # Первое сообщение (pause = NaT) тоже начинает разговор.
    new = pause.isna() | (pause > pd.Timedelta(minutes=gap_minutes))
    out["session"] = new.cumsum() - 1
    return out


def conversation_starters(df: pd.DataFrame, gap_minutes: int = DEFAULT_GAP_MINUTES) -> pd.DataFrame:
    """Кто первым пишет после паузы: author / started / share_pct."""
    if df.empty:
        return pd.DataFrame(columns=["author", "started", "share_pct"])
    s = split_sessions(df, gap_minutes)
    firsts = s.drop_duplicates("session")["author"].value_counts()
    result = firsts.rename_axis("author").reset_index(name="started")
    result["share_pct"] = (result["started"] / result["started"].sum() * 100).round(1)
    return result


def response_times(df: pd.DataFrame, gap_minutes: int = DEFAULT_GAP_MINUTES) -> pd.DataFrame:
    """Как быстро каждый отвечает.

    Ответом считается сообщение, перед которым внутри того же разговора
    писал ДРУГОЙ человек. Время ответа — пауза между ними. Паузы длиннее
    gap_minutes сюда не попадают: это уже новый разговор, а не ответ.

    Returns:
        author / replies / median_min / p90_min. Медиана, а не среднее:
        один ответ «через 50 минут» не должен перекрывать сотню мгновенных.
    """
    cols = ["author", "replies", "median_min", "p90_min"]
    if len(df) < 2:
        return pd.DataFrame(columns=cols)
    s = split_sessions(df, gap_minutes)
    prev_author = s["author"].shift()
    is_reply = (s["author"] != prev_author) & (s["session"] == s["session"].shift())
    delay = s["date"].diff().dt.total_seconds() / 60
    replies = pd.DataFrame({"author": s["author"], "delay": delay})[is_reply]
    if replies.empty:
        return pd.DataFrame(columns=cols)
    result = replies.groupby("author")["delay"].agg(
        replies="size",
        median_min="median",
        p90_min=lambda x: x.quantile(0.9),
    ).round(1)
    return result.sort_values("replies", ascending=False).reset_index()


def reply_pairs(df: pd.DataFrame, gap_minutes: int = DEFAULT_GAP_MINUTES) -> pd.DataFrame:
    """Кто кому отвечает: from_author / to_author / explicit / implicit.

    explicit — ответы кнопкой «Ответить» (поле reply_to в экспорте).
        Точные, но в личных чатах ими пользуются редко.
    implicit — смена автора внутри разговора: сообщение B сразу после
        сообщения A считаем ответом B → A. Работает в любом чате, но в
        больших группах путает параллельные ветки обсуждения.
    """
    cols = ["from_author", "to_author", "explicit", "implicit"]
    if df.empty:
        return pd.DataFrame(columns=cols)

    # Явные ответы: по id исходного сообщения находим его автора.
    author_by_id = dict(zip(df["id"], df["author"]))
    has_reply = df["reply_to"].notna()
    explicit = pd.DataFrame({
        "from_author": df.loc[has_reply, "author"],
        "to_author": df.loc[has_reply, "reply_to"].map(author_by_id),
    }).dropna()
    explicit = explicit[explicit.from_author != explicit.to_author]

    # Неявные: смена автора внутри разговора.
    s = split_sessions(df, gap_minutes)
    switch = (s["author"] != s["author"].shift()) & (s["session"] == s["session"].shift())
    implicit = pd.DataFrame({"from_author": s.loc[switch, "author"],
                             "to_author": s["author"].shift()[switch]})

    e = explicit.value_counts().rename("explicit")
    i = implicit.value_counts().rename("implicit")
    result = pd.concat([e, i], axis=1).fillna(0).astype(int)
    if result.empty:
        return pd.DataFrame(columns=cols)
    result.index.names = ["from_author", "to_author"]
    return result.reset_index().sort_values(["explicit", "implicit"], ascending=False, ignore_index=True)
