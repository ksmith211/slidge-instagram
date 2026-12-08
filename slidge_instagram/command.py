from __future__ import annotations

import base64
import binascii
from io import BytesIO
from typing import TYPE_CHECKING

from PIL import Image, UnidentifiedImageError
from slidge.command import Command, CommandAccess, Form, FormField
from slixmpp import JID
from slixmpp.exceptions import XMPPError

from . import config
from .meta_backend import MetaBackend

if TYPE_CHECKING:
    from .session import Session


class _InstagramCommand(Command["Session"]):
    async def _login_again(self, session: Session) -> str:
        if session.is_logging_in:
            raise XMPPError("bad-request", "The Instagram session is already logging in.")
        return await self.xmpp.login_wrap(session) or "Connected to Instagram"


class NativeInstagramLogin(_InstagramCommand):
    NAME = "🔐 Sign in to Instagram"
    HELP = "Start or continue the experimental Instagram Android login."
    NODE = "ig_native_login"
    CHAT_COMMAND = "instagram-login"
    ACCESS = CommandAccess.USER_NON_LOGGED

    async def run(self, session: Session | None, _ifrom: JID, *_args: str) -> Form | str:
        assert session is not None
        if session.user.registration_form.get("login_mode") != "native":
            raise XMPPError("bad-request", "Select Instagram Android as the registration method.")
        if session.native_login_backend is not None:
            await session.native_login_backend.close()
        backend = MetaBackend(config.META_BACKEND_BINARY)
        await backend.start()
        session.native_login_backend = backend
        try:
            device = session._module_data.get("meta_login_device")
            await backend.call("start_native_login", {"device": device})
            response = await backend.call("continue_native_login", {
                "username": (session.user.registration_form.get("username") or "").strip(),
                "password": session.user.registration_form.get("password") or "",
            })
            return await self._advance(session, response)
        except Exception:
            await backend.close()
            session.native_login_backend = None
            raise

    async def _advance(self, session: Session, response: dict) -> Form | str:
        backend = session.native_login_backend
        assert backend is not None
        device = await backend.call("get_login_device")
        if device.get("device"):
            session.legacy_module_data_set({
                **session._module_data, "meta_login_device": device["device"],
            })
        step = response.get("step")
        if not step:
            saved = await backend.call("get_session")
            session.legacy_module_data_set({**session._module_data, "meta_session": saved})
            await backend.close()
            session.native_login_backend = None
            return await self._login_again(session)
        if step.get("type") != "user_input":
            raise XMPPError(
                "feature-not-implemented",
                "Instagram requested a sign-in step that this XMPP client cannot display. "
                "Use browser cookies or complete the request in Instagram.",
            )
        attachments = (step.get("user_input") or {}).get("attachments") or []
        image_url = None
        if attachments:
            image = next((item for item in attachments if item.get("type") == "m.image"), None)
            if image is None:
                raise XMPPError(
                    "feature-not-implemented",
                    "Instagram requires a challenge that this client cannot display. "
                    "Sign in using browser cookies instead.",
                )
            try:
                data = base64.b64decode(image.get("content") or "", validate=True)
                if not data or len(data) > 1024 * 1024:
                    raise ValueError("invalid image size")
                with Image.open(BytesIO(data)) as source:
                    if source.width * source.height > 4_000_000:
                        raise ValueError("image is too large")
                    output = BytesIO()
                    source.convert("RGB").save(output, format="PNG")
                image_url = "data:image/png;base64," + base64.b64encode(output.getvalue()).decode()
            except (
                binascii.Error, ValueError, OSError, UnidentifiedImageError,
                Image.DecompressionBombError,
            ) as exc:
                raise XMPPError(
                    "not-acceptable", "Instagram returned an invalid challenge image."
                ) from exc
        fields = []
        input_fields = (step.get("user_input") or {}).get("fields") or []
        if image_url and not any(field.get("type") == "captcha_code" for field in input_fields):
            raise XMPPError("feature-not-implemented", "Unsupported Instagram image challenge.")
        for field in input_fields:
            kind = field.get("type")
            options = [{"label": (option.get("label") or {}).get("text") or option["value"],
                        "value": option["value"]} for option in field.get("options") or []]
            fields.append(FormField(
                var=field["id"], label=(field.get("name") or {}).get("text") or field["id"],
                required=not field.get("optional", False), private=kind in ("password", "token"),
                type="list-single" if kind == "select" else "text-single",
                options=options if kind == "select" else None,
                value=field.get("default_value") or "",
                image_url=image_url if kind == "captcha_code" else None,
            ))
        return Form(
            title="Instagram sign-in", instructions=(step.get("instructions") or {}).get("text")
            or "Follow the Instagram sign-in instructions.", fields=fields, handler=self.finish,
        )

    async def finish(self, values: dict, session: Session, _ifrom: JID) -> Form | str:
        backend = session.native_login_backend
        if backend is None:
            raise XMPPError("bad-request", "The Instagram login has expired; start it again.")
        response = await backend.call("continue_native_login", {
            key: str(value) for key, value in values.items() if value is not None
        })
        return await self._advance(session, response)


