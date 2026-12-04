"""F1: загрузка JSON-экспорта Telegram и приведение к DataFrame.

Это первый шаг всего анализа. Задача модуля — превратить «сырой»
и неудобный JSON из Telegram в аккуратную таблицу pandas, где
одна строка = одно сообщение. Все остальные модули (stats, plots)
работают уже только с этой таблицей и про JSON ничего не знают.
"""

import json
from pathlib import Path

import pandas as pd

# Колонки итоговой таблицы. Задаём их явно, чтобы даже пустой чат
# давал DataFrame с правильными колонками (а не совсем пустой).
COLUMNS = ["id", "date", "author", "author_id", "text", "is_forwarded", "media_type",
           "sticker_emoji", "reply_to"]


def flatten_text(text) -> str:
    """Склеивает поле `text` из экспорта в одну обычную строку.

    Особенность формата Telegram: поле `text` бывает двух видов.
      1. Простая строка, если в сообщении нет форматирования:
            "привет"
      2. Список «кусочков», если есть ссылки, жирный шрифт и т. п.:
            ["глянь ", {"type": "link", "text": "https://..."}, " тут"]
         Здесь строки — обычный текст, а словари — отформатированные
         фрагменты, у которых сам текст лежит в ключе "text".

    Функция приводит оба варианта к одной строке, чтобы дальше
    не думать о формате.

    Args:
        text: значение поля `text` из сообщения (str, list или что-то ещё).

    Returns:
        Текст сообщения одной строкой. Для неизвестного типа — "".
    """
    # Вариант 1: уже строка — возвращаем как есть.
    if isinstance(text, str):
        return text

    # Вариант 2: список кусочков — собираем текст из каждого.
    if isinstance(text, list):
        parts = []
        for part in text:
            if isinstance(part, str):
                # обычный кусок текста
                parts.append(part)
            elif isinstance(part, dict):
                # отформатированный кусок: ссылка, жирный, упоминание...
                # .get с "" по умолчанию — на случай, если ключа нет
                parts.append(part.get("text", ""))
        return "".join(parts)

    # Всё остальное (None, число и т. п.) считаем пустым текстом.
    return ""


def messages_to_frame(messages: list[dict]) -> pd.DataFrame:
    """Превращает список сообщений из JSON в DataFrame.

    Что делает:
      - оставляет только обычные сообщения (type == "message");
        служебные (кто-то вступил в чат, сменил название и т. п.)
        имеют type == "service" и выбрасываются;
      - склеивает текст через flatten_text;
      - отмечает пересланные сообщения флагом is_forwarded;
      - переводит дату из строки в настоящий datetime.

    Функция отделена от load_chat специально: её удобно тестировать,
    передавая список словарей прямо в коде, без создания файлов.

    Args:
        messages: список словарей из поля "messages" экспорта.

    Returns:
        DataFrame с колонками из COLUMNS.
    """
    rows = []
    for msg in messages:
        # Пропускаем служебные сообщения — их писал не человек.
        if msg.get("type") != "message":
            continue

        rows.append(
            {
                "id": msg.get("id"),
                "date": msg.get("date"),
                # Имя может отсутствовать (например, удалённый аккаунт),
                # тогда берём id, а если нет и его — "unknown".
                "author": msg.get("from") or msg.get("from_id") or "unknown",
                "author_id": msg.get("from_id"),
                "text": flatten_text(msg.get("text", "")),
                # Ключ forwarded_from есть только у пересланных сообщений,
                # поэтому достаточно проверить его наличие.
                "is_forwarded": "forwarded_from" in msg,
                # Для стикеров, голосовых, видео — тип медиа, иначе None.
                "media_type": msg.get("media_type"),
                # У стикеров Telegram сохраняет «свой» эмодзи.
                "sticker_emoji": msg.get("sticker_emoji"),
                # id сообщения, на которое это — ответ (кнопка «Ответить»).
                "reply_to": msg.get("reply_to_message_id"),
            }
        )

    df = pd.DataFrame(rows, columns=COLUMNS)
    # Строку "2025-03-01T21:14:05" превращаем в datetime,
    # чтобы потом можно было брать .dt.hour, .dt.day_of_week и т. д.
    df["date"] = pd.to_datetime(df["date"])
    # Int64 (с большой буквы) — целые числа, допускающие пропуски:
    # у большинства сообщений reply_to пустой.
    df["reply_to"] = df["reply_to"].astype("Int64")
    # Сортируем по времени: интервалы между сообщениями считаются по порядку.
    return df.sort_values("date", kind="stable").reset_index(drop=True)


