"""Experimental slidge session support for the current Instagram protocol."""

from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import secrets
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from slidge.util.types import LegacyAttachment, MessageReference
from slixmpp.exceptions import XMPPError

from . import config
from .contact import Contact
from .group import MUC
from .meta_backend import MetaBackend, MetaBackendError
from .meta_models import parse_mailbox


class ResnapshotRequired(RuntimeError):
    pass


class AuthenticationExpired(RuntimeError):
    pass


async def login(session: Any) -> str:
    backend = MetaBackend(config.META_BACKEND_BINARY)
    await backend.start()
    try:
        saved = session._module_data.get("meta_session")
        if saved:
            response = await backend.call("restore_session", saved)
        else:
            cookies = json.loads(session.user.registration_form["cookies"])
            response = await backend.call("login_cookies", cookies)
        viewer = response["viewer"]
        profile = viewer.get("data") or {}
        own_id = int(profile.get("fbid") or 0)
        if not own_id:
            raise ValueError("Instagram did not return the account messaging ID")
        session.contacts.user_legacy_id = own_id
        session.username = profile.get("username") or "Instagram"
        apply_mailbox(session, response["mailbox"])
        persisted = await backend.call("get_session")
        session.legacy_module_data_set({**session._module_data, "meta_session": persisted})
        session.meta_backend = backend
        return f"Connected as @{session.username} (experimental Instagram transport)"
    except BaseException:
        await backend.close()
        raise


def apply_mailbox(session: Any, mailbox: dict[str, Any]) -> None:
    threads = parse_mailbox(mailbox)
    for thread in threads:
        users = [SimpleNamespace(
            pk=user.fbid, username=user.username, full_name=user.name,
            profile_pic_url=user.avatar_url, profile_pic_id=None, igid=user.igid,
        ) for user in thread.users]
        record = SimpleNamespace(
            thread_id=str(thread.key), igid=thread.igid, chat_id=thread.chat_id,
            is_group=thread.is_group, users=users, thread_title=thread.title,
            thread_image=SimpleNamespace(
                id=thread.avatar_url, best_image=SimpleNamespace(url=thread.avatar_url),
            ) if thread.avatar_url else None,
            items=thread.messages,
        )
        session._cache_thread(record)
    session._synced_inbox = True


async def sync(session: Any) -> list[Any]:
    try:
        response = await session.meta_backend.call("mailbox")
        mailbox = response.get("get_slide_mailbox_for_iris_subscription")
        if not isinstance(mailbox, dict):
            raise ValueError("Instagram returned an invalid mailbox")
        apply_mailbox(session, mailbox)
    except (MetaBackendError, ValueError) as exc:
        raise XMPPError("remote-server-timeout", str(exc)) from exc
    return list(session._threads.values())


async def send_text(session: Any, chat: Any, text: str, reply_id: str | None) -> str:
    thread_id = await session._thread_id_for_recipient(chat)
    record = session._threads[thread_id]
    # Instagram expects a decimal offline threading ID, rather than a UUID.
    request = {
        "ig_thread_igid": record.chat_id,
        "offline_threading_id": str(secrets.randbits(63)),
        "reply_to_message_id": reply_id,
        "text": {"sensitive_string_value": text},
        "mentions": [], "mentioned_user_ids": [], "commands": [],
        "send_attribution": "igd_web_chat_tab:in_thread",
    }
    try:
        response = await session.meta_backend.call("send_text", request)
    except MetaBackendError as exc:
        raise XMPPError("remote-server-timeout", str(exc)) from exc
    message = response.get("xig_direct_text_send_with_slide_messaging_response") or {}
    message_id = message.get("id")
    if not message_id:
        raise XMPPError("internal-server-error", "Instagram did not return a message ID")
    session._remember_message_id(str(message_id))
    return str(message_id)


async def edit_text(session: Any, chat: Any, message_id: str, text: str) -> str:
    thread_id = await session._thread_id_for_recipient(chat)
    record = session._threads[thread_id]
    await session.meta_backend.call("edit", {
        "thread_id": record.chat_id,
        "target_item_id": "",
        "target_message_id": message_id,
        "body": {"sensitive_string_value": text},
        "offline_threading_id": str(secrets.randbits(63)),
    })
    return message_id


async def unsend(session: Any, chat: Any, message_id: str) -> None:
    thread_id = await session._thread_id_for_recipient(chat)
    record = session._threads[thread_id]
    await session.meta_backend.call("unsend", {
        "message_id": message_id, "send_data": {"thread_id": record.igid},
    })


