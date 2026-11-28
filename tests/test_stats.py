from pathlib import Path

import pytest

from tg_analysis.load import load_chat, messages_to_frame
from tg_analysis.stats import (
    author_stats,
    extract_emoji,
    hourly_activity,
    top_emoji,
    top_words,
    weekday_activity,
)

SAMPLE = Path(__file__).resolve().parent.parent / "examples" / "sample_chat.json"


def msg(i, author, text, date="2026-01-05T10:00:00", **extra):
    return {"id": i, "type": "message", "date": date, "from": author, "text": text, **extra}


@pytest.fixture
def small_df():
    return messages_to_frame([
        msg(1, "Аня", "привет проект готов 👍", date="2026-01-05T10:00:00"),  # понедельник
        msg(2, "Аня", "проект проект", date="2026-01-05T22:00:00"),
        msg(3, "Борис", "привет 👨‍👩‍👧", date="2026-01-06T10:30:00"),  # вторник
        msg(4, "Борис", "проект секрет", forwarded_from="Канал"),
        msg(5, "Вика", "", media_type="sticker", sticker_emoji="👍"),
    ])


def test_author_counts_sum_to_total(small_df):
    stats = author_stats(small_df)
    assert stats["messages"].sum() == len(small_df)
    assert stats.iloc[0]["author"] in {"Аня", "Борис"}
    assert stats["share_pct"].sum() == pytest.approx(100, abs=0.2)


def test_hourly_has_24_rows(small_df):
    hours = hourly_activity(small_df)
    assert len(hours) == 24
    assert hours.loc[hours.hour == 10, "messages"].item() == 4
    assert hours.loc[hours.hour == 22, "messages"].item() == 1


def test_weekdays(small_df):
    days = weekday_activity(small_df)
    assert days["weekday"].tolist()[0] == "Пн"
    assert days.loc[days.weekday == "Пн", "messages"].item() == 4
    assert days.loc[days.weekday == "Вт", "messages"].item() == 1


def test_forwarded_not_counted_in_words(small_df):
    words = top_words(small_df, stopwords=set())
    counts = dict(zip(words.word, words["count"]))
    assert counts["проект"] == 3  # 4-е «проект» в пересланном
    assert "секрет" not in counts


def test_links_and_short_words_removed():
    df = messages_to_frame([msg(1, "Аня", "я на https://example.com/article ёлка")])
    words = top_words(df, stopwords=set())
    assert words.word.tolist() == ["елка"]


def test_composite_emoji_counted_once():
    assert extract_emoji("семья 👨‍👩‍👧!") == ["👨‍👩‍👧"]


def test_top_emoji_includes_stickers(small_df):
    em = top_emoji(small_df)
    counts = dict(zip(em.emoji, em["count"]))
    assert counts["👍"] == 2
    assert counts["👨‍👩‍👧"] == 1


def test_sample_chat_totals():
    df = load_chat(SAMPLE)
    assert author_stats(df)["messages"].sum() == len(df) == 300
