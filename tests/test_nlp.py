import pytest

pytest.importorskip("natasha")
pytest.importorskip("pymorphy3")

from tg_analysis.load import messages_to_frame
from tg_analysis.nlp import add_lemmas, analyze_text, participant_names


def test_lemmas_join_word_forms():
    res = analyze_text("проекты проекта проект", stopwords=set())
    assert res["lemmas"] == ["проект"] * 3


def test_names_found_in_any_case():
    # «маша» строчными NER не видит — должен поймать словарь pymorphy
    res = analyze_text("вчера маша ездила в Москву", stopwords=set())
    assert set(res["names"]) == {"маша", "москва"}
    assert res["lemmas_no_names"] == ["вчера", "ездить"]
    # вариант с именами содержит всё
    assert set(res["lemmas"]) == {"вчера", "маша", "ездить", "москва"}


def test_participant_names_removed():
    names = participant_names(["Гэрэлма Дашиева"])
    res = analyze_text("гэрэлма привет", stopwords=set(), names=names)
    assert res["names"] == ["гэрэлма"]
    assert res["lemmas_no_names"] == ["привет"]


def test_laughter_and_unknown_words_are_not_names():
    res = analyze_text("Ахахах кринж", stopwords=set())
    assert res["names"] == []


def test_patronymic_by_suffix():
    res = analyze_text("баяржапович пришёл", stopwords=set())
    assert res["names"] == ["баяржапович"]


def test_stopwords_checked_on_lemma_and_links_removed():
    res = analyze_text("этого https://example.com/проекты дома", stopwords={"это"})
    assert res["lemmas"] == ["дом"]


def test_add_lemmas_skips_forwarded():
    df = messages_to_frame([
        {"id": 1, "type": "message", "date": "2026-01-01T10:00:00", "from": "Аня", "text": "проекты"},
        {"id": 2, "type": "message", "date": "2026-01-01T10:01:00", "from": "Аня",
         "forwarded_from": "Канал", "text": "новости"},
    ])
    out = add_lemmas(df, stopwords=set())
    assert out["lemmas"].tolist() == [["проект"], []]
    assert out["lemmas_no_names"].tolist() == [["проект"], []]


def test_ner_ignored_for_first_word_and_common_words():
    res = analyze_text("Окей, Учитель сказал", stopwords=set())
    assert res["names"] == []


def test_ner_catches_unknown_capitalized_place():
    res = analyze_text("летим завтра в Дананг", stopwords=set())
    assert "дананг" in res["names"]
