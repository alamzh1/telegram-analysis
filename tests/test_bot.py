import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import bot


def fake_message(chat_id, msg_id, minutes_ago, user_id, name, text, reply_to=None):
    user = SimpleNamespace(id=user_id, full_name=name, is_bot=False)
    reply = SimpleNamespace(message_id=reply_to, forum_topic_created=None) if reply_to else None
    return SimpleNamespace(
        chat_id=chat_id, message_id=msg_id, message_thread_id=None, is_topic_message=False,
        date=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago), from_user=user,
        text=text, caption=None, reply_to_message=reply, forward_origin=None,
        chat=SimpleNamespace(title="Тест", username=None))


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs))


def make_context(store, remind_hours=3):
    app = SimpleNamespace(bot_data={"store": store, "remind_hours": remind_hours, "quiet": None})
    return SimpleNamespace(application=app, bot=FakeBot(), bot_data=app.bot_data)


def test_reminder_flow(tmp_path):
    store = bot.Store(tmp_path / "t.sqlite")
    chat = -1001234567890
    for m in [
        fake_message(chat, 1, 300, 1, "Аня", "Кто-нибудь знает, где взять пропуск?"),
        fake_message(chat, 2, 290, 2, "Боря", "в деканате"),               # ответ → не напоминать
        fake_message(chat, 3, 250, 3, "Вика", "У кого есть зарядка для макбука?"),
        fake_message(chat, 4, 60, 1, "Аня", "Где завтра встречаемся?"),     # ещё рано
    ]:
        store.save_message(m)

    ctx = make_context(store)
    asyncio.run(bot.check_all(ctx))
    assert len(ctx.bot.sent) == 1
    _, text, kw = ctx.bot.sent[0]
    assert kw["reply_to_message_id"] == 3 and "4 ч" in text

    # повторно о том же вопросе не напоминаем
    ctx2 = make_context(store)
    asyncio.run(bot.check_all(ctx2))
    assert ctx2.bot.sent == []


def test_closed_and_disabled(tmp_path):
    store = bot.Store(tmp_path / "t.sqlite")
    chat = -100555
    store.save_message(fake_message(chat, 1, 300, 1, "Аня", "Кто идёт на матч в субботу?"))
    store.save_message(fake_message(chat, 2, 280, 2, "Боря", "Где купить билеты на матч?"))
    store.flag(chat, [1], "closed")
    ctx = make_context(store)
    asyncio.run(bot.check_all(ctx))
    assert ctx.bot.sent[0][2]["reply_to_message_id"] == 2

    store.set_remind(chat, 0)
    store.save_message(fake_message(chat, 3, 280, 3, "Вика", "Во сколько начало матча?"))
    ctx = make_context(store)
    asyncio.run(bot.check_all(ctx))
    assert ctx.bot.sent == []


def test_several_questions_in_one_message(tmp_path):
    store = bot.Store(tmp_path / "t.sqlite")
    chat = -1009
    store.save_message(fake_message(chat, 1, 300, 1, "Аня", "Кто идёт на матч в субботу?"))
    store.save_message(fake_message(chat, 2, 280, 2, "Боря", "Где купить билеты на матч?"))
    ctx = make_context(store)
    asyncio.run(bot.check_all(ctx))
    (_, text, kw), = ctx.bot.sent
    assert "https://t.me/c/9/1" in text and "https://t.me/c/9/2" in text
    assert len(kw["reply_markup"].inline_keyboard) == 2


def test_helpers():
    assert bot.is_quiet(23, (23, 9)) and bot.is_quiet(3, (23, 9)) and not bot.is_quiet(12, (23, 9))
    assert bot.is_quiet(14, (13, 15)) and not bot.is_quiet(15, (13, 15))
    assert not bot.is_quiet(3, None)
    assert bot.parse_quiet("off") is None and bot.parse_quiet("22-8") == (22, 8)
    assert bot.message_link(-1001234, None, 5) == "https://t.me/c/1234/5"
    assert bot.message_link(-1001234, "mygroup", 5) == "https://t.me/mygroup/5"
    assert bot.message_link(-555, None, 5) is None
