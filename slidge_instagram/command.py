from __future__ import annotations

from typing import TYPE_CHECKING

from slidge.command import Command, CommandAccess, Form, FormField
from slixmpp import JID
from slixmpp.exceptions import XMPPError

if TYPE_CHECKING:
    from .session import Session


class _InstagramCommand(Command["Session"]):
    async def _login_again(self, session: Session) -> str:
        if session.is_logging_in:
            raise XMPPError("bad-request", "The Instagram session is already logging in.")
        return await self.xmpp.login_wrap(session) or "Connected to Instagram"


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
