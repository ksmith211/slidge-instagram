import asyncio
import base64
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from slidge_instagram import meta_session
from slidge_instagram.command import NativeInstagramLogin
from slidge_instagram.gateway import Gateway

MAILBOX = {"threads_by_folder": {"edges": [{"node": {"as_ig_direct_thread": {
    "thread_key": "123", "thread_id": "long-id", "id": "chat-id", "is_group": False,
    "users": [{"interop_messaging_user_fbid": "456", "id": "ig-user", "username": "friend"}],
}}}]}}


@pytest.mark.asyncio
async def test_cookie_login_loads_inbox_and_saves_session(monkeypatch):
    backend = SimpleNamespace(
        start=AsyncMock(), close=AsyncMock(),
        call=AsyncMock(side_effect=[
            {"viewer": {"data": {"fbid": "42", "username": "me"}}, "mailbox": MAILBOX},
            {"cookies": {"sessionid": "rotated"}},
        ]),
    )
    monkeypatch.setattr(meta_session, "MetaBackend", lambda _: backend)
    records = []
    saved = []
    session = SimpleNamespace(
        _module_data={}, contacts=SimpleNamespace(user_legacy_id=None),
        user=SimpleNamespace(registration_form={"cookies": '{"sessionid":"cookie"}'}),
        _cache_thread=records.append, legacy_module_data_set=saved.append,
    )
    assert "@me" in await meta_session.login(session)
    assert session.contacts.user_legacy_id == 42
    assert records[0].thread_id == "123" and records[0].igid == "long-id"
    assert records[0].users[0].pk == 456
    assert saved[0]["meta_session"]["cookies"]["sessionid"] == "rotated"


@pytest.mark.asyncio
async def test_cookie_registration_requires_all_cookies():
    with pytest.raises(ValueError, match="sessionid"):
        await Gateway.validate(None, None, {"cookies": '{"sessionid":"x"}'})
    await Gateway.validate(None, None, {
        "cookies": '{"sessionid":"x","csrftoken":"y","ds_user_id":"1"}',
    })


@pytest.mark.asyncio
async def test_send_uses_instagram_chat_id_and_message_id():
    backend = SimpleNamespace(call=AsyncMock(return_value={
        "xig_direct_text_send_with_slide_messaging_response": {"id": "remote-message"},
    }))
    remembered = []
    session = SimpleNamespace(
        meta_backend=backend,
        _thread_id_for_recipient=AsyncMock(return_value="123"),
        _threads={"123": SimpleNamespace(igid="long-id", chat_id="chat-id")},
        _remember_message_id=remembered.append,
    )
    assert await meta_session.send_text(session, object(), "hello", "reply-id") == "remote-message"
    method, params = backend.call.await_args.args
    assert method == "send_text"
    assert params["ig_thread_igid"] == "chat-id"
    assert params["reply_to_message_id"] == "reply-id"
    assert params["text"] == {"sensitive_string_value": "hello"}
    assert remembered == ["remote-message"]


def test_message_attachments_preserve_order_and_urls():
    message = {"content": {"ordered_photo_video_attachments": [
        {"attachment_fbid": "one", "attachment_cdn_url": "https://cdn.example/1"},
        {"attachment_fbid": "two", "attachment_cdn_url": "https://cdn.example/2"},
    ]}}
    attachments = meta_session.message_attachments(message)
    assert [(item.legacy_file_id, item.url) for item in attachments] == [
        ("one", "https://cdn.example/1"), ("two", "https://cdn.example/2"),
    ]


@pytest.mark.asyncio
async def test_reaction_removal_uses_previously_sent_emoji():
    backend = SimpleNamespace(call=AsyncMock())
    data = {"meta_reactions": {"123:message": "👍"}}
    saved = []
    session = SimpleNamespace(
        meta_backend=backend, _module_data=data, legacy_module_data_set=saved.append,
        _thread_id_for_recipient=AsyncMock(return_value="123"),
        _threads={"123": SimpleNamespace(chat_id="chat-id")},
    )
    await meta_session.react(session, object(), "message", [])
    assert backend.call.await_args.args[1]["input"] == {
        "emoji": "👍", "item_id": "", "message_id": "message",
        "reaction_status": "deleted", "thread_id": "chat-id",
    }
    assert saved[0]["meta_reactions"] == {}


