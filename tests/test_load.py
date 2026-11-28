import json

import pytest

from tg_analysis.load import flatten_text, load_chat, messages_to_frame


def test_flatten_plain_string():
    assert flatten_text("привет") == "привет"


def test_flatten_list_with_link_and_bold():
    text = ["глянь ", {"type": "link", "text": "https://x.ru"}, " там ", {"type": "bold", "text": "жирно"}]
    assert flatten_text(text) == "глянь https://x.ru там жирно"


def test_flatten_empty_and_missing():
    assert flatten_text("") == ""
    assert flatten_text(None) == ""


def test_service_messages_are_dropped():
    messages = [
        {"id": 1, "type": "service", "date": "2026-01-01T10:00:00", "action": "create_group", "text": ""},
        {"id": 2, "type": "message", "date": "2026-01-01T10:05:00", "from": "Аня", "from_id": "user1", "text": "hi"},
    ]
    df = messages_to_frame(messages)
    assert len(df) == 1
    assert df.loc[0, "author"] == "Аня"
    assert df.loc[0, "date"].hour == 10


def test_forwarded_flag():
    messages = [
        {"id": 1, "type": "message", "date": "2026-01-01T10:00:00", "from": "Аня",
         "forwarded_from": "Канал", "text": "новость"},
        {"id": 2, "type": "message", "date": "2026-01-01T10:01:00", "from": "Аня", "text": "моё"},
    ]
    df = messages_to_frame(messages)
    assert df["is_forwarded"].tolist() == [True, False]


def _chat(name, n):
    return {"name": name, "type": "personal_chat", "messages": [
        {"id": i, "type": "message", "date": "2026-01-01T10:00:00", "from": name, "text": "hi"}
        for i in range(n)
    ]}


def test_full_account_export_single_chat(tmp_path):
    path = tmp_path / "result.json"
    data = {"about": "...", "chats": {"about": "...", "list": [_chat("Иван", 3)]}}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert len(load_chat(path)) == 3


def test_full_account_export_needs_choice(tmp_path):
    path = tmp_path / "result.json"
    data = {"chats": {"list": [_chat("Иван", 3), _chat("Мама", 5)]}}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="несколько чатов"):
        load_chat(path)
    assert len(load_chat(path, "2")) == 5
    assert len(load_chat(path, "иван")) == 3
    with pytest.raises(ValueError, match="не найден"):
        load_chat(path, "Петя")


def test_load_chat_from_file(tmp_path):
    path = tmp_path / "result.json"
    data = {"name": "t", "messages": [
        {"id": 1, "type": "message", "date": "2026-01-01T10:00:00", "from": "Аня", "text": "привет"},
    ]}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    df = load_chat(path)
    assert df["text"].tolist() == ["привет"]
