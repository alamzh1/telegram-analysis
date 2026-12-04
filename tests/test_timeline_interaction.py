import pandas as pd
import pytest

from tg_analysis.interaction import conversation_starters, reply_pairs, response_times, split_sessions
from tg_analysis.load import messages_to_frame
from tg_analysis.timeline import activity_over_time, author_share_over_time, busiest_days, weekday_hour


def msg(i, author, date, text="привет", **extra):
    return {"id": i, "type": "message", "date": date, "from": author, "text": text, **extra}


@pytest.fixture
def chat():
    # Разговор 1: Аня начинает, Борис отвечает через 2 мин, Аня — через 1 мин.
    # Пауза 3 часа. Разговор 2: Борис начинает, Аня отвечает кнопкой «Ответить» через 10 мин.
    return messages_to_frame([
        msg(1, "Аня", "2026-01-05T10:00:00"),
        msg(2, "Борис", "2026-01-05T10:02:00"),
        msg(3, "Аня", "2026-01-05T10:03:00"),
        msg(4, "Аня", "2026-01-05T10:04:00"),
        msg(5, "Борис", "2026-01-05T13:04:00"),
        msg(6, "Аня", "2026-01-05T13:14:00", reply_to_message_id=5),
        msg(7, "Аня", "2026-01-20T09:00:00"),  # через две недели
    ])


def test_loader_keeps_id_and_reply(chat):
    assert chat["id"].tolist() == [1, 2, 3, 4, 5, 6, 7]
    assert chat.loc[5, "reply_to"] == 5
    assert pd.isna(chat.loc[0, "reply_to"])


def test_messages_sorted_by_date():
    df = messages_to_frame([msg(2, "Б", "2026-01-02T00:00:00"), msg(1, "А", "2026-01-01T00:00:00")])
    assert df["id"].tolist() == [1, 2]


def test_sessions(chat):
    assert split_sessions(chat, 60)["session"].tolist() == [0, 0, 0, 0, 1, 1, 2]
    # с паузой 4 часа первые два разговора сливаются
    assert split_sessions(chat, 240)["session"].tolist() == [0, 0, 0, 0, 0, 0, 1]


def test_conversation_starters(chat):
    s = conversation_starters(chat, 60).set_index("author")
    assert s.loc["Аня", "started"] == 2 and s.loc["Борис", "started"] == 1
    assert s["share_pct"].sum() == pytest.approx(100, abs=0.2)


def test_response_times(chat):
    r = response_times(chat, 60).set_index("author")
    # Борис ответил один раз за 2 мин; Аня — за 1 и за 10 мин (медиана 5.5)
    assert r.loc["Борис", "replies"] == 1 and r.loc["Борис", "median_min"] == 2.0
    assert r.loc["Аня", "replies"] == 2 and r.loc["Аня", "median_min"] == 5.5


def test_reply_pairs(chat):
    p = reply_pairs(chat, 60).set_index(["from_author", "to_author"])
    assert p.loc[("Аня", "Борис"), "explicit"] == 1
    assert p.loc[("Аня", "Борис"), "implicit"] == 2
    assert p.loc[("Борис", "Аня"), "implicit"] == 1
    assert p.loc[("Борис", "Аня"), "explicit"] == 0


def test_activity_fills_empty_weeks(chat):
    act = activity_over_time(chat, "W")
    weeks = act["period"].unique()
    assert len(weeks) == 3  # неделя с 05.01, пустая с 12.01, с 19.01
    assert act[act.period == weeks[1]]["messages"].sum() == 0
    assert act["messages"].sum() == len(chat)


def test_share_over_time(chat):
    share = author_share_over_time(chat, "W")
    first = share[share.period == share.period.min()].set_index("author")["share_pct"]
    assert first["Аня"] == pytest.approx(66.7) and first["Борис"] == pytest.approx(33.3)


def test_busiest_days_and_heatmap(chat):
    b = busiest_days(chat, 1)
    assert b.iloc[0]["messages"] == 6 and b.iloc[0]["top_author"] == "Аня"
    h = weekday_hour(chat)
    assert h.shape == (7, 24) and h.loc["Пн", 10] == 4 and h.values.sum() == 7
