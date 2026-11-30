"""F7: сравнение словаря авторов — baseline и TF-IDF.

Все функции принимают таблицу из nlp.add_lemmas и имя колонки
с токенами: "lemmas" (с именами) или "lemmas_no_names" (без имён).
Так один и тот же расчёт легко сделать для обоих вариантов данных.

1. Baseline (заглушка, точка отсчёта).
   Берём топ-N частых слов автора A и автора B и смотрим, сколько
   у них общих. Мера — коэффициент Жаккара:
       |общие| / |все слова из обоих топов|
   0 — топы не пересекаются, 1 — совпадают полностью.
   Метод грубый (не учитывает, НАСКОЛЬКО часто слово), но простой и
   понятный — любые более умные методы должны его обгонять.

2. TF-IDF.
   Каждый автор = один «документ» (все его сообщения вместе).
     tf  — доля слова среди всех слов автора;
     idf — насколько слово редкое среди авторов:
           ln((1 + N) / (1 + df)) + 1, где N — число авторов,
           df — у скольких авторов слово встречается.
   Слова, которые есть у всех, получают минимальный вес, а слова,
   характерные только для одного автора, поднимаются вверх.
   Ограничение: при двух авторах idf принимает всего два значения
   («у обоих» / «только у одного»), так что TF-IDF в основном отделяет
   «личные» слова от общих.
   Близость авторов — косинус между их TF-IDF-векторами (0…1).
"""

import math
from collections import Counter
from itertools import combinations

import pandas as pd


def author_counters(df: pd.DataFrame, column: str, min_words: int = 1) -> dict[str, Counter]:
    """Счётчик слов для каждого автора: {автор: Counter(слово → сколько раз)}.

    Args:
        min_words: авторов, у которых слов меньше, не берём. В групповых чатах
            много людей с 2–3 сообщениями — их «топ-50» состоит из случайных
            слов и только шумит в сравнении.
    """
    counters: dict[str, Counter] = {}
    for author, tokens in zip(df["author"], df[column]):
        counters.setdefault(author, Counter()).update(tokens)
    # Авторов без слов (например, только стикеры) тоже отсекает этот фильтр.
    return {a: c for a, c in counters.items() if c and sum(c.values()) >= min_words}


def top_lemmas(df: pd.DataFrame, column: str, n: int | None = 20) -> pd.DataFrame:
    """Топ-n лемм по всему чату: word / count. n=None — все слова."""
    total = Counter()
    for tokens in df[column]:
        total.update(tokens)
    return pd.DataFrame(total.most_common(n), columns=["word", "count"])


def baseline_overlap(df: pd.DataFrame, column: str, n: int = 50, min_words: int = 1) -> pd.DataFrame:
    """Baseline: пересечение топ-n слов для каждой пары авторов.

    Returns:
        Таблица author_a, author_b, jaccard, common, common_words —
        по строке на пару, от самых похожих к наименее похожим.
    """
    tops = {a: {w for w, _ in c.most_common(n)} for a, c in author_counters(df, column, min_words).items()}
    rows = []
    for a, b in combinations(sorted(tops), 2):
        common = tops[a] & tops[b]
        union = tops[a] | tops[b]
        rows.append({
            "author_a": a,
            "author_b": b,
            "jaccard": round(len(common) / len(union), 3) if union else 0.0,
            "common": len(common),
            "common_words": ", ".join(sorted(common)),
        })
    result = pd.DataFrame(rows, columns=["author_a", "author_b", "jaccard", "common", "common_words"])
    return result.sort_values("jaccard", ascending=False).reset_index(drop=True)


def tfidf_vectors(df: pd.DataFrame, column: str, min_words: int = 1) -> dict[str, dict[str, float]]:
    """TF-IDF-вектор каждого автора: {автор: {слово: вес}}."""
    counters = author_counters(df, column, min_words)
    n_docs = len(counters)
    # df_word — у скольких авторов встречается слово.
    doc_freq = Counter()
    for c in counters.values():
        doc_freq.update(c.keys())

    vectors = {}
    for author, c in counters.items():
        total = sum(c.values())
        vectors[author] = {
            w: (cnt / total) * (math.log((1 + n_docs) / (1 + doc_freq[w])) + 1)
            for w, cnt in c.items()
        }
    return vectors


def tfidf_top(df: pd.DataFrame, column: str, n: int = 20, min_words: int = 1) -> pd.DataFrame:
    """Топ-n характерных слов каждого автора по TF-IDF.

    Returns:
        Таблица author, word, tfidf, count.
    """
    counters = author_counters(df, column, min_words)
    rows = []
    for author, vec in tfidf_vectors(df, column, min_words).items():
        # Сортируем по весу, при равенстве — по алфавиту (чтобы результат был стабильным).
        best = sorted(vec.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
        rows += [{"author": author, "word": w, "tfidf": round(v, 5), "count": counters[author][w]}
                 for w, v in best]
    return pd.DataFrame(rows, columns=["author", "word", "tfidf", "count"])


def cosine(u: dict[str, float], v: dict[str, float]) -> float:
    """Косинусная близость двух разреженных векторов-словарей."""
    dot = sum(val * v.get(w, 0.0) for w, val in u.items())
    norm = math.sqrt(sum(x * x for x in u.values())) * math.sqrt(sum(x * x for x in v.values()))
    return dot / norm if norm else 0.0


def tfidf_similarity(df: pd.DataFrame, column: str, min_words: int = 1) -> pd.DataFrame:
    """Косинусная близость TF-IDF-векторов для каждой пары авторов."""
    vectors = tfidf_vectors(df, column, min_words)
    rows = [{"author_a": a, "author_b": b, "cosine": round(cosine(vectors[a], vectors[b]), 3)}
            for a, b in combinations(sorted(vectors), 2)]
    result = pd.DataFrame(rows, columns=["author_a", "author_b", "cosine"])
    return result.sort_values("cosine", ascending=False).reset_index(drop=True)
