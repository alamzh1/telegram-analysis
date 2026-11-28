"""Анализ JSON-экспорта чата Telegram — точка входа.

Этот файл только «склеивает» модули:
  1. читает аргументы командной строки;
  2. загружает чат (load.py);
  3. считает статистику (stats.py);
  4. сохраняет CSV и графики (plots.py);
  5. печатает короткую сводку.

Пример:
    python main.py examples/sample_chat.json --out reports/
"""

import argparse
from pathlib import Path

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
    print(f"\nФайлы сохранены в {out}/")


# Этот блок выполняется, только если файл запущен напрямую
# (python main.py), а не импортирован из другого модуля.
if __name__ == "__main__":
    main()