class SubmitTwoFactor(_InstagramCommand):
    NAME = "🔐 Submit Instagram 2FA"
    HELP = "Submit a TOTP or SMS code when Instagram asks for two-factor authentication."
    NODE = "ig_submit_2fa"
    CHAT_COMMAND = "2fa"
    ACCESS = CommandAccess.USER_NON_LOGGED

    async def run(self, session: Session | None, _ifrom: JID, *_args: str) -> Form:
        assert session is not None
        pending = session.pending_auth
        instructions = (
            "Enter the Instagram code from your authenticator app or SMS. "
            "If you choose SMS and leave the code blank, the bridge will request a new SMS."
        )
        if pending and pending.get("type") == "two_factor":
            if pending.get("sms_available"):
                instructions += " SMS delivery is available for this login attempt."
            if pending.get("totp_available") is False:
                instructions += " TOTP is not available for this login attempt."
        return Form(
            title="Instagram two-factor authentication",
            instructions=instructions,
            fields=[
                FormField(var="code", label="2FA code", required=False),
                FormField(
                    var="method",
                    label="Verification method",
                    type="list-single",
                    value="totp",
                    options=[
                        {"label": "Authenticator app (TOTP)", "value": "totp"},
                        {"label": "SMS", "value": "sms"},
                    ],
                ),
            ],
            handler=self.finish,  # type: ignore[arg-type]
        )

    async def finish(self, form_values: dict, session: Session, _ifrom: JID) -> str:
        code = (form_values.get("code") or "").strip()
        method = (form_values.get("method") or "totp").strip()
        if not code:
            if method != "sms":
                raise ValueError("Provide a code, or choose SMS to request a new message.")
            await session.request_two_factor_sms()
            return "Requested a fresh Instagram SMS code. Run `2fa` again once you receive it."

        session.store_two_factor_input(code=code, is_totp=method != "sms")
        return await self._login_again(session)


class SubmitChallengeCode(_InstagramCommand):
    NAME = "🧩 Submit Instagram Challenge Code"
    HELP = "Submit a checkpoint or challenge code when Instagram asks for one."
    NODE = "ig_submit_challenge"
    CHAT_COMMAND = "challenge-code"
    ACCESS = CommandAccess.USER_NON_LOGGED

    async def run(self, session: Session | None, _ifrom: JID, *_args: str) -> Form:
        assert session is not None
        pending = session.pending_auth
        instructions = (
            "Enter the security code that Instagram sent you. "
            "If you approved the login in the Instagram app or on the web instead, "
            "leave the code blank to retry."
        )
        if pending and pending.get("type") == "challenge":
            instructions = pending.get("instructions") or instructions
            step_name = pending.get("step_name")
            if step_name:
                instructions += f" Current challenge step: {step_name}."
        return Form(
            title="Instagram challenge",
            instructions=instructions,
            fields=[FormField(var="code", label="Security code", required=False)],
            handler=self.finish,  # type: ignore[arg-type]
        )

    async def finish(self, form_values: dict, session: Session, _ifrom: JID) -> str:
        code = (form_values.get("code") or "").strip()
        if code:
            session.store_challenge_input(code)
        else:
            session.clear_challenge_input()
        return await self._login_again(session)


class SyncInstagram(_InstagramCommand):
    NAME = "🔄 Sync Instagram Inbox"
    HELP = "Fetch the latest Instagram thread list and refresh roster/group metadata."
    NODE = "ig_sync"
    CHAT_COMMAND = "sync-instagram"
    ACCESS = CommandAccess.USER_LOGGED

    async def run(self, session: Session | None, _ifrom: JID, *_args: str) -> str:
        assert session is not None
        stats = await session.full_resync()
        return (
            f"Fetched {stats['threads']} threads, "
            f"{stats['direct_contacts']} direct contacts, and {stats['groups']} groups."
        )
