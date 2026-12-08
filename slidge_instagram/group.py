from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from slidge.group import LegacyBookmarks, LegacyMUC, LegacyParticipant, MucType
from slidge.util.types import Avatar
from slixmpp.exceptions import XMPPError

if TYPE_CHECKING:
    from .contact import Contact
    from .session import Session


def _jid_localpart_for_thread(thread_id: str) -> str:
    return f"t-{thread_id}"


class Participant(LegacyParticipant):
    contact: Contact | None
    muc: MUC


class MUC(LegacyMUC[str, str, Participant, int]):
    session: Session

    HAS_DESCRIPTION = False
    REACTIONS_SINGLE_EMOJI = True
    _ALL_INFO_FILLED_ON_STARTUP = True

    async def update_info(self) -> None:
        thread = await self.session.ensure_thread(self.legacy_id)
        self.type = MucType.GROUP
        self.name = self.session.format_thread_name(thread)
        self.user_nick = self.session.user_display_name
        self.n_participants = len(thread.users) + 1
        avatar_url, avatar_id = self.session.get_thread_avatar(thread)
        if avatar_url:
            self.avatar = Avatar(url=avatar_url, unique_id=avatar_id)

    async def fill_participants(self) -> AsyncIterator[Participant]:
        thread = await self.session.ensure_thread(self.legacy_id)
        for user in thread.users:
            contact = await self.session.contacts.by_legacy_id(user.pk)
            participant = await self.get_participant_by_contact(
                contact,
                occupant_id=self.session.participant_occupant_id(user.pk),
            )
            participant.nickname = self.session.display_name(user)
            participant.affiliation = "member"
            participant.role = "participant"
            yield participant

        me = await self.get_user_participant(
            occupant_id=self.session.participant_occupant_id(self.session.instagram_pk),
        )
        me.nickname = self.user_nick
        me.affiliation = "member"
        me.role = "participant"
        yield me

    async def on_set_config(
        self,
        name: str | None,
        description: str | None,
    ) -> None:
        if getattr(self.session, "meta_backend", None) is not None and name and description is None:
            await self.session.meta_backend.call("set_group_title", {
                "thread_id": self.legacy_id, "title": name,
            })
            self.name = name
            return
        raise XMPPError(
            "feature-not-implemented",
            "Changing Instagram group metadata is not implemented in this bridge.",
        )

    async def on_set_subject(self, subject: str) -> None:
        raise XMPPError(
            "feature-not-implemented",
            "Instagram group subjects are not editable through this bridge.",
        )

    async def on_set_affiliation(self, contact, affiliation, reason, nickname) -> None:
        raise XMPPError(
            "feature-not-implemented",
            "Managing Instagram group participants is not implemented in this bridge.",
        )

    async def on_kick(self, contact, reason: str | None) -> None:
        raise XMPPError(
            "feature-not-implemented",
            "Managing Instagram group participants is not implemented in this bridge.",
        )

    async def on_destroy_request(self, reason: str | None) -> None:
        raise XMPPError(
            "feature-not-implemented",
            "Destroying Instagram groups is not implemented in this bridge.",
        )


class Bookmarks(LegacyBookmarks[str, MUC]):
    session: Session

    async def fill(self) -> None:
        await self.session.sync_inbox()
        for thread in self.session.iter_group_threads():
            muc = await self.by_legacy_id(thread.thread_id)
            await muc.update_info()
            await muc.add_to_bookmarks()
            if getattr(self.session, "meta_backend", None) is not None:
                await self.session.backfill_thread_history(thread.thread_id)

    async def legacy_id_to_jid_username(self, legacy_id: str) -> str:
        return _jid_localpart_for_thread(legacy_id)

    async def jid_username_to_legacy_id(self, username: str) -> str:
        if not username.startswith("t-"):
            raise XMPPError("item-not-found", "Instagram group JIDs use the t- prefix")
        return username.removeprefix("t-")
