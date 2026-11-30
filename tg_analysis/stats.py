"""F2–F5: подсчёты по DataFrame из load.py.

Все функции здесь «чистые»: принимают DataFrame и возвращают новый
DataFrame, ничего не читают с диска и ничего не сохраняют.
Плюсы такого подхода:
  - их легко тестировать (подал маленькую таблицу — проверил ответ);
  - их можно вызывать из ноутбука или будущей ML-части;
  - сохранением файлов занимается только main.py.
"""

import re
from collections import Counter
from pathlib import Path

import emoji
import pandas as pd

# Подписи дней недели. В pandas понедельник = 0, воскресенье = 6,
# поэтому индекс в списке совпадает с номером дня.
WEEKDAYS_RU = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]

# Слово = подряд идущие русские или латинские буквы.
# Цифры, знаки препинания и эмодзи в слова не попадают.
# «ё» отдельно не указана, потому что перед поиском мы заменяем её на «е».
WORD_RE = re.compile(r"[а-яa-z]+")

# Ссылки вырезаем целиком до разбиения на слова, иначе из
# "https://example.com/article" получились бы слова "example", "article".
URL_RE = re.compile(r"https?://\S+|www\.\S+")

# Слова короче 3 букв («я», «на», «ок») почти всегда шум.
MIN_WORD_LEN = 3

# Файл со стоп-словами лежит в корне проекта, на уровень выше этого модуля.
# Path(__file__) — путь к stats.py, .parent — папка tg_analysis, ещё .parent — корень.
STOPWORDS_PATH = Path(__file__).resolve().parent.parent / "stopwords_ru.txt"


def load_stopwords(path: str | Path = STOPWORDS_PATH) -> set[str]:
    """Читает стоп-слова из текстового файла (одно слово на строку).

    Стоп-слова — частые служебные слова («и», «что», «это»), которые
    забили бы весь топ и ничего не говорят о переписке.

    Returns:
        Множество слов в нижнем регистре и с «ё» → «е».
        Множество (set), а не список — чтобы проверка `w in stopwords`
        была быстрой.
    """
    with open(path, encoding="utf-8") as f:
        # line.strip() убирает перевод строки; пустые строки пропускаем.
        return {line.strip().lower().replace("ё", "е") for line in f if line.strip()}


def author_stats(df: pd.DataFrame) -> pd.DataFrame:
    """F2: кто пишет чаще.

    Для каждого автора считает:
      - messages   — число сообщений;
      - share_pct  — доля от всех сообщений чата, в процентах;
      - avg_length — средняя длина текста в символах
                     (у стикеров текст пустой, длина 0).

    Returns:
        Таблица, отсортированная по убыванию числа сообщений.
    """
    # groupby разбивает таблицу на группы — по одной на автора.
    grouped = df.groupby("author")
    result = pd.DataFrame(
        {
            # size() — сколько строк (сообщений) в каждой группе
            "messages": grouped.size(),
            # .str.len() — длина каждого текста, .mean() — среднее по автору
            "avg_length": grouped["text"].apply(lambda s: s.str.len().mean()).round(1),
        }
    )
    result["share_pct"] = (result["messages"] / result["messages"].sum() * 100).round(1)
    # Задаём порядок колонок и сортируем; reset_index превращает
    # имя автора из индекса обратно в обычную колонку "author".
    result = result[["messages", "share_pct", "avg_length"]]
    return result.sort_values("messages", ascending=False).reset_index()


def hourly_activity(df: pd.DataFrame) -> pd.DataFrame:
    """F3: сколько сообщений написано в каждый час суток.

    Returns:
        Ровно 24 строки (hour = 0..23). Час, в который никто не писал,
        присутствует с нулём — иначе на графике были бы «дыры».
    """
    # .dt.hour достаёт час из даты, value_counts считает, сколько раз
    # встречается каждый час, reindex добавляет недостающие часы с нулём.
    counts = df["date"].dt.hour.value_counts().reindex(range(24), fill_value=0)
    return counts.rename_axis("hour").reset_index(name="messages")


def weekday_activity(df: pd.DataFrame) -> pd.DataFrame:
    """F3: сколько сообщений написано в каждый день недели.

    Returns:
        7 строк от понедельника до воскресенья (с нулями для пустых дней).
    """
    # day_of_week: 0 = понедельник ... 6 = воскресенье
    counts = df["date"].dt.day_of_week.value_counts().reindex(range(7), fill_value=0)
    return pd.DataFrame({"weekday": WEEKDAYS_RU, "messages": counts.values})


def tokenize(text: str, stopwords: set[str]) -> list[str]:
    """Разбивает текст на «полезные» слова.

    Шаги:
      1. нижний регистр и «ё» → «е» (чтобы «Ёлка» и «елка» совпали);
      2. вырезаем ссылки;
      3. находим слова регулярным выражением WORD_RE;
      4. выкидываем короткие слова и стоп-слова.

    Лемматизации нет: «проект» и «проекта» считаются разными словами.
    Это сознательное упрощение: лемматизированная версия — в nlp.py.
    """
    text = URL_RE.sub(" ", text.lower().replace("ё", "е"))
    return [w for w in WORD_RE.findall(text) if len(w) >= MIN_WORD_LEN and w not in stopwords]


def top_words(df: pd.DataFrame, n: int = 20, stopwords: set[str] | None = None) -> pd.DataFrame:
    """F4: самые частые слова чата.

    Пересланные сообщения не учитываются: их писали не участники чата,
    а авторы каналов, и они исказили бы статистику.

    Args:
        df: таблица сообщений.
        n: сколько слов вернуть.
        stopwords: свои стоп-слова; если None — читаются из stopwords_ru.txt.
            В тестах сюда передают set(), чтобы не зависеть от файла.

    Returns:
        Таблица word / count, от самого частого слова к редкому.
    """
    if stopwords is None:
        stopwords = load_stopwords()

    # Counter — словарь «слово → сколько раз встретилось».
    counter = Counter()
    # ~df["is_forwarded"] — «НЕ пересланные»: тильда инвертирует True/False.
    for text in df.loc[~df["is_forwarded"], "text"]:
        counter.update(tokenize(text, stopwords))
    return pd.DataFrame(counter.most_common(n), columns=["word", "count"])


def extract_emoji(text: str) -> list[str]:
    """Находит все эмодзи в тексте.

    Почему библиотека emoji, а не регулярное выражение: многие эмодзи
    состоят из нескольких символов Unicode. Например, 👨‍👩‍👧 — это
    три человечка, склеенные невидимыми соединителями. Простая регулярка
    посчитала бы их как три отдельных эмодзи, а emoji.emoji_list
    правильно возвращает их одним элементом.
    """
    return [item["emoji"] for item in emoji.emoji_list(text)]


def top_emoji(df: pd.DataFrame, n: int = 10) -> pd.DataFrame:
    """F5: самые частые эмодзи.

    Источники:
      - текст всех сообщений;
      - эмодзи, привязанный к стикеру (поле sticker_emoji).

    Returns:
        Таблица emoji / count, от самого частого к редкому.
    """
    counter = Counter()
    for text in df["text"]:
        counter.update(extract_emoji(text))
    # dropna() — берём только строки, где стикер действительно есть.
    for sticker in df["sticker_emoji"].dropna():
        counter.update(extract_emoji(sticker))
    return pd.DataFrame(counter.most_common(n), columns=["emoji", "count"])
