from __future__ import annotations

from slidge import BaseGateway, FormField

WELCOME_MESSAGE = (
    "Instagram bridge registration completed. If Instagram requests 2FA or a challenge code, "
    "use the ad-hoc commands exposed by this component from your XMPP client."
)

REGISTRATION_INSTRUCTIONS = (
    "Register with your Instagram username and password. If your account uses TOTP or SMS 2FA, "
    "you can also provide a code up front; otherwise the bridge will prompt you with follow-up "
    "commands if Instagram asks for extra verification."
)


class Gateway(BaseGateway):
    COMPONENT_NAME = "Instagram (slidge)"
    COMPONENT_TYPE = "instagram"
    ROSTER_GROUP = "Instagram"

    GROUPS = True
    MARK_ALL_MESSAGES = True
    PROPER_RECEIPTS = True

    LEGACY_CONTACT_ID_TYPE = int
    LEGACY_ROOM_ID_TYPE = str

    REGISTRATION_INSTRUCTIONS = REGISTRATION_INSTRUCTIONS
    WELCOME_MESSAGE = WELCOME_MESSAGE
    REGISTRATION_FIELDS = [
        FormField(var="username", label="Instagram username", required=True),
        FormField(var="password", label="Instagram password", required=True, private=True),
        FormField(var="two_factor_code", label="2FA code (optional)", required=False),
        FormField(
            var="two_factor_method",
            label="2FA method",
            required=False,
            type="list-single",
            value="totp",
            options=[
                {"label": "Authenticator app (TOTP)", "value": "totp"},
                {"label": "SMS", "value": "sms"},
            ],
        ),
    ]
    SEARCH_FIELDS = [
        FormField(var="username", label="Instagram username", required=True),
    ]

    async def validate(self, user_jid, registration_form):
        username = (registration_form.get("username") or "").strip()
        password = (registration_form.get("password") or "").strip()
        if not username:
            raise ValueError("Instagram username is required")
        if not password:
            raise ValueError("Instagram password is required")

    async def unregister(self, session):  # type: ignore[override]
        await session.forget_auth()