@pytest.mark.asyncio
async def test_backfill_delivers_oldest_first_and_marks_success(monkeypatch):
    backend = SimpleNamespace(call=AsyncMock(return_value={
        "get_slide_thread_nullable": {"as_ig_direct_thread": {"slide_messages": {"edges": [
            {"node": {"id": "new", "timestamp_ms": "2000"}},
            {"node": {"id": "old", "timestamp_ms": "1000"}},
        ]}}},
    }))
    delivered = []

    async def bridge(_session, _record, message):
        delivered.append(message["id"])
        return True

    monkeypatch.setattr(meta_session, "bridge_message", bridge)
    marked = []
    session = SimpleNamespace(
        meta_backend=backend, history_synced_threads=set(),
        _threads={"123": SimpleNamespace(chat_id="chat-id")}, _mark_history_synced=marked.append,
    )
    assert await meta_session.backfill(session, "123") == 2
    assert delivered == ["old", "new"]
    assert marked == ["123"]


@pytest.mark.asyncio
async def test_media_upload_sends_bytes_and_returns_message_id():
    backend = SimpleNamespace(call=AsyncMock(return_value={
        "xig_direct_media_send_with_slide_messaging_response": {"id": "media-id"},
    }))
    response = SimpleNamespace(content_type="image/jpeg", read=AsyncMock(return_value=b"abc"))
    remembered = []
    session = SimpleNamespace(
        meta_backend=backend, _thread_id_for_recipient=AsyncMock(return_value="123"),
        _threads={"123": SimpleNamespace(chat_id="chat-id")},
        _remember_message_id=remembered.append,
    )
    result = await meta_session.send_file(
        session, object(), "https://example/a.jpg", response, None
    )
    assert result == "media-id"
    payload = backend.call.await_args.args[1]
    assert payload["thread_id"] == "chat-id" and payload["thread_key"] == 123
    assert payload["data"] == "YWJj"


@pytest.mark.asyncio
async def test_native_login_verification_step_becomes_xmpp_form():
    backend = SimpleNamespace(call=AsyncMock(return_value={"device": None}))
    session = SimpleNamespace(native_login_backend=backend, _module_data={})
    command = NativeInstagramLogin.__new__(NativeInstagramLogin)
    form = await command._advance(session, {"step": {
        "type": "user_input", "instructions": {"text": "Enter your code"},
        "user_input": {"fields": [{
            "id": "code", "type": "2fa_code", "name": {"text": "Verification code"},
        }]},
    }})
    assert form.instructions == "Enter your code"
    assert form.fields[0].var == "code" and form.fields[0].required


@pytest.mark.asyncio
async def test_native_login_image_captcha_is_attached_to_form():
    image = BytesIO()
    Image.new("RGB", (2, 2), "white").save(image, format="PNG")
    backend = SimpleNamespace(call=AsyncMock(return_value={"device": None}))
    session = SimpleNamespace(native_login_backend=backend, _module_data={})
    command = NativeInstagramLogin.__new__(NativeInstagramLogin)
    form = await command._advance(session, {"step": {
        "type": "user_input", "instructions": {"text": "Solve"}, "user_input": {
            "attachments": [{"type": "m.image", "content": base64.b64encode(
                image.getvalue()).decode()}],
            "fields": [{"id": "captcha_code", "type": "captcha_code"}],
        },
    }})
    assert form.fields[0].image_url.startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_read_receipt_sends_both_instagram_operations():
    backend = SimpleNamespace(call=AsyncMock())
    session = SimpleNamespace(
        meta_backend=backend, _meta_message_times={"message": 1700000000000},
        _thread_id_for_recipient=AsyncMock(return_value="123"),
        _threads={"123": SimpleNamespace(igid="long-id")},
    )
    await meta_session.mark_read(session, object(), "message")
    first, second = backend.call.await_args_list
    assert first.args[0] == "mark_read" and second.args[0] == "mark_read_validation"
    assert first.args[1]["metadata"]["ig_thread_igid"] == "long-id"
    assert second.args[1]["data"]["message_timestamp_ms"] == "1700000000000"