async def send_file(
    session: Any, chat: Any, url: str, http_response: Any, reply_id: str | None,
) -> str:
    data = await http_response.read()
    if not data or len(data) > 16 * 1024 * 1024:
        raise XMPPError("not-acceptable", "Instagram media must be between 1 byte and 16 MiB.")
    thread_id = await session._thread_id_for_recipient(chat)
    record = session._threads[thread_id]
    mime = http_response.content_type or mimetypes.guess_type(url)[0] or "application/octet-stream"
    response = await session.meta_backend.call("upload_and_send", {
        "thread_id": record.chat_id, "thread_key": int(thread_id),
        "filename": "attachment" + (mimetypes.guess_extension(mime) or ""),
        "mime": mime, "data": base64.b64encode(data).decode("ascii"),
        "offline_id": str(secrets.randbits(63)), "reply_id": reply_id,
    })
    message = response.get("xig_direct_media_send_with_slide_messaging_response") or {}
    message_id = message.get("id")
    if not message_id:
        raise XMPPError("internal-server-error", "Instagram did not return a media message ID")
    session._remember_message_id(str(message_id))
    return str(message_id)


async def typing(session: Any, chat: Any, active: bool) -> None:
    thread_id = await session._thread_id_for_recipient(chat)
    await session.meta_backend.call("typing", {
        "thread_id": session._threads[thread_id].chat_id, "typing": active,
    })


async def react(session: Any, chat: Any, message_id: str, emojis: list[str]) -> None:
    thread_id = await session._thread_id_for_recipient(chat)
    record = session._threads[thread_id]
    stored = dict(session._module_data.get("meta_reactions") or {})
    key = f"{thread_id}:{message_id}"
    emoji = emojis[0] if emojis else stored.get(key)
    if not emoji:
        raise XMPPError("item-not-found", "The original Instagram reaction is not known.")
    await session.meta_backend.call("react", {"input": {
        "emoji": emoji, "item_id": "", "message_id": message_id,
        "reaction_status": "created" if emojis else "deleted", "thread_id": record.chat_id,
    }})
    if emojis:
        stored[key] = emoji
    else:
        stored.pop(key, None)
    session.legacy_module_data_set({**session._module_data, "meta_reactions": stored})


async def mark_read(session: Any, chat: Any, message_id: str) -> None:
    timestamp = session._meta_message_times.get(message_id)
    if not timestamp:
        raise XMPPError("item-not-found", "The Instagram message timestamp is not available.")
    thread_id = await session._thread_id_for_recipient(chat)
    metadata = {"ig_thread_igid": session._threads[thread_id].igid}
    await session.meta_backend.call("mark_read", {
        "metadata": metadata, "data": {"message_id": message_id, "item_id": ""},
    })
    await session.meta_backend.call("mark_read_validation", {
        "metadata": metadata,
        "data": {"message_id": message_id, "message_timestamp_ms": str(timestamp)},
    })


def message_attachments(message: dict[str, Any]) -> list[LegacyAttachment]:
    content = message.get("content") or {}
    if not isinstance(content, dict):
        return []
    attachments = []
    for key in ("attachments", "videos", "audio_attachments", "ordered_photo_video_attachments",
                "animated_media"):
        attachments.extend(content.get(key) or [])
    if content.get("attachment"):
        attachments.append(content["attachment"])
    if content.get("preview_url"):
        attachments.append({"attachment_cdn_url": content["preview_url"]})
    result = []
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        url = (attachment.get("attachment_cdn_url") or attachment.get("attachment_mp4_url")
               or attachment.get("attachment_webp_url") or attachment.get("preview_cdn_url"))
        if url:
            result.append(LegacyAttachment(
                url=url, legacy_file_id=attachment.get("attachment_fbid") or None,
            ))
    return result


async def bridge_message(session: Any, record: Any, message: dict[str, Any]) -> bool:
    message_id = message.get("id")
    if not message_id or message_id in session._message_ids_seen:
        return False
    sender_id = int(message.get("sender_fbid") or 0)
    if not sender_id:
        raise ValueError("Instagram message has no sender ID")
    content = message.get("content") or {}
    text = message.get("text_body") or (
        content.get("text_body") if isinstance(content, dict) else None
    )
    attachments = message_attachments(message)
    if not text and not attachments:
        text = "[Unsupported Instagram message]"
    sender, carbon = await session._sender_for_item(record, SimpleNamespace(user_id=sender_id))
    timestamp = int(message.get("timestamp_ms") or 0)
    when = datetime.fromtimestamp(timestamp / 1000, UTC) if timestamp else None
    kwargs = {"when": when}
    replied = message.get("replied_to_message") or {}
    reply_id = message.get("replied_to_message_id") or replied.get("id")
    if reply_id:
        author = None
        reply_sender = int(replied.get("sender_fbid") or 0)
        if reply_sender == session.instagram_pk:
            if record.is_group:
                muc = await session.bookmarks.by_legacy_id(record.thread_id)
                author = await muc.get_user_participant(
                    occupant_id=session.participant_occupant_id(reply_sender),
                )
            else:
                author = "user"
        elif reply_sender:
            if record.is_group:
                muc = await session.bookmarks.by_legacy_id(record.thread_id)
                author = await muc.get_participant_by_legacy_id(reply_sender)
            else:
                author = await session.contacts.by_legacy_id(reply_sender)
        kwargs["reply_to"] = MessageReference(
            str(reply_id), author=author, body=replied.get("text_body") or None,
        )
    if isinstance(sender, Contact):
        kwargs["carbon"] = carbon
    if attachments:
        await sender.send_files(attachments, legacy_msg_id=message_id, body=text, **kwargs)
    else:
        sender.send_text(text, legacy_msg_id=message_id, **kwargs)
    session._remember_message_id(message_id)
    if timestamp:
        session._meta_message_times[message_id] = timestamp
        session._meta_message_threads[message_id] = record.thread_id
        if len(session._meta_message_times) > 1000:
            oldest = next(iter(session._meta_message_times))
            session._meta_message_times.pop(oldest)
            session._meta_message_threads.pop(oldest, None)
    return True


