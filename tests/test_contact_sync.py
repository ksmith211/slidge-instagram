from __future__ import annotations

import logging
from collections import deque
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from slixmpp import JID

from slidge_instagram.contact import Contact
from slidge_instagram.session import Session


async def test_backfill_contact_history_is_chronological_and_only_runs_once() -> None:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    thread = SimpleNamespace(
        thread_id="thread-1",
        items=[
            SimpleNamespace(item_id="newest", when=base + timedelta(minutes=2)),
            SimpleNamespace(item_id="oldest", when=base),
            SimpleNamespace(item_id="skip-me", when=base + timedelta(minutes=1)),
        ],
    )
    bridged: list[str] = []

    async def get_thread(thread_id: str, limit: int = 20) -> SimpleNamespace:
        assert thread_id == "thread-1"
        assert limit > 0
        return SimpleNamespace(thread=thread)

    async def bridge_item_add(_thread: object, item: object) -> None:
        bridged.append(item.item_id)

    session = Session.__new__(Session)
    session.user = SimpleNamespace(legacy_module_data={}, preferences={})
    session.client = SimpleNamespace(get_thread=get_thread)
    session.contacts = SimpleNamespace(user_legacy_id=1)
    session._direct_threads = {2: "thread-1"}
    session._threads = {}
    session._users = {}
    session._message_ids_seen = deque(["skip-me"], maxlen=200)
    session.log = logging.getLogger("test.backfill")
    session._cache_thread = lambda _thread: None
    session._bridge_item_add = bridge_item_add
    session._message_when = lambda item: item.when
    session.legacy_module_data_set = lambda data: setattr(session.user, "legacy_module_data", data)

    count = await Session.backfill_contact_history(session, 2)

    assert count == 2
    assert bridged == ["oldest", "newest"]
    assert session.history_synced_threads == {"thread-1"}

    count = await Session.backfill_contact_history(session, 2)

    assert count == 0
    assert bridged == ["oldest", "newest"]


async def test_contact_publish_roster_metadata_broadcasts_avatar() -> None:
    avatar_calls: list[tuple[str, str, str]] = []
    nick_calls: list[tuple[str, str, str | None]] = []

    class PubSub:
        async def broadcast_avatar(self, from_: str, to: JID, cached_avatar: str | None) -> None:
            avatar_calls.append((from_, to.bare, cached_avatar))

        def broadcast_nick(self, user_jid: JID, jid: str, nick: str | None = None) -> None:
            nick_calls.append((user_jid.bare, jid, nick))

    contact = Contact.__new__(Contact)
    contact.session = SimpleNamespace(
        user_jid=JID("test@localhost"),
        xmpp=SimpleNamespace(pubsub=PubSub()),
    )
    contact.stored = SimpleNamespace(
        jid="u-2@slidge.localhost",
        nick="Alice",
        is_friend=True,
        added_to_roster=True,
    )
    contact.get_cached_avatar = lambda: "avatar-id"

    await Contact.publish_roster_metadata(contact)

    assert avatar_calls == [("u-2@slidge.localhost", "test@localhost", "avatar-id")]
    assert nick_calls == [("test@localhost", "u-2@slidge.localhost", "Alice")]
