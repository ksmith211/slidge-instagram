import pytest

from slidge_instagram.meta_models import parse_mailbox


def test_mailbox_preserves_distinct_identifier_types():
    mailbox = {"threads_by_folder": {"edges": [{"node": {"as_ig_direct_thread": {
        "thread_key": "123", "thread_id": "long-igid", "id": "chat-id",
        "users": [{"interop_messaging_user_fbid": "456", "id": "user-igid"}],
        "slide_messages": {"edges": [{"node": {"id": "message"}}]},
    }}}]}}
    thread, = parse_mailbox(mailbox)
    assert (thread.key, thread.igid, thread.chat_id) == (123, "long-igid", "chat-id")
    assert (thread.users[0].fbid, thread.users[0].igid) == (456, "user-igid")
    assert thread.messages == ({"id": "message"},)


def test_mailbox_refuses_to_invent_missing_thread_id():
    mailbox = {"threads_by_folder": {"edges": [{"node": {"as_ig_direct_thread": {
        "thread_key": "123", "id": "chat-id",
    }}}]}}
    with pytest.raises(ValueError, match="identifier"):
        parse_mailbox(mailbox)
