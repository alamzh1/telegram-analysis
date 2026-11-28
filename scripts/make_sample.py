"""Генерирует синтетический (выдуманный) чат в формате экспорта Telegram.

Зачем: реальные переписки нельзя класть в репозиторий, но проект
должен запускаться и проверяться у любого человека. Этот файл
создаёт чат с той же структурой JSON, что и настоящий экспорт,
и со всеми «неудобными» случаями: стикерами, пересылками,
текстом-списком и служебными сообщениями.

Запуск:
    python scripts/make_sample.py examples/sample_chat.json
"""

import json
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

# Фиксированное зерно генератора случайных чисел: при каждом запуске
# получается один и тот же чат. Поэтому тесты, которые опираются на
# sample_chat.json (например, «ровно 300 сообщений»), всегда проходят.
SEED = 42
N_MESSAGES = 300

# Участники: (имя, id, вес активности, часы, в которые человек обычно пишет).
# Вес 5 / 3 / 2 означает, что Аня пишет примерно в 2,5 раза чаще Вики.
# Разные часы нужны, чтобы на графике активности было что увидеть.
PEOPLE = [
    ("Аня", "user1001", 5, [9, 10, 13, 21, 22, 23]),
    ("Борис", "user1002", 3, [8, 12, 18, 19, 20]),
    ("Вика", "user1003", 2, [11, 14, 15, 16, 22]),
]

# Обычные фразы, из которых случайно собираются сообщения.
PHRASES = [
    "привет, как дела?",
    "всё нормально, работаю над проектом",
    "давай встретимся вечером",
    "я сегодня не успеваю, давай завтра",
    "смотри какой фильм нашла",
    "ахаха это лучшее что я видел",
    "кто идёт в кино в субботу?",
    "проект почти готов, осталось написать отчёт",
    "купи хлеб по дороге домой",
    "погода сегодня отличная",
    "завтра экзамен, надо готовиться",
    "спасибо большое!",
    "окей",
    "ага",
    "хорошо, договорились",
    "не забудь про встречу завтра",
    "отличная идея, давай сделаем",
    "я в метро, буду через полчаса",
]

# 👨‍👩‍👧 — составной эмодзи: проверяем, что он считается одним.
EMOJI = ["😂", "👍", "❤️", "🔥", "😅", "🙏", "👨‍👩‍👧", "🎉"]
STICKER_EMOJI = ["😂", "👍", "🐱", "😎"]
FORWARD_SOURCES = ["Новости науки", "Мемы каждый день"]


def make_message(rng: random.Random, msg_id: int, when: datetime, person: tuple) -> dict:
    """Создаёт одно сообщение в формате экспорта Telegram.

    Тип сообщения выбирается случайно:
      - 8%  — стикер (текст пустой, есть sticker_emoji);
      - 6%  — пересланное сообщение (есть ключ forwarded_from);
      - 8%  — текст-список со ссылкой и жирным шрифтом;
      - 78% — обычная фраза, иногда с эмодзи.

    Args:
        rng: генератор случайных чисел (общий, с фиксированным зерном).
        msg_id: номер сообщения.
        when: время отправки.
        person: кортеж из PEOPLE — автор сообщения.
    """
    name, user_id, _, _ = person  # вес и часы здесь не нужны
    msg = {
        "id": msg_id,
        "type": "message",
        "date": when.strftime("%Y-%m-%dT%H:%M:%S"),
        "date_unixtime": str(int(when.timestamp())),
        "from": name,
        "from_id": user_id,
    }
    kind = rng.random()  # число от 0 до 1, по нему выбираем тип
    if kind < 0.08:
        msg["media_type"] = "sticker"
        msg["sticker_emoji"] = rng.choice(STICKER_EMOJI)
        msg["text"] = ""
    elif kind < 0.14:
        msg["forwarded_from"] = rng.choice(FORWARD_SOURCES)
        msg["text"] = "учёные открыли новую планету рядом с солнцем"
    elif kind < 0.22:
        # Так Telegram хранит текст с форматированием — списком кусочков.
        msg["text"] = [
            "глянь ",
            {"type": "link", "text": "https://example.com/article"},
            " там ",
            {"type": "bold", "text": "очень интересно"},
        ]
    else:
        text = rng.choice(PHRASES)
        if rng.random() < 0.3:  # в 30% обычных сообщений добавляем эмодзи
            text += " " + rng.choice(EMOJI)
        msg["text"] = text
    return msg


def pick_time(rng: random.Random, day: datetime, hours: list[int]) -> datetime:
    """Выбирает случайное время в заданный день, но только в «любимые» часы."""
    return day.replace(hour=rng.choice(hours), minute=rng.randrange(60), second=rng.randrange(60))


def generate() -> dict:
    """Собирает весь чат: служебное сообщение + N_MESSAGES обычных.

    Сначала для каждого сообщения выбирается автор и время (с учётом
    его любимых часов), потом всё сортируется по времени — как в
    настоящем экспорте, где сообщения идут по порядку.
    """
    rng = random.Random(SEED)
    start = datetime(2026, 9, 1)

    # Пары (время, автор) — автор нужен вместе со временем,
    # чтобы часы активности соответствовали именно этому человеку.
    planned = []
    for _ in range(N_MESSAGES):
        person = rng.choices(PEOPLE, weights=[p[2] for p in PEOPLE])[0]
        day = start + timedelta(days=rng.randrange(60))  # любой из 60 дней
        planned.append((pick_time(rng, day, person[3]), person))
    planned.sort(key=lambda item: item[0])  # по времени

    # Первое сообщение — служебное (создание группы). Скрипт анализа
    # должен его отбросить; тест проверяет, что сообщений ровно 300.
    messages = [
        {
            "id": 1,
            "type": "service",
            "date": start.strftime("%Y-%m-%dT%H:%M:%S"),
            "date_unixtime": str(int(start.timestamp())),
            "actor": "Аня",
            "actor_id": "user1001",
            "action": "create_group",
            "title": "Тестовый чат",
            "text": "",
        }
    ]
    for i, (when, person) in enumerate(planned, start=2):
        messages.append(make_message(rng, i, when, person))

    # Верхний уровень файла — такой же, как у настоящего result.json.
    return {"name": "Тестовый чат", "type": "private_group", "id": 1, "messages": messages}


def main() -> None:
    """Сохраняет сгенерированный чат в файл (путь — первый аргумент)."""
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "examples/sample_chat.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    # ensure_ascii=False — чтобы кириллица и эмодзи сохранялись как есть,
    # а не в виде ан...
    with open(out, "w", encoding="utf-8") as f:
        json.dump(generate(), f, ensure_ascii=False, indent=1)
    print(f"Сохранено: {out}")


if __name__ == "__main__":
    main()
