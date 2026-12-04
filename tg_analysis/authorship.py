"""F11: определение автора сообщения по стилю.

Задача: по тексту сообщения угадать, кто его написал. Это проверка того,
насколько различается «манера письма» участников.

Модель: TF-IDF по словам (1–2-граммы) + TF-IDF по буквенным n-граммам
(2–5 символов, ловят опечатки, «ахах» vs «хаха», любимые окончания)
→ логистическая регрессия.

Чтобы понять, хороша ли модель, её сравниваем с двумя baseline:
  1. majority — всегда отвечать «самый активный автор». Ниже этого
     опускаться нельзя: модель, которая хуже, бесполезна.
  2. overlap — исходный baseline проекта: у каждого автора берём топ-N
     частых лемм (из обучающей части), сообщение отдаём тому, с чьим топом
     у него больше общих слов.

Метрики:
  accuracy — доля угаданных сообщений;
  macro F1 — среднее качество по авторам; не даёт «спрятаться» за самого
             активного автора (majority получает высокую accuracy, но низкий F1).
"""

from collections import Counter

import numpy as np
import pandas as pd

from tg_analysis.stats import WORD_RE

RANDOM_STATE = 42


def prepare(df: pd.DataFrame, min_messages: int = 30, max_authors: int = 10,
            min_words: int = 2) -> pd.DataFrame:
    """Отбирает сообщения для обучения.

    - только свои сообщения (без пересланных);
    - не короче min_words слов: «ок» и «да» пишут все одинаково;
    - авторы, у которых таких сообщений не меньше min_messages;
    - не больше max_authors самых активных авторов.
    """
    own = df[~df["is_forwarded"]]
    n_words = own["text"].str.lower().str.count(WORD_RE.pattern)
    own = own[n_words >= min_words]
    counts = own["author"].value_counts()
    keep = counts[counts >= min_messages].head(max_authors).index
    return own[own["author"].isin(keep)]


def _build_model():
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline, make_union

    features = make_union(
        TfidfVectorizer(lowercase=True, ngram_range=(1, 2), min_df=2, sublinear_tf=True),
        TfidfVectorizer(lowercase=True, analyzer="char_wb", ngram_range=(2, 5), min_df=2,
                        sublinear_tf=True),
    )
    # class_weight="balanced" — редкие авторы получают больший вес,
    # иначе модель почти всегда отвечала бы «самый активный».
    return make_pipeline(features, LogisticRegression(max_iter=2000, class_weight="balanced"))


def overlap_predict(train_tokens, train_authors, test_tokens, top_n: int = 50) -> list[str]:
    """Baseline overlap: автор, с чьим топом частых слов больше пересечение."""
    counters: dict[str, Counter] = {}
    for tokens, author in zip(train_tokens, train_authors):
        counters.setdefault(author, Counter()).update(tokens)
    tops = {a: {w for w, _ in c.most_common(top_n)} for a, c in counters.items()}
    majority = Counter(train_authors).most_common(1)[0][0]
    preds = []
    for tokens in test_tokens:
        words = set(tokens)
        scores = {a: len(words & top) for a, top in tops.items()}
        best = max(scores.values())
        # Нет ни одного общего слова (или ничья) → отвечаем как majority.
        winners = [a for a, s in scores.items() if s == best]
        preds.append(majority if best == 0 or majority in winners else winners[0])
    return preds


def evaluate(df: pd.DataFrame, tokens_column: str | None = "lemmas", test_size: float = 0.2,
             top_n: int = 50, **prepare_kwargs) -> dict | None:
    """Обучает модель и сравнивает её с baseline на отложенной выборке.

    Args:
        df: таблица сообщений; если в ней есть tokens_column (леммы из nlp.add_lemmas),
            baseline overlap использует её, иначе — слова из текста.
        test_size: доля сообщений каждого автора, отложенная для проверки.

    Returns:
        None, если для обучения меньше двух авторов. Иначе словарь:
        model, authors, n_train, n_test, scores (таблица метрик),
        report (метрики по авторам), confusion (матрица ошибок, доли по строкам).
    """
    from sklearn.metrics import accuracy_score, classification_report, confusion_matrix, f1_score
    from sklearn.model_selection import train_test_split

    data = prepare(df, **prepare_kwargs)
    authors = data["author"].value_counts().index.tolist()
    if len(authors) < 2:
        return None

    if tokens_column and tokens_column in data:
        tokens = data[tokens_column]
    else:
        tokens = data["text"].str.lower().str.findall(WORD_RE.pattern)

    # stratify — в обучении и проверке одинаковые доли авторов.
    idx_train, idx_test = train_test_split(data.index, test_size=test_size,
                                           stratify=data["author"], random_state=RANDOM_STATE)
    y_train, y_test = data.loc[idx_train, "author"], data.loc[idx_test, "author"]

    model = _build_model().fit(data.loc[idx_train, "text"], y_train)
    pred_model = model.predict(data.loc[idx_test, "text"])
    pred_majority = [y_train.value_counts().index[0]] * len(y_test)
    pred_overlap = overlap_predict(tokens[idx_train], y_train, tokens[idx_test], top_n)

    def row(name, pred):
        return {"method": name,
                "accuracy": round(accuracy_score(y_test, pred), 3),
                "macro_f1": round(f1_score(y_test, pred, average="macro", zero_division=0), 3)}

    scores = pd.DataFrame([
        row("Модель (TF-IDF + логрегрессия)", pred_model),
        row(f"Baseline: пересечение топ-{top_n} слов", pred_overlap),
        row("Baseline: всегда самый активный", pred_majority),
    ])
    report = pd.DataFrame(classification_report(y_test, pred_model, labels=authors,
                                                output_dict=True, zero_division=0)).T
    report = report.loc[authors, ["precision", "recall", "f1-score", "support"]].round(3)
    cm = confusion_matrix(y_test, pred_model, labels=authors).astype(float)
    cm = cm / np.maximum(cm.sum(axis=1, keepdims=True), 1)
    confusion = pd.DataFrame(cm.round(3), index=authors, columns=authors)

    return {"model": model, "authors": authors, "n_train": len(idx_train), "n_test": len(idx_test),
            "scores": scores, "report": report.rename_axis("author").reset_index(),
            "confusion": confusion}


def predict_author(model, text: str) -> pd.DataFrame:
    """Вероятности авторства для произвольного текста: author / probability."""
    probs = model.predict_proba([text])[0]
    result = pd.DataFrame({"author": model.classes_, "probability": probs.round(3)})
    return result.sort_values("probability", ascending=False, ignore_index=True)
