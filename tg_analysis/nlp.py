"""F6: лемматизация и поиск имён собственных (Natasha + pymorphy3).

Зачем этот модуль. В stats.top_words слова считаются «как написаны»:
«проект», «проекта» и «проекты» — три разных слова. Здесь каждое слово
приводится к начальной форме (лемме), поэтому все три станут «проект».

Второй вопрос — что делать с именами собственными (Маша, Москва, Яндекс).
Они часто забивают топ слов и сильно влияют на сравнение авторов
(«оба пишут "маша"» — это про общих знакомых, а не про стиль речи).
Но выкидывать их насовсем тоже жалко. Поэтому сохраняем ОБА варианта:

    lemmas           — все леммы, включая имена;
    lemmas_no_names  — те же леммы, но без имён собственных;
    names            — какие имена нашлись (чтобы видеть, что именно вырезали).

Как ищем имена — три источника, потому что ни один не идеален:
  1. NER Natasha (PER/LOC/ORG). Хорошо работает на «книжном» тексте,
     но почти не видит имена, написанные с маленькой буквы («маша»),
     а в чатах так пишут постоянно. На коротких сообщениях даёт ложные
     срабатывания, поэтому ему верим только для незнакомых словарю слов
     с заглавной буквы не в начале сообщения (фамилии, топонимы: «Дананг»).
  2. Граммемы pymorphy3: Name (имя), Surn (фамилия), Patr (отчество),
     Geox (топоним), Orgn (организация), Trad (торговая марка).
     Ловит «маша», «москва» в любом регистре, но иногда ошибается:
     «роза», «лев» тоже помечены как имена.
  3. Имена самих участников чата (поле author).
  4. Окончание отчества (-ович, -евна…) — для отчеств, которых нет в словаре.

Почему pymorphy3, а не MorphVocab из Natasha: MorphVocab внутри использует
pymorphy2, который не запускается на Python 3.11+. pymorphy3 — его
поддерживаемый форк с тем же словарём и тем же API.
"""

import re
from functools import lru_cache

import pandas as pd

from tg_analysis.stats import MIN_WORD_LEN, URL_RE, WORD_RE, load_stopwords

# Граммемы pymorphy, которые означают «имя собственное».
PROPER_GRAMMEMES = {"Name", "Surn", "Patr", "Geox", "Orgn", "Trad"}

# Типы сущностей NER Natasha: персона, место, организация.
NER_TYPES = {"PER", "LOC", "ORG"}

# Смех («ахах», «хахах», «хехе») NER и pymorphy иногда принимают за имя —
# особенно в начале предложения с заглавной буквы. Слово только из этих букв
# именем не считаем (в леммах оно остаётся).
LAUGH_CHARS = set("ахеи")

# Отчества, которых нет в словаре («баяржапович», «доржиевна»), узнаём по окончанию.
PATRONYMIC_RE = re.compile(r"\w{3,}(ович|евич|овна|евна)")

# Модели загружаются один раз при первом вызове (это ~0.3 с и ~30 МБ памяти),
# а не при импорте модуля — чтобы `import tg_analysis.nlp` был мгновенным.
_models: dict = {}


def _get_models() -> dict:
    """Лениво создаёт и кэширует модели Natasha и pymorphy3."""
    if not _models:
        import pymorphy3
        from natasha import NewsEmbedding, NewsNERTagger, Segmenter

        emb = NewsEmbedding()
        _models["segmenter"] = Segmenter()
        _models["ner"] = NewsNERTagger(emb)
        _models["morph"] = pymorphy3.MorphAnalyzer()
    return _models


@lru_cache(maxsize=200_000)
def parse_word(word: str) -> tuple[str, bool, bool]:
    """Лемма слова и признак «имя собственное» по словарю pymorphy3.

    В чате одни и те же слова повторяются тысячи раз, поэтому результат
    кэшируется (lru_cache) — второй раз слово уже не разбирается.

    Args:
        word: слово в нижнем регистре.

    Returns:
        (лемма с «ё» → «е»,
         True если самый вероятный разбор — имя собственное,
         True если слово есть в словаре).
    """
    best = _get_models()["morph"].parse(word)[0]
    # Для слов, которых нет в словаре, pymorphy угадывает лемму по окончанию
    # и в чатах часто промахивается («гэрэлма» → «гэрэлм», «ахахах» → «ахахи»).
    # Поэтому незнакомое слово оставляем как написано.
    lemma = (best.normal_form if best.is_known else word).replace("ё", "е")
    # is_known: слово есть в словаре. Для незнакомых слов («ахах», «кринж»)
    # pymorphy угадывает разбор по окончанию и часто ошибочно ставит Name/Surn.
    is_proper = best.is_known and bool(PROPER_GRAMMEMES & set(best.tag.grammemes))
    return lemma, is_proper, best.is_known


