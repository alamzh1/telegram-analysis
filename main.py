"""Анализ JSON-экспорта чата Telegram — точка входа.

Этот файл только «склеивает» модули:
  1. читает аргументы командной строки;
  2. загружает чат (load.py);
  3. считает статистику (stats.py);
  4. сохраняет CSV и графики (plots.py);
  5. (если не указан --no-nlp) лемматизирует текст (nlp.py) и сравнивает
     словарь авторов (compare.py) — в двух вариантах: с именами
     собственными и без них;
  6. печатает короткую сводку.

Пример:
    python main.py examples/sample_chat.json --out reports/
"""

import argparse
from pathlib import Path

from tg_analysis.compare import baseline_overlap, tfidf_similarity, tfidf_top, top_lemmas
from tg_analysis.load import load_chat
from tg_analysis.plots import plot_hours, plot_words
from tg_analysis.stats import author_stats, hourly_activity, top_emoji, top_words, weekday_activity


def parse_args() -> argparse.Namespace:
    """Разбирает аргументы командной строки.

    Аргументы:
        path   — обязательный: путь к result.json;
        --out  — необязательный: папка для результатов (по умолчанию reports).

    `python main.py --help` покажет эту справку.
    """
    parser = argparse.ArgumentParser(description="Статистика по экспорту чата Telegram")
    parser.add_argument("path", help="путь к result.json")
    parser.add_argument("--out", default="reports", help="папка для CSV и PNG (по умолчанию reports/)")
    parser.add_argument("--chat", default=None,
                        help="номер или название чата, если в файле их несколько (полный экспорт аккаунта)")
    parser.add_argument("--no-nlp", action="store_true",
                        help="не делать лемматизацию, baseline и TF-IDF (быстрее, без Natasha)")
    parser.add_argument("--top-n", type=int, default=50,
                        help="сколько частых слов автора брать для baseline (по умолчанию 50)")
    parser.add_argument("--min-words", type=int, default=30,
                        help="не сравнивать авторов, у которых меньше стольких слов (по умолчанию 30)")
    return parser.parse_args()


def main() -> None:
    """Запускает весь анализ от чтения файла до сохранения отчётов."""
    args = parse_args()
    out = Path(args.out)
    # Создаём папку для отчётов; exist_ok=True — не ругаться, если уже есть.
    out.mkdir(parents=True, exist_ok=True)

    # --- 1. Загрузка ---
    try:
        df = load_chat(args.path, args.chat)
    except ValueError as err:
        # Понятное сообщение вместо длинного traceback.
        print(err)
        return
    if df.empty:
        print("В файле нет сообщений.")
        return

    # --- 2. Подсчёты ---
    authors = author_stats(df)
    hours = hourly_activity(df)
    weekdays = weekday_activity(df)
    words = top_words(df)
    emojis = top_emoji(df)

    # --- 3. Сохранение ---
    # Список пар (имя файла, таблица) — чтобы не писать to_csv пять раз.
    for name, table in [("authors", authors), ("hours", hours), ("weekdays", weekdays),
                        ("words", words), ("emoji", emojis)]:
        table.to_csv(out / f"{name}.csv", index=False, encoding="utf-8")
    plot_hours(hours, out / "hours.png")
    plot_words(words, out / "words.png")

    # --- 4. Сводка в консоль ---
    # idxmax — номер строки с максимумом, по нему берём сам час.
    busiest = hours.loc[hours["messages"].idxmax(), "hour"]
    print(f"Сообщений: {len(df)}, период: {df['date'].min():%d.%m.%Y} – {df['date'].max():%d.%m.%Y}")
    print("\nКто пишет чаще:")
    print(authors.to_string(index=False))
    print(f"\nСамый активный час: {busiest}:00")
    print("Топ-5 слов:", ", ".join(words["word"].head(5)))
    print("Топ-5 эмодзи:", " ".join(emojis["emoji"].head(5)))

    if not args.no_nlp:
        run_nlp(df, out / "nlp", args.top_n, args.min_words)
    print(f"\nФайлы сохранены в {out}/")


# Два варианта данных: подпапка в reports/nlp и колонка с токенами.
VARIANTS = [("with_names", "lemmas"), ("no_names", "lemmas_no_names")]


def run_nlp(df, out: Path, top_n: int, min_words: int) -> None:
    """Лемматизация + baseline + TF-IDF, каждый расчёт — для обоих вариантов.

    Результат:
        nlp/tokens.csv           — каждое сообщение: леммы с именами, без имён, найденные имена;
        nlp/names.csv            — какие имена собственные нашлись и сколько раз;
        nlp/<вариант>/words.csv, words.png — топ лемм;
        nlp/<вариант>/baseline.csv   — пересечение топ-N слов пар авторов (Жаккар);
        nlp/<вариант>/tfidf.csv      — характерные слова каждого автора;
        nlp/<вариант>/similarity.csv — косинусная близость авторов по TF-IDF.
    """
    # Импорт здесь, а не наверху: без --no-nlp Natasha не нужна вовсе.
    from tg_analysis.nlp import add_lemmas

    print("\nЛемматизация (Natasha + pymorphy3)...")
    df = add_lemmas(df)
    out.mkdir(parents=True, exist_ok=True)

    # Сохраняем сами данные в обоих видах — пробелом-разделителем, чтобы CSV читался глазами.
    tokens = df[["date", "author", "text"]].copy()
    for col in ("lemmas", "lemmas_no_names", "names"):
        tokens[col] = df[col].str.join(" ")
    tokens.to_csv(out / "tokens.csv", index=False, encoding="utf-8")

    names = top_lemmas(df, "names", n=None)
    names.to_csv(out / "names.csv", index=False, encoding="utf-8")

    for variant, column in VARIANTS:
        folder = out / variant
        folder.mkdir(exist_ok=True)
        words = top_lemmas(df, column)
        baseline = baseline_overlap(df, column, n=top_n, min_words=min_words)
        tfidf = tfidf_top(df, column, min_words=min_words)
        similarity = tfidf_similarity(df, column, min_words=min_words)
        for name, table in [("words", words), ("baseline", baseline),
                            ("tfidf", tfidf), ("similarity", similarity)]:
            table.to_csv(folder / f"{name}.csv", index=False, encoding="utf-8")
        if not words.empty:
            plot_words(words, folder / "words.png")

        print(f"\n[{variant}] топ-5 лемм: {', '.join(words['word'].head(5))}")
        for row in baseline.head(3).itertuples():
            cos = similarity.loc[(similarity.author_a == row.author_a)
                                 & (similarity.author_b == row.author_b), "cosine"].item()
            print(f"  {row.author_a} ↔ {row.author_b}: baseline Жаккар={row.jaccard} "
                  f"({row.common} общих из топ-{top_n}), TF-IDF косинус={cos}")
        # В консоль — только 5 самых активных авторов; все остальные есть в tfidf.csv.
        for author in df["author"].value_counts().index[:5]:
            best = tfidf.loc[tfidf.author == author, "word"].head(5)
            if not best.empty:
                print(f"  {author} — характерные: {', '.join(best)}")
    print(f"\nИмён собственных найдено: {names['count'].sum()}, топ: "
          f"{', '.join(names['word'].head(8))}")


# Этот блок выполняется, только если файл запущен напрямую
# (python main.py), а не импортирован из другого модуля.
if __name__ == "__main__":
    main()