async def backfill(session: Any, thread_id: str) -> int:
    if config.CONTACT_HISTORY_LIMIT <= 0 or thread_id in session.history_synced_threads:
        return 0
    record = session._threads[thread_id]
    response = await session.meta_backend.call("get_thread", {"thread_id": record.chat_id})
    wrapped = response.get("get_slide_thread_nullable") or {}
    info = wrapped.get("as_ig_direct_thread")
    if not isinstance(info, dict) or not isinstance(info.get("slide_messages"), dict):
        raise ValueError("Instagram did not return thread history")
    page = info.get("slide_messages") or {}
    messages = [edge["node"] for edge in page.get("edges") or [] if edge.get("node")]
    seen_cursors = set()
    while len(messages) < config.CONTACT_HISTORY_LIMIT:
        page_info = page.get("page_info") or {}
        cursor = page_info.get("end_cursor")
        if not page_info.get("has_next_page") or not cursor:
            break
        if cursor in seen_cursors:
            raise ValueError("Instagram returned a repeated history cursor")
        seen_cursors.add(cursor)
        response = await session.meta_backend.call("paginate_messages", {
            "id": record.chat_id, "after": cursor, "first": 20,
            "__relay_internal__pv__IGDInitialMessagePageCountrelayprovider": 20,
        })
        wrapped = response.get("fetch__SlideThread") or {}
        page = (wrapped.get("as_ig_direct_thread") or {}).get("slide_messages")
        if not isinstance(page, dict):
            raise ValueError("Instagram did not return a history page")
        messages.extend(edge["node"] for edge in page.get("edges") or [] if edge.get("node"))
    messages.sort(key=lambda message: int(message.get("timestamp_ms") or 0))
    count = 0
    for message in messages[-config.CONTACT_HISTORY_LIMIT:]:
        count += await bridge_message(session, record, message)
    session._mark_history_synced(thread_id)
    return count


