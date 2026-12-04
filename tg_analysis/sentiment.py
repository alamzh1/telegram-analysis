"""F10: тональность сообщений (позитив / нейтрально / негатив).

Модель — cointegrated/rubert-tiny-sentiment-balanced: маленький (~45 МБ)
BERT для русского, обученный на отзывах и соцсетях. На CPU размечает
тысячи коротких сообщений в секунду.

При первом запуске модель скачивается с huggingface.co в ~/.cache/huggingface
(нужен интернет), дальше работает офлайн. Текст сообщений никуда не отправляется:
модель запускается локально.

Для каждого сообщения получаем три вероятности (neg, neu, pos) и одно число
sentiment = pos − neg в диапазоне от −1 (негатив) до +1 (позитив).
"""

import numpy as np
import pandas as pd

from tg_analysis.stats import WORD_RE

MODEL_NAME = "cointegrated/rubert-tiny-sentiment-balanced"
LABELS_RU = {"negative": "негатив", "neutral": "нейтрально", "positive": "позитив"}

_model: dict = {}


def is_available() -> bool:
    """Установлены ли torch и transformers (они тяжёлые и могут отсутствовать)."""
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except ImportError:
        return False
    return True


def _get_model() -> dict:
    """Лениво загружает модель один раз за процесс."""
    if not _model:
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        _model["tokenizer"] = AutoTokenizer.from_pretrained(MODEL_NAME)
        _model["model"] = AutoModelForSequenceClassification.from_pretrained(MODEL_NAME).eval()
    return _model


def score_texts(texts: list[str], batch_size: int = 64) -> np.ndarray:
    """Вероятности (neg, neu, pos) для каждого текста — массив формы (n, 3)."""
    import torch

    m = _get_model()
    out = []
    with torch.no_grad():
        for i in range(0, len(texts), batch_size):
            batch = m["tokenizer"](texts[i:i + batch_size], padding=True, truncation=True,
                                   max_length=128, return_tensors="pt")
            out.append(m["model"](**batch).logits.softmax(-1).numpy())
    return np.vstack(out) if out else np.empty((0, 3))


def add_sentiment(df: pd.DataFrame, batch_size: int = 64) -> pd.DataFrame:
    """Добавляет колонки neg, neu, pos, sentiment, sentiment_label.

    Размечаются только собственные (не пересланные) сообщения, в которых есть
    хотя бы одно слово. У стикеров, ссылок и пересылок — пропуски (NaN).
    """
    out = df.copy()
    lowered = out["text"].str.lower()
    mask = ~out["is_forwarded"] & lowered.str.contains(WORD_RE.pattern, regex=True)
    probs = score_texts(out.loc[mask, "text"].tolist(), batch_size)
    for j, col in enumerate(["neg", "neu", "pos"]):
        out[col] = np.nan
        out.loc[mask, col] = probs[:, j]
    out["sentiment"] = out["pos"] - out["neg"]
    labels = np.array(["негатив", "нейтрально", "позитив"])
    out["sentiment_label"] = None
    if mask.any():
        out.loc[mask, "sentiment_label"] = labels[probs.argmax(axis=1)]
    return out


def sentiment_by_author(df: pd.DataFrame) -> pd.DataFrame:
    """author / messages / mean / positive_pct / negative_pct — по размеченным сообщениям."""
    scored = df.dropna(subset=["sentiment"])
    g = scored.groupby("author")
    result = pd.DataFrame({
        "messages": g.size(),
        "mean": g["sentiment"].mean().round(3),
        "positive_pct": (g["sentiment_label"].apply(lambda s: (s == "позитив").mean()) * 100).round(1),
        "negative_pct": (g["sentiment_label"].apply(lambda s: (s == "негатив").mean()) * 100).round(1),
    })
    return result.sort_values("messages", ascending=False).reset_index()


def sentiment_over_time(df: pd.DataFrame, freq: str = "M") -> pd.DataFrame:
    """Средняя тональность по периодам: period / author / mean / messages."""
    scored = df.dropna(subset=["sentiment"])
    period = scored["date"].dt.to_period(freq).dt.start_time.rename("period")
    g = scored.groupby([period, "author"])["sentiment"]
    return pd.DataFrame({"mean": g.mean().round(3), "messages": g.size()}).reset_index()


def extreme_messages(df: pd.DataFrame, n: int = 10, positive: bool = True) -> pd.DataFrame:
    """n самых позитивных (или негативных) сообщений: date / author / text / sentiment."""
    scored = df.dropna(subset=["sentiment"])
    picked = scored.nlargest(n, "sentiment") if positive else scored.nsmallest(n, "sentiment")
    return picked[["date", "author", "text", "sentiment"]].reset_index(drop=True)
