"""F8: динамика переписки во времени.

Все функции принимают таблицу из load.load_chat и возвращают новую таблицу.
"""

import pandas as pd

from tg_analysis.stats import WEEKDAYS_RU

# Подписи для выбора периода в интерфейсе → код периода pandas.
PERIODS = {"День": "D", "Неделя": "W", "Месяц": "M"}


def activity_over_time(df: pd.DataFrame, freq: str = "W") -> pd.DataFrame:
    """Число сообщений каждого автора за каждый период.

    Args:
        freq: "D" — дни, "W" — недели (с понедельника), "M" — месяцы.

    Returns:
        Длинная таблица period / author / messages. Периоды без сообщений
        автора заполнены нулями — иначе линия на графике «перепрыгивала» бы провалы.
    """
    if df.empty:
        return pd.DataFrame(columns=["period", "author", "messages"])
    # to_period("W") — неделя, в которую попадает дата; start_time — её понедельник.
    period = df["date"].dt.to_period(freq).dt.start_time
    counts = df.groupby([period.rename("period"), "author"]).size().unstack(fill_value=0)
    # Добавляем пустые периоды целиком (например, неделю, когда никто не писал).
    full = pd.period_range(counts.index.min(), counts.index.max(), freq=freq).start_time
    counts = counts.reindex(full, fill_value=0)
    counts.index.name = "period"
    return counts.stack().rename("messages").reset_index()


def author_share_over_time(df: pd.DataFrame, freq: str = "M") -> pd.DataFrame:
    """Доля каждого автора (в %) среди сообщений периода: кто стал писать больше/меньше."""
    act = activity_over_time(df, freq)
    total = act.groupby("period")["messages"].transform("sum")
    act["share_pct"] = (act["messages"] / total.where(total > 0) * 100).round(1).fillna(0)
    return act


def busiest_days(df: pd.DataFrame, n: int = 10) -> pd.DataFrame:
    """Самые активные дни: date / messages / top_author (кто писал больше всех в этот день)."""
    if df.empty:
        return pd.DataFrame(columns=["date", "messages", "top_author"])
    day = df["date"].dt.date.rename("date")
    by_day = df.groupby(day).size().rename("messages")
    top_author = df.groupby([day, "author"]).size().reset_index(name="n") \
        .sort_values("n", ascending=False).drop_duplicates("date").set_index("date")["author"]
    result = pd.DataFrame({"messages": by_day, "top_author": top_author})
    return result.sort_values("messages", ascending=False).head(n).reset_index()


def weekday_hour(df: pd.DataFrame) -> pd.DataFrame:
    """Матрица 7 × 24: строки — дни недели (Пн…Вс), столбцы — часы, значения — сообщения."""
    table = pd.crosstab(df["date"].dt.day_of_week, df["date"].dt.hour)
    table = table.reindex(index=range(7), columns=range(24), fill_value=0)
    table.index = WEEKDAYS_RU
    return table