def participant_names(authors) -> set[str]:
    """Леммы имён участников чата: «Аня Петрова» → {"аня", "петров"}.

    Так «ане», «аней» и т. п. тоже будут считаться именем.
    """
    names = set()
    for author in authors:
        for word in WORD_RE.findall(str(author).lower().replace("ё", "е")):
            names.add(word)
            names.add(parse_word(word)[0])  # [0] — лемма
    return names


def ner_spans(text: str) -> list[tuple[int, int]]:
    """Позиции (начало, конец) имён, найденных NER Natasha.

    Если в тексте нет ни одной заглавной буквы, NER почти никогда ничего
    не находит, поэтому такие тексты пропускаем — это заметно ускоряет
    обработку чатов, где пишут строчными.
    """
    if not any(ch.isupper() for ch in text):
        return []
    from natasha import Doc

    models = _get_models()
    doc = Doc(text)
    doc.segment(models["segmenter"])
    doc.tag_ner(models["ner"])
    return [(span.start, span.stop) for span in doc.spans if span.type in NER_TYPES]


def analyze_text(text: str, stopwords: set[str], names: set[str] = frozenset()) -> dict:
    """Разбирает одно сообщение.

    Шаги:
      1. ссылки заменяем пробелами ТОЙ ЖЕ длины — чтобы не сбить позиции,
         которые возвращает NER;
      2. NER находит имена в исходном тексте (регистр важен);
      3. каждое слово → лемма; выкидываем короткие и стоп-слова;
      4. слово считается именем, если его отметил NER, или словарь pymorphy,
         или его лемма — имя участника чата.

    Returns:
        {"lemmas": [...], "lemmas_no_names": [...], "names": [...]}
    """
    text = URL_RE.sub(lambda m: " " * len(m.group()), text)
    spans = ner_spans(text)

    lemmas, no_names, found = [], [], []
    # finditer, а не findall: нужна позиция слова, чтобы сверить её с NER.
    lowered = text.lower().replace("ё", "е")
    for match in WORD_RE.finditer(lowered):
        word = match.group()
        if len(word) < MIN_WORD_LEN or word in stopwords:
            continue
        lemma, is_proper, is_known = parse_word(word)
        if len(lemma) < MIN_WORD_LEN or lemma in stopwords:
            continue
        # На коротких чатовых сообщениях NER часто ошибается, поэтому его
        # «голос» засчитываем, только если:
        #   - слово написано с заглавной (NER иногда растягивает сущность
        #     на соседние слова: «Ахахах кринж» целиком — PER);
        #   - это не первое слово сообщения («Окей», «Вопрос» в начале
        #     NER принимает за имена; настоящие имена там ловят правила 2–3);
        #   - слова нет в словаре как обычного («Учитель», «Солнце»).
        in_ner = (
            text[match.start()].isupper()
            and text[:match.start()].strip() != ""
            and not is_known
            and any(start <= match.start() < stop for start, stop in spans)
        )
        is_laugh = set(word) <= LAUGH_CHARS
        is_patronymic = PATRONYMIC_RE.fullmatch(word) is not None
        is_name = not is_laugh and (in_ner or is_proper or is_patronymic or lemma in names)

        lemmas.append(lemma)
        if is_name:
            found.append(lemma)
        else:
            no_names.append(lemma)
    return {"lemmas": lemmas, "lemmas_no_names": no_names, "names": found}


def add_lemmas(df: pd.DataFrame, stopwords: set[str] | None = None) -> pd.DataFrame:
    """Добавляет к таблице сообщений колонки lemmas, lemmas_no_names, names.

    Пересланные сообщения получают пустые списки: их писали не участники
    чата (та же логика, что в stats.top_words).

    Args:
        df: таблица из load.load_chat.
        stopwords: свои стоп-слова; если None — из stopwords_ru.txt.

    Returns:
        Копия df с тремя новыми колонками (в каждой ячейке — список строк).
    """
    if stopwords is None:
        stopwords = load_stopwords()
    names = participant_names(df["author"].unique())

    results = [
        analyze_text(text, stopwords, names) if not fwd and text else
        {"lemmas": [], "lemmas_no_names": [], "names": []}
        for text, fwd in zip(df["text"], df["is_forwarded"])
    ]
    out = df.copy()
    for col in ("lemmas", "lemmas_no_names", "names"):
        out[col] = [r[col] for r in results]
    return out
