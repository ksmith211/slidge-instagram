from __future__ import annotations

import asyncio
import mimetypes
import re
import tempfile
from collections import deque
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from mauigpapi import AndroidAPI, AndroidMQTT, AndroidState
from mauigpapi.errors import (
    IGBad2FACodeError,
    IGChallengeError,
    IGLoginBadPasswordError,
    IGLoginInvalidCredentialsError,
    IGLoginInvalidUserError,
    IGLoginTwoFactorRequiredError,
    IGNotLoggedInError,
    IGResponseError,
)
from mauigpapi.mqtt import (
    Connect,
    Disconnect,
    GraphQLSubscription,
    NewSequenceID,
    SkywalkerSubscription,
)
from mauigpapi.types import (
    ActivityIndicatorData,
    BaseResponseUser,
    ChallengeStateResponse,
    MediaType,
    MessageSyncEvent,
    Operation,
    ReactionStatus,
    RealtimeDirectEvent,
    Thread,
    ThreadItem,
    ThreadItemType,
    ThreadRemoveEvent,
    ThreadSyncEvent,
    TypingStatus,
)
from PIL import Image, UnidentifiedImageError
from slidge import BaseSession, FormField, GatewayUser, SearchResult
from slidge.util.types import (
    LegacyAttachment,
    LinkPreview,
    Mention,
    MessageReference,
    PseudoPresenceShow,
    ResourceDict,
    Sender,
)
from slixmpp.exceptions import XMPPError

from . import config, meta_session
from .compat import upgrade_android_state
from .contact import Contact, Roster
from .group import MUC, Bookmarks, Participant

if TYPE_CHECKING:
    from slidge.util.types import AnyContact


Recipient = Contact | MUC
SenderEntity = Contact | Participant

URL_RE = re.compile(r"https?://[^\s]+")
NON_CODE_CHALLENGE_STEPS = frozenset({"delta_login_review"})


def _describe_challenge(challenge: ChallengeStateResponse | None) -> dict[str, Any]:
    step_name = None if challenge is None else challenge.step_name
    step_data = None if challenge is None else challenge.step_data
    action = None if challenge is None else challenge.action
    contact_point = None
    if step_data is not None:
        contact_point = step_data.contact_point or step_data.email

    if step_name == "delta_login_review":
        instructions = (
            "Instagram wants you to confirm this login in the Instagram app or on instagram.com. "
            "Approve it there, then run `challenge-code` again and leave the code blank to retry."
        )
    elif contact_point:
        instructions = (
            f"Instagram may send a verification code to {contact_point}. "
            "Check that inbox, then run `challenge-code`. "
            "If you approve the login inside Instagram instead, run `challenge-code` again "
            "and leave the code blank to retry."
        )
    elif step_name == "select_verify_method":
        instructions = (
            "Instagram is still setting up the verification method for this login. "
            "Check the Instagram app, email, and SMS for the next prompt, then run "
            "`challenge-code`. If you approve the login in-app, run `challenge-code` again "
            "and leave the code blank to retry."
        )
    else:
        instructions = (
            "Instagram is asking for additional verification. Check the Instagram app, "
            "your email inbox, and SMS for a suspicious-login prompt or verification code. "
            "Then run `challenge-code` with the code, or leave it blank to retry after "
            "approving the login elsewhere."
        )

    pending: dict[str, Any] = {
        "type": "challenge",
        "step_name": step_name,
        "instructions": instructions,
        "allow_retry_without_code": step_name in NON_CODE_CHALLENGE_STEPS or not contact_point,
    }
    if action:
        pending["action"] = action
    if contact_point:
        pending["contact_point"] = contact_point
    if step_data is not None and step_data.choice:
        pending["choice"] = step_data.choice
    return pending