@pytest.mark.asyncio
async def test_backfill_paginates_history_when_first_page_is_short(monkeypatch):
    backend = SimpleNamespace(call=AsyncMock(side_effect=[
        {"get_slide_thread_nullable": {"as_ig_direct_thread": {"slide_messages": {
            "edges": [{"node": {"id": "new", "timestamp_ms": "2000"}}],
            "page_info": {"end_cursor": "cursor", "has_next_page": True},
        }}}},
        {"fetch__SlideThread": {"as_ig_direct_thread": {"slide_messages": {
            "edges": [{"node": {"id": "old", "timestamp_ms": "1000"}}],
            "page_info": {"has_next_page": False},
        }}}},
    ]))
    delivered = []

    async def bridge(_session, _record, message):
        delivered.append(message["id"])
        return True

    monkeypatch.setattr(meta_session, "bridge_message", bridge)
    session = SimpleNamespace(
        meta_backend=backend, history_synced_threads=set(),
        _threads={"123": SimpleNamespace(chat_id="chat-id")}, _mark_history_synced=lambda _: None,
    )
    assert await meta_session.backfill(session, "123") == 2
    assert delivered == ["old", "new"]
    assert backend.call.await_args_list[1].args[1]["after"] == "cursor"


@pytest.mark.asyncio
async def test_checkpoint_is_stored_before_acknowledgement():
    stored = []

    async def acknowledge(method, params):
        assert stored and stored[-1]["meta_checkpoint"]["seq_id"] == 42
        assert method == "ack_event" and params == {"event_id": 7}

    backend = SimpleNamespace(
        next_event=AsyncMock(side_effect=[{
            "event": "sequence", "event_id": 7,
            "data": {"seq_id": 42, "timestamp": "2026-01-01T00:00:00Z"},
        }, asyncio.CancelledError()]),
        call=AsyncMock(side_effect=acknowledge),
    )
    session = SimpleNamespace(
        meta_backend=backend, _module_data={}, instagram_pk=123, _manual_disconnect=False,
        legacy_module_data_set=stored.append,
    )
    with pytest.raises(asyncio.CancelledError):
        await meta_session.listen(session)
    assert stored[-1]["meta_checkpoint"]["account_id"] == 123


@pytest.mark.asyncio
async def test_failed_event_stops_backend_without_advancing_checkpoint():
    backend = SimpleNamespace(
        next_event=AsyncMock(return_value={"event": "delta", "data": {
            "type": "SlideUQPPNewMessage", "thread_id": "unknown", "data": {},
        }}),
        call=AsyncMock(side_effect=RuntimeError("inbox unavailable")), close=AsyncMock(),
    )
    stored = []
    session = SimpleNamespace(
        meta_backend=backend, _threads={}, _module_data={}, legacy_module_data_set=stored.append,
        log=SimpleNamespace(exception=lambda *_: None), send_gateway_status=lambda *_, **__: None,
    )
    await meta_session._listen_once(session)
    assert stored == []
    backend.close.assert_awaited_once()
    assert all(call.args[0] != "ack_event" for call in backend.call.await_args_list)


@pytest.mark.asyncio
async def test_listener_reconnects_from_saved_checkpoint(monkeypatch):
    backend = SimpleNamespace(call=AsyncMock())
    session = SimpleNamespace(
        meta_backend=backend, _manual_disconnect=False, instagram_pk=123,
        _module_data={"meta_checkpoint": {
            "account_id": 123, "seq_id": 42, "timestamp": "2026-01-01T00:00:00Z",
        }},
    )
    monkeypatch.setattr(meta_session, "_listen_once", AsyncMock(side_effect=[True, False]))
    monkeypatch.setattr(meta_session, "login", AsyncMock())
    monkeypatch.setattr(meta_session.asyncio, "sleep", AsyncMock())
    await meta_session.listen(session)
    backend.call.assert_awaited_once_with("connect", session._module_data["meta_checkpoint"])
