"""Офлайн-тесты бота: Telegram подменён фейковыми объектами."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from telegram import ForceReply
from telegram.constants import ChatMemberStatus

from qbot import reminders, settings
from qbot.common import is_quiet, message_link, parse_quiet
from qbot.store import Store

CHAT = -1001234567890


class FakeUser(SimpleNamespace):
    def mention_html(self):
        return f'<a href="tg://user?id={self.id}">{self.full_name}</a>'


def user(uid, name):
    return FakeUser(id=uid, full_name=name, is_bot=False)


class FakeBot:
    username = "testbot"

    def __init__(self, admins=()):
        self.sent, self.edited, self.deleted = [], [], []
        self.admins = set(admins)
        self._next = 1000

    async def send_message(self, chat_id, text, **kw):
        self._next += 1
        self.sent.append(SimpleNamespace(chat_id=chat_id, text=text, kw=kw, message_id=self._next))
        return self.sent[-1]

    async def edit_message_text(self, text, chat_id=None, message_id=None, **kw):
        self.edited.append(SimpleNamespace(text=text, message_id=message_id, kw=kw))

    async def delete_message(self, chat_id, message_id):
        self.deleted.append(message_id)

    async def copy_message(self, chat_id, from_chat_id, message_id, **kw):
        self.copied = getattr(self, "copied", []) + [(message_id, kw)]
        self._next += 1
        return SimpleNamespace(message_id=self._next)

    async def get_chat_member(self, chat_id, user_id):
        status = ChatMemberStatus.ADMINISTRATOR if user_id in self.admins else ChatMemberStatus.MEMBER
        return SimpleNamespace(status=status)


def msg(msg_id, minutes_ago, who, text, reply_to=None, chat=CHAT, thread=None):
    async def delete():
        msg.deleted.append(msg_id)
    reply = SimpleNamespace(message_id=reply_to, forum_topic_created=None) if reply_to else None
    return SimpleNamespace(
        chat_id=chat, message_id=msg_id, message_thread_id=thread, is_topic_message=thread is not None,
        date=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago), from_user=who,
        text=text, caption=None, reply_to_message=reply, forward_origin=None,
        chat=SimpleNamespace(title="Тест", username=None), delete=delete)


msg.deleted = []

ANYA, BORYA, VIKA = user(1, "Аня"), user(2, "Боря"), user(3, "Вика")


def context(store, bot=None, args=None, user_data=None):
    return SimpleNamespace(bot=bot or FakeBot(), bot_data={"store": store}, args=args or [],
                           user_data={} if user_data is None else user_data)


def run(coro):
    return asyncio.run(coro)


def check(store, bot, hour=12):
    for s in store.active_chats():
        run(reminders.check_chat(bot, store, s, datetime.now(timezone.utc), hour))


def test_reminder_sent_once_with_buttons(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    for m in [msg(1, 300, ANYA, "Кто-нибудь знает, где взять пропуск?"),
              msg(2, 290, BORYA, "в деканате"),                          # ответ → не напоминать
              msg(3, 250, VIKA, "У кого есть зарядка для макбука?"),
              msg(4, 60, ANYA, "Где завтра встречаемся?")]:              # ещё рано
        store.save_message(m)
    bot = FakeBot()
    check(store, bot)
    assert len(bot.sent) == 1
    r = bot.sent[0]
    assert r.kw["reply_to_message_id"] == 3 and "4 ч" in r.text
    buttons = [b.callback_data for b in r.kw["reply_markup"].inline_keyboard[0]]
    assert buttons == ["ans:3", "done:3"]
    check(store, bot)
    assert len(bot.sent) == 1                                             # повторно не напоминаем


def test_quiet_hours_and_disabled(tmp_path):
    store = Store(tmp_path / "t.sqlite", default_quiet="23-9")
    store.save_message(msg(1, 300, ANYA, "Кто идёт на матч в субботу?"))
    bot = FakeBot()
    check(store, bot, hour=2)
    assert bot.sent == []
    store.set(CHAT, "remind_hours", 0)
    check(store, bot, hour=12)
    assert bot.sent == []
    store.set(CHAT, "remind_hours", 3)
    check(store, bot, hour=12)
    assert len(bot.sent) == 1


def test_answer_from_reminder(tmp_path):
    msg.deleted.clear()
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Где купить билеты на матч?"))
    bot = FakeBot()
    check(store, bot)
    reminder_id = bot.sent[0].message_id

    # Вика жмёт «✍️ Ответить» → приглашение с полем ввода только для неё
    answers = []
    cq = SimpleNamespace(data="ans:1", from_user=VIKA, message=SimpleNamespace(chat_id=CHAT),
                         answer=lambda *a, **k: _async(answers.append(a)))
    run(reminders.on_answer_button(SimpleNamespace(callback_query=cq), context(store, bot)))
    prompt = bot.sent[-1]
    assert isinstance(prompt.kw["reply_markup"], ForceReply) and prompt.kw["reply_markup"].selective
    assert "Вика" in prompt.text

    # Вика отвечает реплаем на приглашение
    answer = msg(2, 0, VIKA, "В кассе стадиона, с 10 утра", reply_to=prompt.message_id)
    store.save_message(answer)
    update = SimpleNamespace(effective_message=answer, message=answer)
    assert run(reminders.relay_answer(update, context(store, bot)))

    relay = bot.sent[-1]
    assert relay.kw["reply_to_message_id"] == 1 and "В кассе стадиона" in relay.text
    assert prompt.message_id in bot.deleted and 2 in msg.deleted
    edit = bot.edited[-1]
    assert edit.message_id == reminder_id and "Ответ от Вика" in edit.text
    assert edit.kw["reply_markup"] is None

    # в статистике ответ засчитан Вике
    q = reminders.chat_questions(store, CHAT, datetime.now(timezone.utc) - timedelta(days=1))
    assert q.loc[0, "answered_by"] == "Вика"


def test_reply_directly_to_reminder_counts(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Где купить билеты на матч?"))
    bot = FakeBot()
    check(store, bot)
    answer = msg(2, 0, BORYA, "на сайте клуба", reply_to=bot.sent[0].message_id)
    store.save_message(answer)
    assert run(reminders.relay_answer(SimpleNamespace(effective_message=answer, message=answer),
                                      context(store, bot)))
    assert bot.sent[-1].kw["reply_to_message_id"] == 1


def test_asker_cannot_answer_own_question(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Где купить билеты на матч?"))
    bot = FakeBot()
    check(store, bot)
    answers = []
    cq = SimpleNamespace(data="ans:1", from_user=ANYA, message=SimpleNamespace(chat_id=CHAT),
                         answer=lambda *a, **k: _async(answers.append(a)))
    run(reminders.on_answer_button(SimpleNamespace(callback_query=cq), context(store, bot)))
    assert len(bot.sent) == 1 and "ваш вопрос" in answers[0][0]


def test_reminder_updates_when_answered_normally(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Кто идёт на матч в субботу?"))
    store.save_message(msg(2, 280, BORYA, "Где купить билеты на матч?"))
    bot = FakeBot()
    check(store, bot)
    assert len(bot.sent[0].kw["reply_markup"].inline_keyboard) == 2
    # Вика ответила Боре обычным реплаем на его вопрос
    store.save_message(msg(3, 1, VIKA, "на сайте", reply_to=2))
    check(store, bot)
    edit = bot.edited[-1]
    assert "№2 — ответ от Вика" in edit.text
    rows = edit.kw["reply_markup"].inline_keyboard
    assert len(rows) == 1 and rows[0][0].callback_data == "ans:1"


def test_done_button_only_author_or_admin(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Где купить билеты на матч?"))
    bot = FakeBot(admins={99})
    check(store, bot)
    answers = []

    def press(who):
        cq = SimpleNamespace(data="done:1", from_user=who, message=SimpleNamespace(chat_id=CHAT),
                             answer=lambda *a, **k: _async(answers.append(a)))
        run(reminders.on_done_button(SimpleNamespace(callback_query=cq), context(store, bot)))

    press(BORYA)
    assert 1 not in store.flagged(CHAT, "closed")
    press(ANYA)
    assert 1 in store.flagged(CHAT, "closed") and "Решено" in bot.edited[-1].text


def test_settings_menu(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.register_chat(CHAT, "Футбол", None)
    bot = FakeBot(admins={1})
    edits = []

    def press(data, who=ANYA):
        async def edit(text, **kw):
            edits.append((text, kw))
        cq = SimpleNamespace(data=data, from_user=who, edit_message_text=edit,
                             answer=lambda *a, **k: _async(None))
        run(settings.on_menu(SimpleNamespace(callback_query=cq), context(store, bot)))

    press(f"m:c:{CHAT}")
    assert "Футбол" in edits[-1][0] and "3 ч" in edits[-1][0]
    press(f"m:rs:{CHAT}:1")
    press(f"m:qs:{CHAT}:off")
    press(f"m:dt:{CHAT}")
    s = store.settings(CHAT)
    assert (s.remind_hours, s.quiet, s.digest) == (1, None, False)

    n = len(edits)
    press(f"m:rs:{CHAT}:6", who=BORYA)                                    # не админ
    assert len(edits) == n and store.settings(CHAT).remind_hours == 1


def test_old_database_is_migrated(tmp_path):
    import sqlite3
    db = sqlite3.connect(tmp_path / "old.sqlite")
    db.execute("CREATE TABLE chats (chat_id INTEGER PRIMARY KEY, title TEXT, username TEXT, remind_hours REAL)")
    db.execute("INSERT INTO chats VALUES (?, 'Старая', NULL, NULL)", (CHAT,))
    db.commit()
    store = Store(tmp_path / "old.sqlite")
    s = store.active_chats()[0]
    assert s.title == "Старая" and s.remind_hours == 3 and s.digest


def test_helpers():
    assert is_quiet(23, (23, 9)) and is_quiet(3, (23, 9)) and not is_quiet(12, (23, 9))
    assert is_quiet(14, (13, 15)) and not is_quiet(15, (13, 15))
    assert not is_quiet(3, None)
    assert parse_quiet("off") is None and parse_quiet("22-8") == (22, 8)
    assert message_link(-1001234, None, 5) == "https://t.me/c/1234/5"
    assert message_link(-1001234, "mygroup", 5) == "https://t.me/mygroup/5"
    assert message_link(-555, None, 5) is None


def test_rate_limit_between_reminders(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Кто идёт на матч в субботу?"))
    bot = FakeBot()
    check(store, bot)
    store.save_message(msg(2, 200, BORYA, "Где купить билеты на матч?"))
    check(store, bot)                                   # прошло меньше часа — молчим
    assert len(bot.sent) == 1
    store.set(CHAT, "last_reminder", datetime.now(timezone.utc) - timedelta(hours=2))
    check(store, bot)
    assert len(bot.sent) == 2 and bot.sent[1].kw["reply_to_message_id"] == 2


def test_forbidden_and_migrated(tmp_path):
    from telegram.error import ChatMigrated, Forbidden
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Кто идёт на матч в субботу?"))
    store.set(CHAT, "remind_hours", 1)

    class Failing(FakeBot):
        def __init__(self, error):
            super().__init__()
            self.error = error

        async def send_message(self, chat_id, text, **kw):
            raise self.error

    run(reminders.check_all(context(store, Failing(ChatMigrated(-100777)))))
    assert store.settings(CHAT) is None
    assert store.settings(-100777).remind_hours == 1    # настройки переехали

    store.save_message(msg(5, 300, ANYA, "Где купить билеты на матч?", chat=-100777))
    run(reminders.check_all(context(store, Failing(Forbidden("kicked")))))
    assert store.active_chats() == []


def test_voice_answer_is_copied(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Где купить билеты на матч?"))
    bot = FakeBot()
    check(store, bot)
    voice = msg(2, 0, BORYA, None, reply_to=bot.sent[0].message_id)
    store.save_message(voice)
    assert run(reminders.relay_answer(SimpleNamespace(effective_message=voice, message=voice),
                                      context(store, bot)))
    head = bot.sent[-1]
    assert head.kw["reply_to_message_id"] == 1
    assert bot.copied[0][0] == 2 and bot.copied[0][1]["reply_to_message_id"] == head.message_id


def test_prompt_not_duplicated_and_expires(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Где купить билеты на матч?"))
    bot = FakeBot()
    check(store, bot)
    cq = SimpleNamespace(data="ans:1", from_user=VIKA, message=SimpleNamespace(chat_id=CHAT),
                         answer=lambda *a, **k: _async(None))
    for _ in range(3):
        run(reminders.on_answer_button(SimpleNamespace(callback_query=cq), context(store, bot)))
    assert len(bot.sent) == 2                           # напоминание + одно приглашение
    prompt_id = bot.sent[-1].message_id
    run(reminders.expire_prompts(bot, store, datetime.now(timezone.utc) + timedelta(hours=1)))
    assert prompt_id in bot.deleted and store.question_for(CHAT, prompt_id) is None


def test_forum_reminder_goes_to_topic(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Где купить билеты на матч?", thread=42))
    store.save_message(msg(2, 290, BORYA, "Кто дежурит в среду?", thread=43))
    bot = FakeBot()
    check(store, bot)
    assert sorted(m.kw["message_thread_id"] for m in bot.sent) == [42, 43]


def test_forged_menu_values_are_ignored(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.register_chat(CHAT, "Футбол", None)
    bot = FakeBot(admins={1})

    async def edit(text, **kw):
        pass
    for data in (f"m:rs:{CHAT}:nan", f"m:qs:{CHAT}:25-99", "m:rs:abc", "m"):
        cq = SimpleNamespace(data=data, from_user=ANYA, edit_message_text=edit,
                             answer=lambda *a, **k: _async(None))
        run(settings.on_menu(SimpleNamespace(callback_query=cq), context(store, bot)))
    s = store.settings(CHAT)
    assert s.remind_hours == 3 and s.quiet == (23, 9)


def menu_presser(store, bot, user_data, who=ANYA):
    edits = []

    def press(data):
        async def edit(text, **kw):
            edits.append((text, kw))
        cq = SimpleNamespace(data=data, from_user=who, edit_message_text=edit,
                             message=SimpleNamespace(chat_id=who.id), answer=lambda *a, **k: _async(None))
        run(settings.on_menu(SimpleNamespace(callback_query=cq), context(store, bot, user_data=user_data)))
        return edits[-1] if edits else None
    return press


def test_quick_setup_wizard(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.register_chat(CHAT, "Футбол", None)
    bot = FakeBot(admins={1})
    replies = []

    async def reply_text(text, **kw):
        replies.append((text, kw))
    message = SimpleNamespace(reply_text=reply_text)
    update = SimpleNamespace(effective_user=ANYA, effective_message=message)
    run(settings.cmd_start(update, context(store, bot, args=[f"cfg_{CHAT}"])))
    assert "Быстрая настройка" in replies[-1][0]                  # первый вход — мастер

    press = menu_presser(store, bot, {})
    text, kw = press(f"m:pre:{CHAT}:study")
    assert "Шаг 2 из 2" in text
    callbacks = [b.callback_data for row in kw["reply_markup"].inline_keyboard for b in row]
    assert f"m:ts:{CHAT}:420:w" in callbacks
    text, _ = press(f"m:ts:{CHAT}:420:w")
    assert "Готово" in text and "UTC+7" in text
    s = store.settings(CHAT)
    assert (s.remind_hours, s.quiet, s.tz_offset, s.configured) == (2, (22, 8), 420, True)

    run(settings.cmd_start(update, context(store, bot, args=[f"cfg_{CHAT}"])))
    assert "Быстрая настройка" not in replies[-1][0]              # дальше — сразу меню


def test_custom_delay_typed(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.register_chat(CHAT, "Футбол", None)
    bot = FakeBot(admins={1})
    user_data = {}
    press = menu_presser(store, bot, user_data)
    press(f"m:ri:{CHAT}")
    assert user_data["await"] == {"kind": "remind", "chat": CHAT}
    replies = []

    async def reply_text(text, **kw):
        replies.append(text)

    def say(text):
        m = SimpleNamespace(text=text, from_user=ANYA, reply_text=reply_text)
        run(settings.on_private_text(SimpleNamespace(effective_message=m), context(store, bot, user_data=user_data)))

    say("через недельку")
    assert "Не понял" in replies[-1] and "await" in user_data
    say("45 мин")
    assert store.settings(CHAT).remind_hours == 0.75 and "45 мин" in replies[-1]
    assert "await" not in user_data


def test_parse_delay():
    p = settings.parse_delay
    assert p("45 мин") == 0.75 and p("2 ч") == 2 and p("1,5 ч") == 1.5 and p("90") == 1.5
    assert p("3") == 3 and p("2h") == 2 and p("30m") == 0.5
    assert p("1 мин") is None and p("100 ч") is None and p("abc") is None and p("5 дней") is None


def test_custom_quiet_hours_and_digest(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.register_chat(CHAT, "Футбол", None)
    press = menu_presser(store, FakeBot(admins={1}), {})
    text, kw = press(f"m:qb:{CHAT}:1")
    assert f"m:qe:{CHAT}:1:1" not in [b.callback_data for r in kw["reply_markup"].inline_keyboard for b in r]
    press(f"m:qe:{CHAT}:1:7")
    press(f"m:dd:{CHAT}:4")
    press(f"m:dh:{CHAT}:18")
    press(f"m:qe:{CHAT}:5:5")                                       # одинаковые часы — игнор
    s = store.settings(CHAT)
    assert (s.quiet, s.digest_day, s.digest_hour) == ((1, 7), 4, 18)
    assert "✏️ Свои часы: 1:00–7:00" in str(settings.quiet_menu(s)[1].to_dict())


def test_pause_and_reset(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Кто идёт на матч в субботу?"))
    press = menu_presser(store, FakeBot(admins={1}), {})
    press(f"m:ps:{CHAT}:3h")
    bot = FakeBot()
    check(store, bot)
    assert bot.sent == []                                           # на паузе
    text, _ = press(f"m:c:{CHAT}")
    assert "На паузе" in text
    press(f"m:ws:{CHAT}:0")
    press(f"m:xy:{CHAT}")
    s = store.settings(CHAT)
    assert s.paused_until is None and s.window_min == 30
    check(store, bot)
    assert len(bot.sent) == 1


def test_timezone_drives_quiet_hours_and_digest(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_message(msg(1, 300, ANYA, "Кто идёт на матч в субботу?"))
    now = datetime.now(timezone.utc)
    # Ставим пояс так, чтобы у группы сейчас было 3 часа ночи → тихие часы 23–9.
    off = (3 - now.hour) % 24
    off = (off - 24 if off > 14 else off) * 60          # в пределах UTC−12…UTC+14
    store.set(CHAT, "tz_offset", off)
    s = store.settings(CHAT)
    assert s.local(now).hour == 3
    bot = FakeBot()
    run(reminders.check_chat(bot, store, s, now))
    assert bot.sent == []
    store.set(CHAT, "tz_offset", off + 10 * 60 if off <= 0 else off - 10 * 60)   # у группы 13:00 или 17:00
    run(reminders.check_chat(bot, store, store.settings(CHAT), now))
    assert len(bot.sent) == 1
    s = store.settings(CHAT)

    # Итоги недели: ровно в выбранные день и час группы, один раз.
    local = s.local(now)
    store.set(CHAT, "digest_day", local.weekday())
    store.set(CHAT, "digest_hour", local.hour)
    bot = FakeBot()
    store.save_message(msg(2, 280, BORYA, "в субботу иду"))
    assert run(reminders.maybe_digest(bot, store, store.settings(CHAT), now))
    assert "Итоги недели" in bot.sent[-1].text
    assert not run(reminders.maybe_digest(bot, store, store.settings(CHAT), now))


def test_preview_sent_to_dm(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.register_chat(CHAT, "Футбол", None)
    bot = FakeBot(admins={1})
    menu_presser(store, bot, {})(f"m:e:{CHAT}")
    assert len(bot.sent) == 3 and bot.sent[1].kw["reply_markup"].inline_keyboard[0][0].callback_data == "m:noop"


async def _async(value):
    return value
