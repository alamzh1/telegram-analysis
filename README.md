# Анализ переписок Telegram

> Подробная инструкция о том, что из чего состоит: [docs/ИНСТРУКЦИЯ.md](docs/ИНСТРУКЦИЯ.md)

Скрипт берёт JSON-экспорт чата Telegram и считает:

- кто пишет чаще (число сообщений, доля, средняя длина);
- в какие часы и дни недели пишут;
- топ-20 слов (без стоп-слов, ссылок и пересланных сообщений);
- топ-10 эмодзи (из текста и стикеров).

## Как получить экспорт

1. Откройте чат в **Telegram Desktop**.
2. ⋮ → **Экспорт истории чата**.
3. Снимите галочки с фото, видео и файлов; формат — **Машиночитаемый JSON**.
4. Положите полученный `result.json` в папку `data/`.

> Папка `data/` добавлена в `.gitignore`: реальные переписки в репозиторий не попадают.
> Время в экспорте — местное время компьютера, на котором его делали.

## Запуск

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python main.py data/result.json --out reports/
```

Результат — CSV-таблицы `authors`, `hours`, `weekdays`, `words`, `emoji` и графики `hours.png`, `words.png` в папке `reports/`.

## Тестовый чат

В `examples/sample_chat.json` лежит синтетический чат из 300 сообщений от трёх выдуманных участников. Его можно пересоздать:

```bash
python scripts/make_sample.py examples/sample_chat.json
python main.py examples/sample_chat.json --out reports/
```

Пример графиков на нём:

![Активность по часам](examples/hours.png)
![Топ слов](examples/words.png)

## Тесты

```bash
pytest
```

## Структура

```
main.py                 точка входа
tg_analysis/load.py     JSON -> DataFrame
tg_analysis/stats.py    подсчёты
tg_analysis/plots.py    графики
stopwords_ru.txt        стоп-слова
scripts/make_sample.py  генератор тестового чата
tests/                  тесты
```

## Дальше

Лемматизация (pymorphy3), тональность сообщений во времени, определение автора по стилю.
