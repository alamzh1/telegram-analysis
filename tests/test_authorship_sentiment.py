import random

import pandas as pd
import pytest

pytest.importorskip("sklearn")

from tg_analysis.authorship import evaluate, overlap_predict, predict_author, prepare
from tg_analysis.load import messages_to_frame


def styled_chat(n=60, seed=0):
    """Два автора с явно разным стилем: Аня пишет про кошек со «скобочками», Борис — про футбол капсом."""
    rnd = random.Random(seed)
    anya = ["кошка спит на диване)", "мой котик опять мяукал)", "купила корм кошке)", "котенок играет с мышкой)"]
    boris = ["ФУТБОЛ СЕГОДНЯ ВЕЧЕРОМ!!!", "ГОЛ БЫЛ ШИКАРНЫЙ!!!", "МАТЧ ПЕРЕНЕСЛИ НА ЗАВТРА!!!", "СУДЬЯ ОПЯТЬ ОШИБСЯ!!!"]
    msgs = []
    for i in range(n):
        author, pool = ("Аня", anya) if i % 2 else ("Борис", boris)
        msgs.append({"id": i, "type": "message", "date": f"2026-01-01T10:{i % 60:02d}:00",
                     "from": author, "text": rnd.choice(pool)})
    return messages_to_frame(msgs)


def test_prepare_filters_short_and_rare():
    df = messages_to_frame([
        {"id": 1, "type": "message", "date": "2026-01-01T10:00:00", "from": "А", "text": "ок"},
        {"id": 2, "type": "message", "date": "2026-01-01T10:01:00", "from": "А", "text": "ну давай завтра"},
        {"id": 3, "type": "message", "date": "2026-01-01T10:02:00", "from": "Б", "text": "давай завтра"},
    ])
    assert prepare(df, min_messages=1)["id"].tolist() == [2, 3]
    assert prepare(df, min_messages=2).empty


def test_overlap_baseline():
    preds = overlap_predict([["кот", "дом"], ["мяч"]], ["А", "Б"], [["кот"], ["мяч", "гол"], ["пусто"]])
    assert preds[:2] == ["А", "Б"]


def test_model_beats_baselines_on_distinct_styles():
    res = evaluate(styled_chat(), tokens_column=None, min_messages=10)
    scores = res["scores"].set_index("method")["macro_f1"]
    assert scores.iloc[0] == 1.0
    assert scores.iloc[0] > scores.iloc[2]  # лучше, чем «всегда самый активный»
    assert res["confusion"].shape == (2, 2)
    probs = predict_author(res["model"], "кошка мяукала)")
    assert probs.iloc[0]["author"] == "Аня"


def test_evaluate_needs_two_authors():
    df = styled_chat()
    assert evaluate(df[df.author == "Аня"], tokens_column=None, min_messages=5) is None


def test_sentiment_aggregates_without_model():
    # Агрегаты проверяем на готовых оценках, чтобы тест не зависел от скачивания модели.
    from tg_analysis.sentiment import extreme_messages, sentiment_by_author, sentiment_over_time

    df = pd.DataFrame({
        "date": pd.to_datetime(["2026-01-01", "2026-01-02", "2026-02-01", "2026-02-02"]),
        "author": ["А", "А", "Б", "Б"],
        "text": ["супер", "ужас", "норм", "класс"],
        "sentiment": [0.9, -0.8, 0.0, 0.7],
        "sentiment_label": ["позитив", "негатив", "нейтрально", "позитив"],
    })
    by = sentiment_by_author(df).set_index("author")
    assert by.loc["А", "positive_pct"] == 50.0 and by.loc["А", "negative_pct"] == 50.0
    assert by.loc["Б", "mean"] == 0.35
    assert len(sentiment_over_time(df, "M")) == 2
    assert extreme_messages(df, 1, positive=False).iloc[0]["text"] == "ужас"


def _model_cached() -> bool:
    try:
        from huggingface_hub import try_to_load_from_cache

        from tg_analysis.sentiment import MODEL_NAME
        return isinstance(try_to_load_from_cache(MODEL_NAME, "config.json"), str)
    except ImportError:
        return False


@pytest.mark.skipif(not _model_cached(), reason="модель тональности не скачана (нужен интернет)")
def test_sentiment_model_on_obvious_messages():
    from tg_analysis.sentiment import add_sentiment

    df = messages_to_frame([
        {"id": 1, "type": "message", "date": "2026-01-01T10:00:00", "from": "А", "text": "обожаю тебя, спасибо!"},
        {"id": 2, "type": "message", "date": "2026-01-01T10:01:00", "from": "А", "text": "это ужасно, я в бешенстве"},
        {"id": 3, "type": "message", "date": "2026-01-01T10:02:00", "from": "А", "text": "👍"},
    ])
    out = add_sentiment(df)
    assert out["sentiment_label"].tolist()[:2] == ["позитив", "негатив"]
    assert pd.isna(out.loc[2, "sentiment"])  # без слов — не размечаем