async def _listen_once(session: Any) -> bool:
    backend = session.meta_backend
    try:
        while True:
            event = await backend.next_event()
            if event.get("event") == "resnapshot_required":
                raise ResnapshotRequired(
                    "Instagram requires a fresh inbox snapshot; "
                    "automatic recovery is not implemented"
                )
            if event.get("event") == "auth_error":
                raise AuthenticationExpired("Instagram rejected the current session")
            if event.get("event") == "disconnected":
                session.send_gateway_status(
                    "Instagram realtime disconnected, retrying", show="away"
                )
                continue
            if event.get("event") == "connected":
                session.send_gateway_status("Instagram realtime connected", show="chat")
                continue
            if event.get("event") == "sequence":
                data = event.get("data") or {}
                seq_id = int(data.get("seq_id") or 0)
                timestamp = data.get("timestamp")
                if seq_id <= 0 or not timestamp or not event.get("event_id"):
                    raise ValueError("Instagram returned an invalid sequence checkpoint")
                session.legacy_module_data_set({
                    **session._module_data,
                    "meta_checkpoint": {
                        "seq_id": seq_id, "timestamp": timestamp,
                        "account_id": session.instagram_pk,
                    },
                })
                await backend.call("ack_event", {"event_id": event["event_id"]})
                continue
            if event.get("event") == "typing":
                data = event.get("data") or {}
                record = next((item for item in session._threads.values()
                               if item.igid == str(data.get("thread_id") or "")), None)
                if record is None:
                    continue
                user = next((item for item in record.users
                             if item.igid == str(data.get("sender_id") or "")), None)
                if user is None or user.pk == session.instagram_pk:
                    continue
                sender, _ = await session._sender_for_item(record, SimpleNamespace(user_id=user.pk))
                if data.get("activity_status"):
                    sender.composing()
                else:
                    sender.paused()
                continue
            if event.get("event") != "delta":
                continue
            delta = event.get("data") or {}
            kind = delta.get("type")
            data = delta.get("data") or {}
            if kind in (
                "SlideUQPPNoOpMutation", "SlideUQPPNotYetImplementedMutation",
                "SlideUQPPCreate1To1Thread", "SlideUQPPUserReachabilityStatus",
            ):
                continue
            event_thread = str(delta.get("thread_id") or "")
            record = next((item for item in session._threads.values() if event_thread in (
                item.thread_id, item.igid, item.chat_id,
            )), None)
            if record is None:
                await sync(session)
                record = next((item for item in session._threads.values() if event_thread in (
                    item.thread_id, item.igid, item.chat_id,
                )), None)
            if record is None:
                raise ValueError("Instagram event refers to an unknown thread")
            await session.wait_for_ready(timeout=30)
            if kind in ("SlideUQPPNewMessage", "SlideUQPPNewRavenMessage",
                        "SlideUQPPNewGenieMessage", "SlideUQPPAdminTextMessage"):
                await bridge_message(session, record, data.get("message") or {})
            elif kind == "SlideUQPPDeleteMessage" and data.get("message_id"):
                await session._bridge_item_remove(record, data["message_id"])
            elif kind == "SlideUQPPReadReceipt":
                receipt = data.get("read_receipt") or {}
                watermark = int(receipt.get("watermark_timestamp_ms") or 0)
                reader = int(receipt.get("participant_fbid") or 0)
                eligible = [
                    (timestamp, msg_id) for msg_id, timestamp in session._meta_message_times.items()
                    if timestamp <= watermark
                    and session._meta_message_threads.get(msg_id) == record.thread_id
                ]
                if reader and eligible:
                    await session._bridge_display_marker(record, max(eligible)[1], reader)
            elif kind == "SlideUQPPEditMessage" and data.get("message_id"):
                message_id = data["message_id"]
                recipient = await session._recipient_for_thread(record.thread_id)
                if isinstance(recipient, MUC):
                    sender = await session._author_for_group_message(recipient, message_id)
                    sender.correct(message_id, data.get("text_body") or "")
                else:
                    recipient.correct(
                        message_id, data.get("text_body") or "",
                        carbon=session._message_sent_by_user(recipient, message_id),
                    )
            elif kind in ("SlideUQPPCreateReaction", "SlideUQPPDeleteReaction"):
                reaction = data.get("reaction") or {}
                if data.get("message_id") and reaction.get("sender_fbid"):
                    item = SimpleNamespace(
                        item_id=data["message_id"], new_reaction=SimpleNamespace(
                            sender_id=int(reaction["sender_fbid"]),
                            emoji=reaction.get("reaction") or "",
                        ),
                    )
                    await session._bridge_reaction(
                        record, item, remove=kind == "SlideUQPPDeleteReaction",
                    )
                else:
                    raise ValueError("Instagram reaction is missing its sender or message")
            elif kind in (
                "SlideUQPPThreadName", "SlideUQPPThreadImage",
                "SlideUQPPParticipantLeftGroupThread",
                "SlideUQPPParticipantsAddedToGroupThread", "SlideUQPPGenericMapAdminsKeyMutation",
            ):
                await sync(session)
                if record.is_group:
                    muc = await session.bookmarks.by_legacy_id(record.thread_id)
                    await muc.update_info()
            elif kind in (
                "SlideUQPPMarkRead", "SlideUQPPIGMarkThreadUnread", "SlideUQPPUpdateThreadFolder",
                "SlideUQPPChangeMuteSettings", "SlideUQPPPinnedThread", "SlideUQPPPinUnpinMessage",
            ):
                pass
            else:
                raise ValueError(f"Unsupported Instagram event type: {kind}")
    except (ResnapshotRequired, AuthenticationExpired) as exc:
        session.log.warning("Instagram realtime stopped: %s", exc)
        session.send_gateway_status(str(exc), show="away")
        await backend.close()
        return False
    except Exception:
        session.log.exception("Instagram realtime event processing stopped")
        session.send_gateway_status("Instagram realtime disconnected", show="away")
        await backend.close()
        return True


async def listen(session: Any) -> None:
    delay = 5
    while not session._manual_disconnect:
        if not await _listen_once(session):
            return
        while not session._manual_disconnect:
            await asyncio.sleep(delay)
            try:
                await login(session)
                checkpoint = session._module_data.get("meta_checkpoint") or {}
                if checkpoint.get("account_id") != session.instagram_pk:
                    checkpoint = {}
                await session.meta_backend.call("connect", checkpoint)
            except Exception:
                session.log.warning("Failed to reconnect Instagram backend", exc_info=True)
                if session.meta_backend is not None:
                    await session.meta_backend.close()
                    session.meta_backend = None
                delay = min(delay * 2, 60)
            else:
                delay = 5
                break