def list_chats(data: dict) -> list[dict]:
    """Возвращает список чатов из любого из двух форматов экспорта.

    Telegram Desktop умеет делать два разных экспорта:
      1. Экспорт ОДНОГО чата (⋮ → «Экспорт истории чата»):
            {"name": ..., "type": ..., "messages": [...]}
      2. Полный экспорт аккаунта (Настройки → «Экспорт данных»):
            {"about": ..., "chats": {"about": ..., "list": [чат, чат, ...]}}
         где каждый чат устроен так же, как в варианте 1.

    Функция приводит оба варианта к списку чатов.
    """
    if "chats" in data:
        return data["chats"].get("list", [])
    return [data]


def pick_chat(chats: list[dict], chat: str | None = None) -> dict:
    """Выбирает один чат из списка.

    Args:
        chats: результат list_chats.
        chat: номер чата в списке (с 1) или его название.
            Если None и чат один — берём его.

    Raises:
        ValueError: чатов несколько, а какой брать — не сказано,
            или чат с таким номером/названием не найден.
            В тексте ошибки перечислены все чаты, чтобы было из чего выбрать.
    """
    if not chats:
        raise ValueError("В файле нет ни одного чата.")

    # Нумерованный список чатов для сообщения об ошибке.
    listing = "\n".join(
        f"  {i}. {c.get('name') or '(без названия)'} — {len(c.get('messages', []))} сообщений"
        for i, c in enumerate(chats, start=1)
    )

    if chat is None:
        if len(chats) == 1:
            return chats[0]
        raise ValueError(f"В файле несколько чатов, укажите нужный через --chat:\n{listing}")

    # Сначала пробуем понять chat как номер...
    if chat.isdigit() and 1 <= int(chat) <= len(chats):
        return chats[int(chat) - 1]
    # ...потом как название (без учёта регистра).
    for c in chats:
        if (c.get("name") or "").lower() == chat.lower():
            return c
    raise ValueError(f"Чат «{chat}» не найден. Есть такие:\n{listing}")


def read_export(source: str | Path | bytes) -> dict:
    """Читает экспорт из файла (путь) или из байтов (загрузка через веб-интерфейс)."""
    if isinstance(source, bytes):
        return json.loads(source.decode("utf-8"))
    # encoding="utf-8" обязателен: в чате кириллица и эмодзи.
    with open(source, encoding="utf-8") as f:
        return json.load(f)


def chat_titles(chats: list[dict]) -> list[str]:
    """Подписи чатов для выпадающего списка: «Название — N сообщений»."""
    return [f"{c.get('name') or '(без названия)'} — {len(c.get('messages', []))} сообщ."
            for c in chats]


def load_chat(path: str | Path, chat: str | None = None) -> pd.DataFrame:
    """Читает файл result.json и возвращает DataFrame сообщений.

    Это «точка входа» модуля: main.py вызывает только её.
    Понимает и экспорт одного чата, и полный экспорт аккаунта.

    Args:
        path: путь к result.json из экспорта Telegram Desktop.
        chat: номер или название чата — нужен, только если в файле их несколько.

    Returns:
        DataFrame сообщений (см. messages_to_frame).
    """
    data = read_export(path)
    selected = pick_chat(list_chats(data), chat)
    # Сами сообщения лежат в ключе "messages"; остальное
    # (название чата, id) для анализа не нужно.
    return messages_to_frame(selected.get("messages", []))
