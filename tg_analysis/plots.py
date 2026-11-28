"""Графики по результатам stats.py.

Каждая функция получает уже посчитанную таблицу и путь,
рисует один график и сохраняет его в PNG.
"""

from pathlib import Path

import matplotlib

# Бэкенд "Agg" рисует сразу в файл, без открытия окна.
# Нужно вызвать ДО импорта pyplot, иначе на некоторых системах
# скрипт попытается открыть окно и упадёт (например, на сервере).
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402  (импорт после use — так задумано)
import pandas as pd


def plot_hours(hours: pd.DataFrame, path: str | Path) -> None:
    """Столбчатая диаграмма активности по часам.

    Args:
        hours: результат stats.hourly_activity (колонки hour, messages).
        path: куда сохранить PNG.
    """
    # fig — вся картинка, ax — область с осями, на которой рисуем.
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.bar(hours["hour"], hours["messages"], color="#4C72B0")
    ax.set_xticks(range(24))  # подпись под каждым часом 0..23
    ax.set_xlabel("Час суток")
    ax.set_ylabel("Сообщений")
    ax.set_title("Активность по часам")
    # Убираем верхнюю и правую рамку — график выглядит чище.
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()  # чтобы подписи не обрезались по краям
    fig.savefig(path, dpi=120)
    # Закрываем фигуру, иначе при многих графиках копится память.
    plt.close(fig)


def plot_words(words: pd.DataFrame, path: str | Path) -> None:
    """Горизонтальная диаграмма топа слов.

    Горизонтальная, потому что слова длинные и под вертикальными
    столбиками их подписи налезали бы друг на друга.

    Args:
        words: результат stats.top_words (колонки word, count).
        path: куда сохранить PNG.
    """
    # barh рисует первый элемент снизу, поэтому переворачиваем таблицу,
    # чтобы самое частое слово оказалось сверху.
    data = words.iloc[::-1]
    # Высота растёт с числом слов, но не меньше 3 дюймов.
    fig, ax = plt.subplots(figsize=(8, max(3, 0.35 * len(data))))
    ax.barh(data["word"], data["count"], color="#4C72B0")
    ax.set_xlabel("Сколько раз встречается")
    ax.set_title(f"Топ-{len(words)} слов")
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)