class Session(BaseSession[str, Recipient]):
    xmpp: Any
    contacts: Roster
    bookmarks: Bookmarks

    def __init__(self, user: GatewayUser) -> None:
        super().__init__(user)
        self.state = self._load_state()
        self.client: AndroidAPI | None = None
        self.mqtt: AndroidMQTT | None = None
        self.current_user: BaseResponseUser | None = None
        self.username: str | None = None
        self.seq_id: int | None = cast(int | None, self._module_data.get("seq_id"))
        self.snapshot_at_ms: int | None = cast(int | None, self._module_data.get("snapshot_at_ms"))

        self._threads: dict[str, Thread] = {}
        self._users: dict[int, BaseResponseUser] = {}
        self._direct_threads: dict[int, str] = {}
        self._synced_inbox = False
        self._message_ids_seen: deque[str] = deque(maxlen=200)
        self._outgoing_client_contexts: deque[str] = deque(maxlen=200)
        self._listen_task: asyncio.Task[Any] | None = None
        self._mqtt_connected: asyncio.Future[None] | None = None
        self._manual_disconnect = False
        self.meta_backend = None
        self.native_login_backend = None
        self._meta_events_task = None
        self._meta_message_times = {}
        self._meta_message_threads = {}

    @property
    def _module_data(self) -> dict[str, Any]:
        return dict(cast(dict[str, Any] | None, self.user.legacy_module_data) or {})

    @property
    def pending_auth(self) -> dict[str, Any] | None:
        pending = self._module_data.get("pending_auth")
        return cast(dict[str, Any] | None, pending)

    @property
    def auth_inputs(self) -> dict[str, Any]:
        return cast(dict[str, Any], self._module_data.get("auth_inputs") or {})

    @property
    def history_synced_threads(self) -> set[str]:
        thread_ids = self._module_data.get("history_synced_threads") or []
        return {str(thread_id) for thread_id in cast(list[str], thread_ids)}

    @property
    def instagram_pk(self) -> int:
        if self.contacts.user_legacy_id is None:
            raise RuntimeError("Instagram user ID is not known yet")
        return cast(int, self.contacts.user_legacy_id)

    @property
    def user_display_name(self) -> str:
        return self.username or self.user_jid.node or "me"

    def participant_occupant_id(self, pk: int | None) -> str:
        if pk is None:
            return "ig-unknown"
        return f"ig-{pk}"

    def cache_user(self, user: BaseResponseUser) -> None:
        self._users[user.pk] = user
        if self.contacts.user_legacy_id is None and getattr(user, "pk", None) == getattr(
            self.current_user, "pk", None
        ):
            self.contacts.user_legacy_id = user.pk

    def get_cached_user(self, pk: int) -> BaseResponseUser | None:
        return self._users.get(pk)

    def display_name(self, user: BaseResponseUser) -> str:
        if user.full_name and user.full_name != user.username:
            return f"{user.full_name} (@{user.username})"
        return f"@{user.username}"

    def format_contact_name(self, user: BaseResponseUser | None, legacy_id: int) -> str:
        if user is None:
            return f"Instagram user {legacy_id}"
        return self.display_name(user)

    def format_thread_name(self, thread: Thread) -> str:
        if not self.thread_is_group(thread):
            counterpart = self.get_dm_counterpart(thread)
            if counterpart is not None:
                return self.display_name(counterpart)
        if thread.thread_title:
            return thread.thread_title
        return f"Instagram thread {thread.thread_id}"

    def get_thread_avatar(self, thread: Thread) -> tuple[str | None, str | None]:
        if not thread.thread_image:
            return None, None
        best = thread.thread_image.best_image
        if best is None:
            return None, None
        return best.url, str(thread.thread_image.id)

    def iter_dm_contacts(self) -> list[BaseResponseUser]:
        users: list[BaseResponseUser] = []
        for user_pk in sorted(self._direct_threads):
            user = self._users.get(user_pk)
            if user is not None:
                users.append(user)
        return users

    def iter_group_threads(self) -> list[Thread]:
        return [thread for thread in self._threads.values() if self.thread_is_group(thread)]

    def get_dm_counterpart(self, thread: Thread) -> BaseResponseUser | None:
        if thread.is_group:
            return None
        others = [user for user in thread.users if user.pk != self.instagram_pk]
        if len(others) != 1:
            return None
        return others[0]

    def thread_is_group(self, thread: Thread) -> bool:
        if thread.is_group:
            return True
        return self.get_dm_counterpart(thread) is None

    def _load_state(self) -> AndroidState:
        serialized = self._module_data.get("state")
        if serialized:
            return cast(AndroidState, upgrade_android_state(AndroidState.deserialize(serialized)))

        state = AndroidState()
        username = (self.user.registration_form.get("username") or self.user_jid.bare).strip()
        state.device.generate(f"{self.user_jid.bare}:{username}")
        return cast(AndroidState, upgrade_android_state(state))

    def _persist_module_data(self, **updates: Any) -> None:
        data = self._module_data
        data.update(updates)
        if self.state is not None:
            data["state"] = self.state.serialize()
        if self.seq_id is not None:
            data["seq_id"] = self.seq_id
        else:
            data.pop("seq_id", None)
        if self.snapshot_at_ms is not None:
            data["snapshot_at_ms"] = self.snapshot_at_ms
        else:
            data.pop("snapshot_at_ms", None)
        self.legacy_module_data_set(data)

    def _set_pending_auth(self, pending: dict[str, Any] | None) -> None:
        data = self._module_data
        if pending is None:
            data.pop("pending_auth", None)
        else:
            data["pending_auth"] = pending
        self.legacy_module_data_set(data)

    def _set_auth_inputs(self, inputs: dict[str, Any] | None) -> None:
        data = self._module_data
        if inputs:
            data["auth_inputs"] = inputs
        else:
            data.pop("auth_inputs", None)
        self.legacy_module_data_set(data)

    def _set_history_synced_threads(self, thread_ids: set[str]) -> None:
        data = self._module_data
        if thread_ids:
            data["history_synced_threads"] = sorted(thread_ids)
        else:
            data.pop("history_synced_threads", None)
        self.legacy_module_data_set(data)

    def _mark_history_synced(self, thread_id: str) -> None:
        thread_ids = self.history_synced_threads
        if thread_id in thread_ids:
            return
        thread_ids.add(thread_id)
        self._set_history_synced_threads(thread_ids)

    def store_two_factor_input(self, code: str, is_totp: bool) -> None:
        inputs = self.auth_inputs
        inputs["two_factor_code"] = code
        inputs["two_factor_is_totp"] = is_totp
        self._set_auth_inputs(inputs)

    def store_challenge_input(self, code: str) -> None:
        inputs = self.auth_inputs
        inputs["challenge_code"] = code
        self._set_auth_inputs(inputs)

    def clear_challenge_input(self) -> None:
        self._pop_auth_input("challenge_code", None)

    def _pop_auth_input(self, key: str, default: Any = None) -> Any:
        inputs = self.auth_inputs
        value = inputs.pop(key, default)
        self._set_auth_inputs(inputs)
        return value

    async def request_two_factor_sms(self) -> None:
        pending = self.pending_auth
        if not pending or pending.get("type") != "two_factor":
            raise ValueError("No pending Instagram 2FA login exists.")
        if not pending.get("sms_available"):
            raise ValueError("Instagram did not offer SMS for the current login attempt.")

        api = self._new_api()
        try:
            await api.send_two_factor_login_sms(
                pending["username"],
                identifier=pending["identifier"],
            )
        finally:
            await api.http.close()

    async def login(self) -> str:
        if (self.user.registration_form.get("cookies")
                or self.user.registration_form.get("login_mode") == "native"):
            if (self.user.registration_form.get("login_mode") == "native"
                    and not self._module_data.get("meta_session")):
                raise XMPPError(
                    "not-authorized", "Use the `instagram-login` command to complete sign-in."
                )
            if self.meta_backend is not None:
                await self.logout()
            self._manual_disconnect = False
            result = await meta_session.login(self)
            try:
                checkpoint = self._module_data.get("meta_checkpoint") or {}
                if checkpoint.get("account_id") != self.instagram_pk:
                    checkpoint = {}
                await self.meta_backend.call("connect", checkpoint)
                self._meta_events_task = self.create_task(
                    meta_session.listen(self), name="instagram-meta-events"
                )
            except Exception:
                await self.meta_backend.close()
                self.meta_backend = None
                raise
            return result
        if self.client is not None:
            await self.logout()

        self._manual_disconnect = False
        api = self._new_api()
        keep_api = False
        try:
            user = await self._authenticate(api)
            self.client = api
            self.current_user = user
            self.username = user.username
            self.contacts.user_legacy_id = user.pk
            self.cache_user(user)
            keep_api = True

            await self.sync_inbox(force=True)
            self._install_mqtt()
            self._start_listen()
            if self._mqtt_connected is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(self._mqtt_connected), timeout=20)
                except TimeoutError:
                    self.log.warning("Timed out waiting for Instagram MQTT connect")
            return f"Connected as @{user.username}"
        finally:
            self._persist_module_data()
            if not keep_api:
                await api.http.close()

    async def logout(self) -> None:
        self._manual_disconnect = True
        if self.native_login_backend is not None:
            await self.native_login_backend.close()
            self.native_login_backend = None
        if self._meta_events_task is not None:
            self._meta_events_task.cancel()
            self._meta_events_task = None
        if self.meta_backend is not None:
            try:
                saved = await self.meta_backend.call("get_session")
                self.legacy_module_data_set({**self._module_data, "meta_session": saved})
            except Exception:
                self.log.warning("Failed to save Instagram session on logout", exc_info=True)
            await self.meta_backend.close()
            self.meta_backend = None
        if self.mqtt is not None:
            self.mqtt.disconnect()
        if self._listen_task is not None:
            self._listen_task.cancel()
            self._listen_task = None
        self.mqtt = None
        if self.client is not None:
            await self.client.http.close()
            self.client = None
        self.logged = False

    async def forget_auth(self) -> None:
        await self.logout()
        self.current_user = None
        self.username = None
        self.seq_id = None
        self.snapshot_at_ms = None
        self._threads.clear()
        self._users.clear()
        self._direct_threads.clear()
        self._synced_inbox = False
        self.state = AndroidState()
        username = (self.user.registration_form.get("username") or self.user_jid.bare).strip()
        self.state.device.generate(f"{self.user_jid.bare}:{username}")
        self.state = cast(AndroidState, upgrade_android_state(self.state))
        self.legacy_module_data_clear()

    def _new_api(self) -> AndroidAPI:
        self.state = cast(AndroidState, upgrade_android_state(self.state))
        return AndroidAPI(self.state, log=self.log.getChild("api"))

    def _install_mqtt(self) -> None:
        self.mqtt = AndroidMQTT(
            self.state,
            log=self.log.getChild("mqtt"),
            mqtt_keepalive=config.MQTT_KEEPALIVE,
        )
        self.mqtt.add_event_handler(Connect, self.on_connect)
        self.mqtt.add_event_handler(Disconnect, self.on_disconnect)
        self.mqtt.add_event_handler(NewSequenceID, self.update_seq_id)
        self.mqtt.add_event_handler(MessageSyncEvent, self.handle_message)
        self.mqtt.add_event_handler(ThreadSyncEvent, self.handle_thread_sync)
        self.mqtt.add_event_handler(ThreadRemoveEvent, self.handle_thread_remove)
        self.mqtt.add_event_handler(RealtimeDirectEvent, self.handle_rtd)

    def _start_listen(self) -> None:
        if self.mqtt is None or self._listen_task is not None:
            return
        self._mqtt_connected = self.xmpp.loop.create_future()
        self._listen_task = self.create_task(self._listen_loop(), name="instagram-listen")

    async def _listen_loop(self) -> None:
        assert self.mqtt is not None
        try:
            if self.seq_id is None or self.snapshot_at_ms is None:
                await self.sync_inbox(force=True)

            while not self._manual_disconnect:
                try:
                    await self.mqtt.listen(
                        graphql_subs={GraphQLSubscription.direct_typing(self.state.user_id)},
                        skywalker_subs={SkywalkerSubscription.direct_sub(self.state.user_id)},
                        seq_id=self.seq_id or 0,
                        snapshot_at_ms=self.snapshot_at_ms or 0,
                    )
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.log.warning("Instagram MQTT listener failed, retrying", exc_info=exc)
                    if self._mqtt_connected is not None and not self._mqtt_connected.done():
                        self._mqtt_connected.set_exception(exc)
                    if not await self._recover_after_disconnect(exc):
                        return
                    await asyncio.sleep(5)
        finally:
            self._listen_task = None
            if self._manual_disconnect:
                self._mqtt_connected = None

    async def _recover_after_disconnect(self, exc: Exception) -> bool:
        if self.client is None:
            return False
        self.send_gateway_status("Instagram realtime disconnected, retrying...", show="away")
        try:
            user = await self.client.current_user()
        except (IGNotLoggedInError, IGChallengeError) as auth_exc:
            self.send_gateway_message(
                f"Instagram login expired: {auth_exc}. Use the built-in `re-login` command."
            )
            self.logged = False
            return False
        except Exception:
            self.log.warning("Failed to verify Instagram session after disconnect", exc_info=exc)
            return True
        else:
            self.current_user = user.user
            self.username = user.user.username
            self.cache_user(user.user)
            return True

    async def _authenticate(self, api: AndroidAPI) -> BaseResponseUser:
        username = (self.user.registration_form.get("username") or "").strip()
        password = self.user.registration_form.get("password") or ""
        supplied_2fa = cast(str | None, self.auth_inputs.get("two_factor_code")) or (
            self.user.registration_form.get("two_factor_code") or ""
        ).strip()
        supplied_2fa_is_totp = bool(
            self.auth_inputs.get(
                "two_factor_is_totp",
                (self.user.registration_form.get("two_factor_method") or "totp") != "sms",
            )
        )
        supplied_challenge = cast(str | None, self.auth_inputs.get("challenge_code"))

        try:
            return (await api.current_user()).user
        except IGNotLoggedInError:
            pass
        except IGChallengeError as exc:
            return await self._resolve_challenge(api, exc, supplied_challenge)
        except IGResponseError as exc:
            self.log.warning(
                "Instagram current-user preflight failed; retrying login", exc_info=exc
            )

        pending = self.pending_auth
        if pending and pending.get("type") == "two_factor" and supplied_2fa:
            await self._submit_two_factor(
                api, username, pending["identifier"], supplied_2fa, supplied_2fa_is_totp
            )
            try:
                user = await api.current_user()
            except IGChallengeError as exc:
                return await self._resolve_challenge(api, exc, supplied_challenge)
            self._set_pending_auth(None)
            self._set_auth_inputs(None)
            return user.user

        await api.get_mobile_config()
        try:
            await api.login(username, password)
        except IGLoginTwoFactorRequiredError as exc:
            info = exc.body.two_factor_info
            self._set_pending_auth(
                {
                    "type": "two_factor",
                    "username": username,
                    "identifier": info.two_factor_identifier,
                    "sms_available": info.sms_two_factor_on,
                    "totp_available": info.totp_two_factor_on,
                }
            )
            if not supplied_2fa:
                raise XMPPError(
                    "not-authorized",
                    "Instagram requires two-factor authentication. Use the `2fa` command.",
                ) from exc
            await self._submit_two_factor(
                api, username, info.two_factor_identifier, supplied_2fa, supplied_2fa_is_totp
            )
        except (IGLoginBadPasswordError, IGLoginInvalidCredentialsError) as exc:
            raise XMPPError(
                "not-authorized",
                "Instagram rejected the username or password.",
            ) from exc
        except IGLoginInvalidUserError as exc:
            raise XMPPError("item-not-found", "Instagram username not found.") from exc
        except IGChallengeError as exc:
            return await self._resolve_challenge(api, exc, supplied_challenge)

        try:
            user = await api.current_user()
        except IGChallengeError as exc:
            return await self._resolve_challenge(api, exc, supplied_challenge)
        self._set_pending_auth(None)
        self._set_auth_inputs(None)
        return user.user

    async def _submit_two_factor(
        self, api: AndroidAPI, username: str, identifier: str, code: str, is_totp: bool
    ) -> None:
        try:
            await api.two_factor_login(
                username, code=code, identifier=identifier, is_totp=is_totp
            )
        except (IGBad2FACodeError, IGResponseError) as exc:
            self._pop_auth_input("two_factor_code", None)
            self._pop_auth_input("two_factor_is_totp", None)
            raise XMPPError("not-authorized", f"Instagram rejected the 2FA code: {exc}") from exc

    async def _resolve_challenge(
        self,
        api: AndroidAPI,
        exc: IGChallengeError,
        supplied_code: str | None,
    ) -> BaseResponseUser:
        self.log.debug("Instagram challenge body: %s", exc.body.serialize())
        try:
            await api.challenge_auto(reset=True)
        except Exception:
            self.log.debug("Automatic Instagram challenge recovery failed", exc_info=True)

        if supplied_code:
            try:
                await api.challenge_send_security_code(supplied_code)
                user = await api.current_user()
            except Exception as challenge_exc:
                self.clear_challenge_input()
                raise XMPPError(
                    "not-authorized",
                    f"Instagram rejected the challenge code: {challenge_exc}",
                ) from challenge_exc
            else:
                self._set_pending_auth(None)
                self._set_auth_inputs(None)
                return user.user

        try:
            user = await api.current_user()
        except IGChallengeError:
            challenge = api.state.challenge
            if challenge is None:
                try:
                    challenge = await api.challenge_get_state()
                except Exception:
                    self.log.debug("Fetching Instagram challenge state failed", exc_info=True)
            pending = _describe_challenge(challenge)
            self._set_pending_auth(pending)
            raise XMPPError(
                "not-authorized",
                pending["instructions"],
            ) from exc
        else:
            self._set_pending_auth(None)
            return user.user

    def _cache_thread(self, thread: Thread) -> None:
        self._threads[thread.thread_id] = thread
        for user in thread.users:
            self.cache_user(user)
        counterpart = self.get_dm_counterpart(thread)
        if counterpart is not None:
            self._direct_threads[counterpart.pk] = thread.thread_id

    async def sync_inbox(self, force: bool = False) -> list[Thread]:
        if self.meta_backend is not None:
            if self._synced_inbox and not force:
                return list(self._threads.values())
            return await meta_session.sync(self)
        if self.client is None:
            raise XMPPError("not-authorized", "You are not logged in to Instagram.")

        if self._synced_inbox and not force:
            return list(self._threads.values())

        async with self.lock("sync-inbox"):
            resp = await self.client.get_inbox(
                limit=config.INITIAL_INBOX_LIMIT,
                message_limit=config.INITIAL_THREAD_MESSAGE_LIMIT,
            )
            if resp.viewer is not None:
                self.cache_user(resp.viewer)
                self.contacts.user_legacy_id = resp.viewer.pk
                if self.current_user is None:
                    self.current_user = resp.viewer
                self.username = resp.viewer.username
            if resp.seq_id is not None:
                self.seq_id = resp.seq_id
            if resp.snapshot_at_ms is not None:
                self.snapshot_at_ms = resp.snapshot_at_ms
            if resp.inbox is not None:
                for thread in resp.inbox.threads:
                    self._cache_thread(thread)
            self._synced_inbox = True
            self._persist_module_data()

        return list(self._threads.values())

    async def full_resync(self) -> dict[str, int]:
        await self.sync_inbox(force=True)
        with self.xmpp.store.session() as orm:
            await self.contacts._fill(orm)
        if self.xmpp.GROUPS:
            await self.bookmarks.fill()
        return {
            "threads": len(self._threads),
            "direct_contacts": len(self._direct_threads),
            "groups": len(self.iter_group_threads()),
        }

    async def ensure_thread(self, thread_id: str) -> Thread:
        thread = self._threads.get(thread_id)
        if thread is not None:
            return thread
        if self.client is None:
            raise XMPPError("not-authorized", "You are not logged in to Instagram.")
        resp = await self.client.get_thread(thread_id)
        self._cache_thread(resp.thread)
        return resp.thread

    async def backfill_contact_history(self, legacy_user_id: int) -> int:
        thread_id = self._direct_threads.get(legacy_user_id)
        if thread_id is None:
            return 0
        return await self.backfill_thread_history(thread_id)

    async def backfill_thread_history(self, thread_id: str) -> int:
        if getattr(self, "meta_backend", None) is not None:
            return await meta_session.backfill(self, thread_id)
        if self.client is None or config.CONTACT_HISTORY_LIMIT <= 0:
            return 0
        if thread_id in self.history_synced_threads:
            return 0

        try:
            resp = await self.client.get_thread(thread_id, limit=config.CONTACT_HISTORY_LIMIT)
        except Exception:
            self.log.warning("Failed to fetch Instagram history for %s", thread_id, exc_info=True)
            return 0

        self._cache_thread(resp.thread)
        count = 0
        items = sorted(resp.thread.items, key=lambda item: self._message_when(item))
        for item in items:
            if item.item_id is None or item.item_id in self._message_ids_seen:
                continue
            try:
                self._remember_message_id(item.item_id)
                await self._bridge_item_add(resp.thread, item)
            except Exception:
                self.log.warning(
                    "Failed to backfill Instagram item %s in %s",
                    item.item_id,
                    thread_id,
                    exc_info=True,
                )
            else:
                count += 1

        self._mark_history_synced(thread_id)
        return count

    async def _recipient_for_thread(self, thread_id: str) -> Recipient:
        thread = await self.ensure_thread(thread_id)
        if self.thread_is_group(thread):
            return await self.bookmarks.by_legacy_id(thread.thread_id)
        counterpart = self.get_dm_counterpart(thread)
        if counterpart is None:
            return await self.bookmarks.by_legacy_id(thread.thread_id)
        contact = await self.contacts.by_legacy_id(counterpart.pk)
        await contact.refresh_from_user(counterpart)
        return contact

    async def _sender_for_item(self, thread: Thread, item: ThreadItem) -> tuple[SenderEntity, bool]:
        if self.thread_is_group(thread):
            muc = cast(MUC, await self.bookmarks.by_legacy_id(thread.thread_id))
            if item.user_id == self.instagram_pk:
                participant = await muc.get_user_participant(
                    occupant_id=self.participant_occupant_id(self.instagram_pk)
                )
                return participant, False
            if item.user_id is None:
                raise XMPPError("item-not-found", "Instagram message sender is unknown.")
            participant = await muc.get_participant_by_legacy_id(
                item.user_id,
                occupant_id=self.participant_occupant_id(item.user_id),
            )
            return participant, False

        counterpart = self.get_dm_counterpart(thread)
        if counterpart is None:
            muc = cast(MUC, await self.bookmarks.by_legacy_id(thread.thread_id))
            participant = await muc.get_user_participant(
                occupant_id=self.participant_occupant_id(self.instagram_pk)
            )
            return participant, False
        contact = await self.contacts.by_legacy_id(counterpart.pk)
        await contact.refresh_from_user(counterpart)
        return contact, item.user_id == self.instagram_pk

    async def _reply_reference(
        self,
        thread: Thread,
        reply_item: ThreadItem | None,
    ) -> MessageReference[str] | None:
        if reply_item is None or not reply_item.item_id:
            return None
        author: SenderEntity | str | None = None
        if reply_item.user_id == self.instagram_pk:
            if self.thread_is_group(thread):
                muc = cast(MUC, await self.bookmarks.by_legacy_id(thread.thread_id))
                author = await muc.get_user_participant(
                    occupant_id=self.participant_occupant_id(self.instagram_pk)
                )
            else:
                author = "user"
        elif reply_item.user_id is not None:
            if self.thread_is_group(thread):
                muc = cast(MUC, await self.bookmarks.by_legacy_id(thread.thread_id))
                author = await muc.get_participant_by_legacy_id(
                    reply_item.user_id,
                    occupant_id=self.participant_occupant_id(reply_item.user_id),
                )
            else:
                author = await self.contacts.by_legacy_id(reply_item.user_id)
        return MessageReference(
            reply_item.item_id,
            author=author,
            body=self._message_body(reply_item),
        )

    async def _attachments_for_item(self, item: ThreadItem) -> list[LegacyAttachment]:
        attachments: list[LegacyAttachment] = []
        if item.media is not None:
            attachments.extend(
                self._attachments_from_regular_media(item.item_id or "media", item.media)
            )
        elif item.visual_media is not None:
            media = item.visual_media.media
            if hasattr(media, "id"):
                attachments.extend(
                    self._attachments_from_regular_media(item.item_id or "visual", cast(Any, media))
                )
        elif item.media_share is not None:
            attachments.extend(
                self._attachments_from_regular_media(item.item_id or "share", item.media_share)
            )
        elif item.direct_media_share is not None:
            attachments.extend(
                self._attachments_from_regular_media(
                    item.item_id or "direct-share",
                    item.direct_media_share.media,
                )
            )
        elif item.reel_share is not None and hasattr(item.reel_share.media, "id"):
            attachments.extend(
                self._attachments_from_regular_media(
                    item.item_id or "reel-share",
                    cast(Any, item.reel_share.media),
                )
            )
        elif item.story_share is not None and hasattr(item.story_share.media, "id"):
            attachments.extend(
                self._attachments_from_regular_media(
                    item.item_id or "story-share",
                    cast(Any, item.story_share.media),
                )
            )
        elif item.clip is not None:
            attachments.extend(
                self._attachments_from_regular_media(item.item_id or "clip", item.clip.clip)
            )
        elif item.felix_share is not None and item.felix_share.video is not None:
            attachments.extend(
                self._attachments_from_regular_media(
                    item.item_id or "felix",
                    item.felix_share.video,
                )
            )
        elif item.voice_media is not None:
            voice = item.voice_media.media
            attachments.append(
                LegacyAttachment(
                    url=voice.audio.audio_src,
                    name=f"{item.item_id or voice.id}.m4a",
                    content_type="audio/mp4",
                    legacy_file_id=voice.id,
                )
            )
        elif (
            item.animated_media is not None and item.animated_media.images.fixed_height is not None
        ):
            anim = item.animated_media.images.fixed_height
            url = anim.mp4 or anim.url or anim.webp
            content_type = "video/mp4" if anim.mp4 else "image/webp"
            suffix = ".mp4" if anim.mp4 else ".webp"
            attachments.append(
                LegacyAttachment(
                    url=url,
                    name=f"{item.item_id or item.animated_media.id}{suffix}",
                    content_type=content_type,
                    legacy_file_id=item.animated_media.id,
                )
            )
        return attachments

    def _attachments_from_regular_media(
        self, fallback_id: str, media: Any
    ) -> list[LegacyAttachment]:
        attachments: list[LegacyAttachment] = []
        carousel = getattr(media, "carousel_media", None)
        if carousel:
            for index, part in enumerate(carousel, start=1):
                attachments.extend(
                    self._attachments_from_regular_media(f"{fallback_id}-{index}", part)
                )
            return attachments

        media_id = getattr(media, "id", fallback_id)
        media_type = getattr(media, "media_type", None)
        if media_type == MediaType.IMAGE:
            best_image = getattr(media, "best_image", None)
            if best_image is not None:
                attachments.append(
                    LegacyAttachment(
                        url=best_image.url,
                        name=f"{media_id}.jpg",
                        content_type="image/jpeg",
                        legacy_file_id=media_id,
                    )
                )
            return attachments

        best_video = getattr(media, "best_video", None)
        best_video = best_video() if callable(best_video) else best_video
        if best_video is not None:
            attachments.append(
                LegacyAttachment(
                    url=best_video.url,
                    name=f"{media_id}.mp4",
                    content_type="video/mp4",
                    legacy_file_id=media_id,
                )
            )
        return attachments

    def _message_body(self, item: ThreadItem) -> str | None:
        if item.text:
            return item.text
        if item.like:
            return item.like
        if item.link and item.link.link_context:
            if item.link.text:
                return f"{item.link.text}\n{item.link.link_context.link_url}"
            return item.link.link_context.link_url
        if item.action_log:
            return item.action_log.description
        if item.placeholder and item.placeholder.message:
            return item.placeholder.message
        if item.media and getattr(item.media, "caption", None):
            caption = getattr(item.media.caption, "text", None)
            if caption:
                return caption
        if item.profile:
            return f"Instagram profile: @{item.profile.username}"
        if item.location:
            parts = [item.location.name]
            if item.location.address:
                parts.append(item.location.address)
            return "\n".join(parts)
        if item.reel_share and item.reel_share.text:
            return item.reel_share.text
        if item.story_share and item.story_share.text:
            return item.story_share.text
        if item.direct_media_share and item.direct_media_share.text:
            return item.direct_media_share.text
        if item.felix_share and item.felix_share.text:
            return item.felix_share.text
        xma = (
            item.xma_media_share
            or item.xma_story_share
            or item.xma_reel_share
            or item.xma_reel_mention
            or item.xma_clip
            or item.generic_xma
            or item.avatar_sticker
        )
        if xma:
            parts = [
                xma[0].header_title_text or "",
                xma[0].title_text or "",
                xma[0].subtitle_text or "",
                xma[0].caption_body_text or "",
                xma[0].target_url or "",
            ]
            body = "\n".join(part for part in parts if part)
            if body:
                return body
        return None

    def _body_urls(self, text: str) -> list[str] | None:
        urls = URL_RE.findall(text)
        return urls or None

    def _message_when(self, item: ThreadItem) -> datetime:
        return datetime.fromtimestamp(item.timestamp_ms / 1000, tz=UTC)

    def _mark_outgoing_context(self, context_id: str | None) -> None:
        if context_id:
            self._outgoing_client_contexts.appendleft(context_id)

    def _is_echo(self, item: ThreadItem) -> bool:
        if item.client_context and item.client_context in self._outgoing_client_contexts:
            return True
        if item.link and item.link.client_context in self._outgoing_client_contexts:
            return True
        if item.item_id and item.item_id in self._message_ids_seen:
            return True
        return False

    def _remember_message_id(self, item_id: str | None) -> None:
        if item_id:
            self._message_ids_seen.appendleft(item_id)

    def _message_sent_by_user(self, recipient: Recipient, legacy_msg_id: str) -> bool:
        stored_id = recipient.stored.id
        if stored_id is None:
            return False
        with self.xmpp.store.session() as orm:
            return bool(
                self.xmpp.store.id_map.was_sent_by_user(
                    orm,
                    stored_id,
                    legacy_msg_id,
                    recipient.is_group,
                )
            )

    async def _author_for_group_message(self, muc: MUC, legacy_msg_id: str) -> Participant:
        for archived in muc.get_archived_messages(legacy_msg_id):
            occupant_id = archived.occupant_id
            if occupant_id == self.participant_occupant_id(self.instagram_pk):
                return await muc.get_user_participant(occupant_id=occupant_id)
            if occupant_id.startswith("ig-"):
                try:
                    author_pk = int(occupant_id.removeprefix("ig-"))
                except ValueError:
                    break
                return await muc.get_participant_by_legacy_id(
                    author_pk,
                    occupant_id=occupant_id,
                )
            break
        return await muc.get_user_participant(
            occupant_id=self.participant_occupant_id(self.instagram_pk)
        )

    async def _bridge_item_add(self, thread: Thread, item: ThreadItem) -> None:
        sender, carbon = await self._sender_for_item(thread, item)
        body = self._message_body(item)
        attachments = await self._attachments_for_item(item)
        reply_to = await self._reply_reference(thread, item.replied_to_message)
        when = self._message_when(item)

        if attachments:
            kwargs = {"reply_to": reply_to, "when": when}
            if isinstance(sender, Contact):
                kwargs["carbon"] = carbon
            await sender.send_files(
                attachments,
                legacy_msg_id=item.item_id,
                body=body,
                **kwargs,
            )
            return

        if body is None:
            body = (
                "Unsupported Instagram message type: "
                f"{item.item_type.value if item.item_type else 'unknown'}"
            )

        kwargs = {"reply_to": reply_to, "when": when}
        if isinstance(sender, Contact):
            kwargs["carbon"] = carbon
        sender.send_text(body, legacy_msg_id=item.item_id, **kwargs)

    async def _bridge_item_replace(self, thread: Thread, item: ThreadItem) -> None:
        if item.item_id is None:
            return
        sender, carbon = await self._sender_for_item(thread, item)
        body = self._message_body(item)
        attachments = await self._attachments_for_item(item)
        reply_to = await self._reply_reference(thread, item.replied_to_message)
        when = self._message_when(item)

        if item.has_seen:
            await self._bridge_display_marker(thread, item.item_id, item.has_seen)

        if attachments:
            kwargs = {"reply_to": reply_to, "when": when, "correction": True}
            if isinstance(sender, Contact):
                kwargs["carbon"] = carbon
            await sender.send_files(
                attachments,
                legacy_msg_id=item.item_id,
                body=body,
                **kwargs,
            )
            return

        if body:
            kwargs = {"when": when, "reply_to": reply_to}
            if isinstance(sender, Contact):
                kwargs["carbon"] = carbon
            sender.correct(item.item_id, body, **kwargs)

    async def _bridge_display_marker(self, thread: Thread, item_id: str, seen_by: int) -> None:
        if self.thread_is_group(thread):
            muc = cast(MUC, await self.bookmarks.by_legacy_id(thread.thread_id))
            if seen_by == self.instagram_pk:
                participant = await muc.get_user_participant(
                    occupant_id=self.participant_occupant_id(self.instagram_pk)
                )
            else:
                participant = await muc.get_participant_by_legacy_id(
                    seen_by,
                    occupant_id=self.participant_occupant_id(seen_by),
                )
            participant.displayed(item_id)
            return

        counterpart = self.get_dm_counterpart(thread)
        if counterpart is None:
            return
        contact = await self.contacts.by_legacy_id(counterpart.pk)
        await contact.refresh_from_user(counterpart)
        contact.displayed(item_id, carbon=seen_by == self.instagram_pk)

    async def _bridge_item_remove(self, thread: Thread, item_id: str) -> None:
        recipient = await self._recipient_for_thread(thread.thread_id)
        if isinstance(recipient, MUC):
            author = await self._author_for_group_message(recipient, item_id)
            author.retract(item_id)
            return
        recipient.retract(item_id, carbon=self._message_sent_by_user(recipient, item_id))

    async def _bridge_reaction(self, thread: Thread, item: ThreadItem, remove: bool) -> None:
        if item.new_reaction is None or item.item_id is None or item.new_reaction.sender_id is None:
            return
        sender_id = item.new_reaction.sender_id
        emoji = item.new_reaction.emoji or ""
        emojis = [] if remove else [emoji]
        if self.thread_is_group(thread):
            muc = cast(MUC, await self.bookmarks.by_legacy_id(thread.thread_id))
            if sender_id == self.instagram_pk:
                sender = await muc.get_user_participant(
                    occupant_id=self.participant_occupant_id(self.instagram_pk)
                )
            else:
                sender = await muc.get_participant_by_legacy_id(
                    sender_id,
                    occupant_id=self.participant_occupant_id(sender_id),
                )
            sender.react(item.item_id, emojis)
            return

        counterpart = self.get_dm_counterpart(thread)
        if counterpart is None:
            return
        contact = await self.contacts.by_legacy_id(counterpart.pk)
        await contact.refresh_from_user(counterpart)
        contact.react(item.item_id, emojis, carbon=sender_id == self.instagram_pk)

    async def on_connect(self, _evt: Connect) -> None:
        if self._mqtt_connected is not None and not self._mqtt_connected.done():
            self._mqtt_connected.set_result(None)
        if self.logged:
            self.send_gateway_status(f"Connected as @{self.user_display_name}", show="chat")

    async def on_disconnect(self, evt: Disconnect) -> None:
        if self._manual_disconnect:
            return
        self.send_gateway_status(f"Instagram disconnected: {evt.reason}", show="away")

    async def update_seq_id(self, evt: NewSequenceID) -> None:
        self.seq_id = evt.seq_id
        self.snapshot_at_ms = evt.snapshot_at_ms
        self._persist_module_data()

    async def handle_message(self, evt: MessageSyncEvent) -> None:
        await self.wait_for_ready(timeout=30)
        item = evt.message
        if item.thread_id is None:
            return
        thread = await self.ensure_thread(item.thread_id)
        if item.is_thread_image and self.thread_is_group(thread):
            muc = await self.bookmarks.by_legacy_id(thread.thread_id)
            await muc.update_info()

        if item.new_reaction is not None:
            await self._bridge_reaction(thread, item, remove=item.op == Operation.REMOVE)
            return
        if self._is_echo(item) and item.op == Operation.ADD:
            return

        if item.op == Operation.ADD:
            self._remember_message_id(item.item_id)
            await self._bridge_item_add(thread, item)
        elif item.op == Operation.REMOVE and item.item_id is not None:
            await self._bridge_item_remove(thread, item.item_id)
        elif item.op == Operation.REPLACE:
            await self._bridge_item_replace(thread, item)

    async def handle_thread_sync(self, evt: ThreadSyncEvent) -> None:
        await self.wait_for_ready(timeout=30)
        self._cache_thread(evt)
        if self.thread_is_group(evt):
            muc = await self.bookmarks.by_legacy_id(evt.thread_id)
            await muc.update_info()
            await muc.add_to_bookmarks()
            return
        counterpart = self.get_dm_counterpart(evt)
        if counterpart is None:
            return
        contact = await self.contacts.by_legacy_id(counterpart.pk)
        await contact.refresh_from_user(counterpart)
        await contact.add_to_roster()

    async def handle_thread_remove(self, evt: ThreadRemoveEvent) -> None:
        thread = self._threads.pop(evt.thread_id, None)
        if thread is not None:
            counterpart = self.get_dm_counterpart(thread)
            if counterpart is not None:
                self._direct_threads.pop(counterpart.pk, None)

    async def handle_rtd(self, evt: RealtimeDirectEvent) -> None:
        if not isinstance(evt.value, ActivityIndicatorData):
            return
        if evt.thread_id is None:
            return
        await self.wait_for_ready(timeout=30)
        thread = await self.ensure_thread(evt.thread_id)
        sender_id = int(evt.value.sender_id)
        if sender_id == self.instagram_pk:
            return

        if self.thread_is_group(thread):
            muc = cast(MUC, await self.bookmarks.by_legacy_id(thread.thread_id))
            sender = await muc.get_participant_by_legacy_id(
                sender_id,
                occupant_id=self.participant_occupant_id(sender_id),
            )
        else:
            sender = await self.contacts.by_legacy_id(sender_id)

        if evt.value.activity_status == TypingStatus.OFF:
            sender.paused()
        else:
            sender.composing()

    async def on_text(
        self,
        chat: Recipient,
        text: str,
        *,
        reply_to_msg_id: str | None = None,
        reply_to_fallback_text: str | None = None,
        reply_to: Sender | None = None,
        thread: str | None = None,
        link_previews: list[LinkPreview] | tuple[()] = (),
        mentions: list[Mention] | None = None,
    ) -> str | None:
        if self.meta_backend is not None:
            if mentions:
                raise XMPPError(
                    "feature-not-implemented", "Instagram mentions are not supported yet."
                )
            return await meta_session.send_text(self, chat, text, reply_to_msg_id)
        if self.mqtt is None:
            raise XMPPError("recipient-unavailable", "Instagram realtime connection is not ready.")
        thread_id = await self._thread_id_for_recipient(chat)
        client_context = self.state.gen_client_context()
        urls = None if isinstance(chat, MUC) else self._body_urls(text)
        response = await self.mqtt.send_text(
            thread_id,
            text=text,
            urls=urls,
            client_context=client_context,
            replied_to_item_id=reply_to_msg_id,
            mentioned_user_ids=[mention.contact.legacy_id for mention in mentions or []],
        )
        self._mark_outgoing_context(client_context)
        if response.status != "ok":
            raise XMPPError(
                "internal-server-error",
                response.error_message or "Instagram send failed",
            )
        return response.payload.item_id if response.payload else client_context

    async def on_file(
        self,
        chat: Recipient,
        url: str,
        *,
        http_response,
        reply_to_msg_id: str | None = None,
        reply_to_fallback_text: str | None = None,
        reply_to: AnyContact | Participant | None = None,
        thread: str | None = None,
    ) -> str | None:
        if self.meta_backend is not None:
            return await meta_session.send_file(self, chat, url, http_response, reply_to_msg_id)
        if self.client is None:
            raise XMPPError("not-authorized", "You are not logged in to Instagram.")
        thread_id = await self._thread_id_for_recipient(chat)
        mime = (
            http_response.content_type or mimetypes.guess_type(url)[0] or "application/octet-stream"
        )
        data = await http_response.read()
        upload_mime = mime
        attachment_type = ThreadItemType.PHOTO_ATTACHMENT
        extra: dict[str, str] = {
            "ae_dual_send": "false",
            "btt_dual_send": "false",
        }

        if mime.startswith("image/") and mime != "image/gif":
            if mime != "image/jpeg":
                try:
                    data = await asyncio.to_thread(self._convert_image_to_jpeg, data)
                except (UnidentifiedImageError, OSError) as exc:
                    raise XMPPError(
                        "bad-request",
                        f"Unable to convert the image for Instagram: {exc}",
                    ) from exc
                upload_mime = "image/jpeg"
            extra["allow_full_aspect_ratio"] = "true"
        elif mime.startswith("video/"):
            attachment_type = ThreadItemType.VIDEO_ATTACHMENT
            if mime != "video/mp4":
                data = await self._ffmpeg_convert(
                    data,
                    input_suffix=Path(url).suffix or ".bin",
                    output_suffix=".mp4",
                    args=(
                        "-c:v",
                        "libx264",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "aac",
                        "-movflags",
                        "+faststart",
                    ),
                )
            upload_mime = "video/mp4"
        elif mime.startswith("audio/"):
            attachment_type = ThreadItemType.VOICE_ATTACHMENT
            if mime != "audio/mp4":
                data = await self._ffmpeg_convert(
                    data,
                    input_suffix=Path(url).suffix or ".bin",
                    output_suffix=".m4a",
                    args=("-c:a", "aac"),
                )
            upload_mime = "audio/mp4"
        else:
            raise XMPPError(
                "feature-not-implemented",
                "Instagram only supports images, video, and voice media in this bridge.",
            )

        upload = await self.client.upload(data, mimetype=upload_mime)
        client_context = self.state.gen_client_context()
        payload = {
            "client_context": client_context,
            "attachment_fbid": str(upload.media_id),
        }
        if attachment_type == ThreadItemType.VIDEO_ATTACHMENT:
            payload["video_result"] = str(upload.media_id)
        elif attachment_type == ThreadItemType.VOICE_ATTACHMENT:
            payload["waveform"] = "[0.1,0.3,0.5,0.3,0.1]"
            payload["waveform_sampling_frequency_hz"] = "10"
        payload.update(extra)
        response = await self._broadcast_with_retry(thread_id, attachment_type, **payload)
        self._mark_outgoing_context(client_context)
        if response.status != "ok":
            raise XMPPError(
                "internal-server-error",
                response.error_message or "Instagram upload failed",
            )
        return response.payload.item_id if response.payload else client_context

    async def on_active(self, chat: Recipient, thread: str | None = None) -> None:
        return None

    async def on_inactive(self, chat: Recipient, thread: str | None = None) -> None:
        return None

    async def on_composing(self, chat: Recipient, thread: str | None = None) -> None:
        if self.meta_backend is not None:
            await meta_session.typing(self, chat, True)
            return
        if self.mqtt is None:
            return
        await self.mqtt.indicate_activity(
            await self._thread_id_for_recipient(chat),
            activity_status=TypingStatus.TEXT,
        )

    async def on_paused(self, chat: Recipient, thread: str | None = None) -> None:
        if self.meta_backend is not None:
            await meta_session.typing(self, chat, False)
            return
        if self.mqtt is None:
            return
        await self.mqtt.indicate_activity(
            await self._thread_id_for_recipient(chat),
            activity_status=TypingStatus.OFF,
        )

    async def on_displayed(
        self,
        chat: Recipient,
        legacy_msg_id: str,
        thread: str | None = None,
    ) -> None:
        if self.meta_backend is not None:
            await meta_session.mark_read(self, chat, legacy_msg_id)
            return
        if self.mqtt is None:
            return
        await self.mqtt.mark_seen(await self._thread_id_for_recipient(chat), legacy_msg_id)

    async def on_correct(
        self,
        chat: Recipient,
        text: str,
        legacy_msg_id: str,
        *,
        thread: str | None = None,
        link_previews: list[LinkPreview] | tuple[()] = (),
        mentions: list[Mention] | None = None,
    ) -> str | None:
        if self.meta_backend is not None:
            if mentions:
                raise XMPPError(
                    "feature-not-implemented", "Instagram mentions are not supported yet."
                )
            return await meta_session.edit_text(self, chat, legacy_msg_id, text)
        if not config.EXPERIMENTAL_EDITS:
            raise XMPPError(
                "feature-not-implemented",
                "Instagram edits are disabled in this bridge configuration.",
            )
        if self.mqtt is None:
            raise XMPPError("recipient-unavailable", "Instagram realtime connection is not ready.")
        client_context = self.state.gen_client_context()
        response = await self.mqtt.send_item(
            await self._thread_id_for_recipient(chat),
            item_type=ThreadItemType.HISTORY_EDIT,
            item_id=legacy_msg_id,
            text=text,
            client_context=client_context,
        )
        self._mark_outgoing_context(client_context)
        if response.status != "ok":
            raise XMPPError(
                "internal-server-error",
                response.error_message or "Instagram rejected the edit request.",
            )
        return response.payload.item_id if response.payload else legacy_msg_id

    async def on_react(
        self,
        chat: Recipient,
        legacy_msg_id: str,
        emojis: list[str],
        thread: str | None = None,
    ) -> None:
        if self.meta_backend is not None:
            await meta_session.react(self, chat, legacy_msg_id, emojis)
            return
        if self.mqtt is None:
            raise XMPPError("recipient-unavailable", "Instagram realtime connection is not ready.")
        reaction_status = ReactionStatus.DELETED if not emojis else ReactionStatus.CREATED
        response = await self.mqtt.send_reaction(
            await self._thread_id_for_recipient(chat),
            emoji=emojis[0] if emojis else "",
            item_id=legacy_msg_id,
            reaction_status=reaction_status,
        )
        if response.status != "ok":
            raise XMPPError(
                "internal-server-error",
                response.error_message or "Instagram reaction request failed.",
            )

    async def on_retract(
        self,
        chat: Recipient,
        legacy_msg_id: str,
        thread: str | None = None,
    ) -> None:
        if self.meta_backend is not None:
            await meta_session.unsend(self, chat, legacy_msg_id)
            return
        if self.client is None:
            raise XMPPError("not-authorized", "You are not logged in to Instagram.")
        await self.client.delete_item(await self._thread_id_for_recipient(chat), legacy_msg_id)

    async def on_presence(
        self,
        resource: str,
        show: PseudoPresenceShow,
        status: str,
        resources: dict[str, ResourceDict],
        merged_resource: ResourceDict | None,
    ) -> None:
        return None

    async def on_search(self, form_values: dict[str, str]) -> SearchResult | None:
        if self.client is None:
            raise XMPPError("not-authorized", "You are not logged in to Instagram.")
        query = (form_values.get("username") or "").strip()
        if not query:
            raise ValueError("Instagram username is required.")
        resp = await self.client.search_users(query, count=config.SEARCH_LIMIT)
        items: list[dict[str, str]] = []
        for user in resp.users[: config.SEARCH_LIMIT]:
            self.cache_user(user)
            contact = await self.contacts.by_legacy_id(user.pk)
            await contact.refresh_from_user(user)
            items.append(
                {
                    "username": f"@{user.username}",
                    "name": self.display_name(user),
                    "jid": str(contact.jid.bare),
                }
            )
        if not items:
            return None
        return SearchResult(
            fields=[
                FormField("username"),
                FormField("name"),
                FormField("jid", type="jid-single"),
            ],
            items=items,
        )

    async def on_avatar(
        self,
        bytes_: bytes | None,
        hash_: str | None,
        type_: str | None,
        width: int | None,
        height: int | None,
    ) -> None:
        return None

    async def on_moderate(self, muc: MUC, legacy_msg_id: str, reason: str | None) -> None:
        await self.on_retract(muc, legacy_msg_id)

    async def on_create_group(self, name: str, contacts: list[Contact]) -> str:
        if self.client is None:
            raise XMPPError("not-authorized", "You are not logged in to Instagram.")
        thread = await self.client.create_group_thread([contact.legacy_id for contact in contacts])
        self._cache_thread(thread)
        return thread.thread_id

    async def on_leave_group(self, muc_legacy_id: str) -> None:
        raise XMPPError(
            "feature-not-implemented",
            "Leaving Instagram groups is not implemented in this bridge yet.",
        )

    async def on_preferences(self, previous: dict[str, Any], new: dict[str, Any]) -> None:
        return None

    async def _thread_id_for_recipient(self, recipient: Recipient) -> str:
        if isinstance(recipient, MUC):
            return recipient.legacy_id
        existing = self._direct_threads.get(recipient.legacy_id)
        if existing is not None:
            return existing
        if self.client is None:
            raise XMPPError("not-authorized", "You are not logged in to Instagram.")
        thread = await self.client.create_group_thread([recipient.legacy_id])
        self._cache_thread(thread)
        return thread.thread_id

    async def _broadcast_with_retry(
        self,
        thread_id: str,
        attachment_type: ThreadItemType,
        **payload: str,
    ):
        assert self.client is not None
        retries = 0
        while True:
            try:
                return await self.client.broadcast(thread_id, attachment_type, **payload)
            except IGResponseError as exc:
                if exc.response.status not in (500, 503) or retries >= 3:
                    raise
                retries += 1
                self.log.warning(
                    "Instagram broadcast failed with HTTP %s, retry %s/3",
                    exc.response.status,
                    retries,
                )
                await asyncio.sleep(5)

    @staticmethod
    def _convert_image_to_jpeg(data: bytes) -> bytes:
        with Image.open(BytesIO(data)) as image:
            output = BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=85)
            return output.getvalue()

    async def _ffmpeg_convert(
        self,
        data: bytes,
        *,
        input_suffix: str,
        output_suffix: str,
        args: tuple[str, ...],
    ) -> bytes:
        with tempfile.TemporaryDirectory(prefix="slidge-instagram-") as temp_dir:
            in_path = Path(temp_dir) / f"input{input_suffix or '.bin'}"
            out_path = Path(temp_dir) / f"output{output_suffix}"
            in_path.write_bytes(data)
            proc = await asyncio.create_subprocess_exec(
                config.FFMPEG_BINARY,
                "-y",
                "-i",
                str(in_path),
                *args,
                str(out_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _stdout, stderr = await proc.communicate()
            if proc.returncode != 0 or not out_path.exists():
                raise XMPPError(
                    "internal-server-error",
                    f"ffmpeg conversion failed: {stderr.decode().strip()}",
                )
            return out_path.read_bytes()
