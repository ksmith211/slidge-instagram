from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from slidge import LegacyContact, LegacyRoster
from slidge.util.types import Avatar
from slixmpp.exceptions import XMPPError
from sqlalchemy.orm import Session as OrmSession

if TYPE_CHECKING:
    from mauigpapi.types import BaseResponseUser

    from .session import Session


def _jid_username_for_legacy_id(legacy_id: int) -> str:
    return f"u-{legacy_id}"


class Contact(LegacyContact[int]):
    session: Session

    REACTIONS_SINGLE_EMOJI = True

    async def update_info(self) -> None:
        user = self.session.get_cached_user(self.legacy_id)
        self.name = self.session.format_contact_name(user, self.legacy_id)
        self.is_friend = True
        self.set_vcard(full_name=self.name)
        if user and user.profile_pic_url:
            self.avatar = Avatar(
                url=user.profile_pic_url,
                unique_id=user.profile_pic_id or str(user.pk),
            )
        # Instagram presence is not reliable enough to map cleanly. Keep contacts available
        # so rostered chats behave sensibly in common XMPP clients.
        self.online()

    async def refresh_from_user(self, user: BaseResponseUser) -> None:
        self.session.cache_user(user)
        await self.update_info()

    async def publish_roster_metadata(self) -> None:
        if not self.is_friend or not self.added_to_roster:
            return
        await self.session.xmpp.pubsub.broadcast_avatar(
            self.jid.bare,
            self.session.user_jid,
            self.get_cached_avatar(),
        )
        self.session.xmpp.pubsub.broadcast_nick(
            self.session.user_jid,
            self.jid.bare,
            self.name or None,
        )

    async def add_to_roster(self, force: bool = False) -> None:
        was_added = self.added_to_roster
        await super().add_to_roster(force=force)
        if not self.added_to_roster:
            return
        if force or not was_added:
            await self.publish_roster_metadata()
            await self.session.backfill_contact_history(self.legacy_id)


class Roster(LegacyRoster[int, Contact]):
    session: Session

    async def fill(self) -> AsyncIterator[Contact]:
        await self.session.sync_inbox()
        for user in self.session.iter_dm_contacts():
            contact = await self.by_legacy_id(user.pk)
            await contact.refresh_from_user(user)
            yield contact

    async def _fill(self, orm: OrmSession) -> None:
        await super()._fill(orm)
        for user in self.session.iter_dm_contacts():
            contact = await self.by_legacy_id(user.pk)
            await contact.publish_roster_metadata()
            await self.session.backfill_contact_history(contact.legacy_id)

    async def legacy_id_to_jid_username(self, legacy_id: int) -> str:
        return _jid_username_for_legacy_id(legacy_id)

    async def jid_username_to_legacy_id(self, jid_username: str) -> int:
        if not jid_username.startswith("u-"):
            raise XMPPError("item-not-found", "Instagram contacts use JIDs that start with u-")
        try:
            return int(jid_username.removeprefix("u-"))
        except ValueError as exc:
            raise XMPPError("item-not-found", "Invalid Instagram contact identifier") from exc
