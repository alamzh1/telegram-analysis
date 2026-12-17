import pandas as pd

from tg_analysis.questions import (find_questions, is_question, open_questions,
                                   question_summary, top_helpers)


def frame(rows):
    """rows: (id, минута, автор, текст[, reply_to])."""
    base = pd.Timestamp("2026-01-01 10:00")
    data = [{"id": r[0], "date": base + pd.Timedelta(minutes=r[1]), "author": r[2],
             "author_id": r[2], "text": r[3], "reply_to": r[4] if len(r) > 4 else None,
             "is_forwarded": False} for r in rows]
    df = pd.DataFrame(data)
    df["reply_to"] = df["reply_to"].astype("Int64")
    return df


def test_is_question():
    assert is_question("Кто-нибудь знает, во сколько завтра пара?")
    assert is_question("подскажите номер кабинета")
    assert is_question("Есть ли у кого конспект за вторник")
    assert not is_question("а?")
    assert not is_question("чё??")
    assert not is_question("всё понятно, спасибо")
    assert not is_question("https://example.com/?q=1 смотри")
    assert not is_question(None)


def test_explicit_reply_answers():
    q = find_questions(frame([
        (1, 0, "Аня", "Во сколько завтра собрание?"),
        (2, 5, "Боря", "Купил хлеб"),          # пока не ответ: это не реплай, но чужое
        (3, 90, "Вика", "В 15:00", 1),
    ]))
    # Боря написал в окне 30 мин — неявный ответ засчитан раньше
    assert q.loc[0, "answered"] and q.loc[0, "answered_by"] == "Боря"


def test_explicit_reply_after_window():
    q = find_questions(frame([
        (1, 0, "Аня", "Во сколько завтра собрание?"),
        (2, 90, "Вика", "В 15:00", 1),
    ]))
    assert q.loc[0, "answered_by"] == "Вика"
    assert q.loc[0, "wait_min"] == 90


def test_unanswered_when_nobody_replies():
    q = find_questions(frame([
        (1, 0, "Аня", "Кто может забрать посылку?"),
        (2, 2, "Аня", "очень надо"),
        (3, 120, "Боря", "Всем привет"),        # после окна — не ответ
    ]))
    assert not q.loc[0, "answered"]


def test_other_question_breaks_implicit_answer():
    q = find_questions(frame([
        (1, 0, "Аня", "Где взять методичку?"),
        (2, 1, "Боря", "А когда дедлайн по курсовой?"),
        (3, 2, "Вика", "до пятницы"),
    ]))
    by_id = q.set_index("id")
    assert by_id.loc[2, "answered"] and by_id.loc[2, "answered_by"] == "Вика"
    assert not by_id.loc[1, "answered"]


def test_two_questions_same_author_closed_together():
    q = find_questions(frame([
        (1, 0, "Аня", "Где встречаемся?"),
        (2, 1, "Аня", "И во сколько?"),
        (3, 3, "Боря", "У входа в 6"),
    ]))
    assert q["answered"].all()


def test_reply_to_other_message_is_not_implicit_answer():
    q = find_questions(frame([
        (1, 0, "Аня", "Привет всем"),
        (2, 1, "Боря", "Кто идёт на матч в субботу?"),
        (3, 2, "Вика", "и тебе привет", 1),
    ]))
    assert not q.loc[0, "answered"]


def test_own_reply_does_not_count():
    q = find_questions(frame([(1, 0, "Аня", "Где ключи от склада?"), (2, 50, "Аня", "ау", 1)]))
    assert not q.loc[0, "answered"]


def test_closed_ids_and_open_filter():
    df = frame([(1, 0, "Аня", "Где ключи от склада?"), (2, 10, "Боря", "Кто дежурит в среду?")])
    q = find_questions(df, closed_ids={1})
    now = pd.Timestamp("2026-01-01 14:00")
    still_open = open_questions(q, now, min_age_hours=3)
    assert list(still_open["id"]) == [2]
    assert open_questions(q, now, min_age_hours=5).empty


def test_threads_are_separate():
    df = frame([
        (1, 0, "Аня", "Где ключи от склада?"),
        (2, 1, "Боря", "в шкафу"),
    ])
    df["thread"] = [10, 20]
    q = find_questions(df)
    assert not q.loc[0, "answered"]


def test_summary_and_helpers():
    q = find_questions(frame([
        (1, 0, "Аня", "Где ключи от склада?"),
        (2, 4, "Боря", "в шкафу"),
        (3, 60, "Вика", "Кто дежурит в среду?"),
        (4, 62, "Боря", "я"),
        (5, 200, "Аня", "А пароль от вайфая какой?"),
    ]))
    s = question_summary(q)
    assert s == {"total": 3, "answered": 2, "answered_pct": 66.7, "median_wait_min": 3.0}
    h = top_helpers(q)
    assert h.loc[0, "author"] == "Боря" and h.loc[0, "answers"] == 2


def test_empty():
    q = find_questions(frame([(1, 0, "Аня", "привет")]).iloc[0:0])
    assert q.empty and question_summary(q)["total"] == 0


def test_empty_open_and_helpers():
    q = find_questions(frame([(1, 0, "Аня", "привет")]))
    assert q.empty
    assert open_questions(q, pd.Timestamp("2026-01-02")).empty
    assert top_helpers(q).empty


def test_namesakes_are_different_people():
    df = frame([(1, 0, "Саша", "Где ключи от склада?"), (2, 2, "Саша", "в шкафу")])
    df["author_id"] = ["u1", "u2"]
    assert find_questions(df).loc[0, "answered_by"] == "Саша"


def test_thread_in_result():
    df = frame([(1, 0, "Аня", "Где ключи от склада?")])
    df["thread"] = [7]
    assert find_questions(df).loc[0, "thread"] == 7


def test_strict_mode_only_replies():
    df = frame([(1, 0, "Аня", "Где ключи от склада?"), (2, 0, "Боря", "в шкафу"),
                (3, 5, "Вика", "Кто дежурит в среду?"), (4, 6, "Боря", "я", 3)])
    q = find_questions(df, window_minutes=0).set_index("id")
    assert not q.loc[1, "answered"] and q.loc[3, "answered"]
