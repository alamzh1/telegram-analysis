"""Запуск Telegram-бота «Вопрос без ответа».

    python bot.py

Токен берётся из TELEGRAM_BOT_TOKEN (переменная окружения или строка в .env).
Код бота — в пакете qbot/, логика «вопрос/ответ» — в tg_analysis/questions.py.
Необязательные настройки по умолчанию для новых групп: REMIND_HOURS (3),
QUIET_HOURS (23-9), BOT_DB (data/bot.sqlite). Для каждой группы их можно
поменять в меню бота.
"""

from qbot.app import main

if __name__ == "__main__":
    main()
