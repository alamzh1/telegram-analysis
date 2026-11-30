import pandas as pd
import pytest

from tg_analysis.compare import baseline_overlap, cosine, tfidf_similarity, tfidf_top, top_lemmas


@pytest.fixture
def tokens_df():
    # Готовые токены — без Natasha, чтобы тесты сравнения были быстрыми.
    return pd.DataFrame({
        "author": ["A", "A", "B", "B", "C"],
        "lemmas": [["кот", "кот", "дом"], ["маша"], ["кот", "собака"], ["маша"], []],
        "lemmas_no_names": [["кот", "кот", "дом"], [], ["кот", "собака"], [], []],
    })


def test_top_lemmas(tokens_df):
    words = top_lemmas(tokens_df, "lemmas")
    assert words.iloc[0].tolist() == ["кот", 3]
    assert len(top_lemmas(tokens_df, "lemmas", n=None)) == 4


def test_baseline_jaccard_both_variants(tokens_df):
    with_names = baseline_overlap(tokens_df, "lemmas")
    # C без слов в сравнение не попадает — одна пара
    assert len(with_names) == 1
    row = with_names.iloc[0]
    # A: {кот, дом, маша}, B: {кот, собака, маша} → 2 общих из 4
    assert (row.author_a, row.author_b, row.common, row.jaccard) == ("A", "B", 2, 0.5)
    assert row.common_words == "кот, маша"
    # без имён общим остаётся только «кот»: 1 из 3
    assert baseline_overlap(tokens_df, "lemmas_no_names").iloc[0].jaccard == pytest.approx(0.333)


def test_baseline_respects_top_n_and_min_words(tokens_df):
    # топ-1: у A «кот», у B — «кот» или «собака»/«маша» (по 1 разу); как минимум пара есть
    assert len(baseline_overlap(tokens_df, "lemmas", n=1)) == 1
    assert baseline_overlap(tokens_df, "lemmas", min_words=4).empty


def test_tfidf_prefers_unique_words(tokens_df):
    top = tfidf_top(tokens_df, "lemmas_no_names")
    a = top[top.author == "A"]
    # «кот» есть у обоих, но у A он втрое частее «дома»; у B «собака» уникальна и выше «кота»
    b = top[top.author == "B"]
    assert b.iloc[0].word == "собака"
    assert set(a.word) == {"кот", "дом"}


def test_cosine():
    assert cosine({"a": 1.0}, {"a": 2.0}) == pytest.approx(1.0)
    assert cosine({"a": 1.0}, {"b": 1.0}) == 0.0
    assert cosine({}, {"a": 1.0}) == 0.0


def test_similarity_table(tokens_df):
    sim = tfidf_similarity(tokens_df, "lemmas")
    assert sim.columns.tolist() == ["author_a", "author_b", "cosine"]
    assert 0 < sim.iloc[0].cosine < 1
