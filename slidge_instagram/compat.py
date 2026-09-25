from __future__ import annotations

import json
import os

from mauigpapi.state.application import AndroidApplication
from mauigpapi.types.challenge import ChallengeContext
from mauigpapi.types.login import LoginResponseUser
from mautrix.types import JSON
from mautrix.types.util.serializable_attrs import _dict_to_attrs

_PATCHED = False
DEFAULT_INSTAGRAM_APP_VERSION = "448.0.0.0.20"
DEFAULT_INSTAGRAM_APP_VERSION_CODE = "1065560286"
DEFAULT_INSTAGRAM_FB_APP_ID = "567067343352427"
DEFAULT_INSTAGRAM_BLOKS_VERSION_ID = (
    "0bc46a03e177bfc9bc8d611918815acf248fa9c77754d807d6a5951dc9ce9432"
)
DEFAULT_INSTAGRAM_CAPABILITIES = "3brTv10="

INSTAGRAM_APP_VERSION = os.getenv("SLIDGE_INSTAGRAM_APP_VERSION", DEFAULT_INSTAGRAM_APP_VERSION)
INSTAGRAM_APP_VERSION_CODE = os.getenv(
    "SLIDGE_INSTAGRAM_APP_VERSION_CODE", DEFAULT_INSTAGRAM_APP_VERSION_CODE
)
INSTAGRAM_FB_APP_ID = os.getenv("SLIDGE_INSTAGRAM_FB_APP_ID", DEFAULT_INSTAGRAM_FB_APP_ID)
INSTAGRAM_BLOKS_VERSION_ID = os.getenv(
    "SLIDGE_INSTAGRAM_BLOKS_VERSION_ID", DEFAULT_INSTAGRAM_BLOKS_VERSION_ID
)
INSTAGRAM_CAPABILITIES = os.getenv("SLIDGE_INSTAGRAM_CAPABILITIES", DEFAULT_INSTAGRAM_CAPABILITIES)


def _patched_login_response_user_deserialize(cls, data: JSON) -> LoginResponseUser:
    payload = dict(data or {})
    payload.setdefault("can_boost_post", False)
    payload.setdefault("can_see_organic_insights", False)
    payload.setdefault("show_insights_terms", False)
    payload.setdefault("nametag", {})
    payload.setdefault("allow_contacts_sync", False)
    payload.setdefault("total_igtv_videos", 0)
    payload.setdefault("interop_messaging_user_fbid", payload.get("pk", 0))
    payload.setdefault("is_using_unified_inbox_for_direct", False)
    return _dict_to_attrs(cls, payload)


def _patched_challenge_context_parse_json(cls, data: object) -> ChallengeContext:
    if data is None or data == "":
        return cls.deserialize({})
    if isinstance(data, dict | list):
        return cls.deserialize(data)
    if isinstance(data, bytes | bytearray):
        data = data.decode()
    if not isinstance(data, str):
        return cls.deserialize({})
    return cls.deserialize(json.loads(data))


def upgrade_android_state(state: object) -> object:
    app = getattr(state, "application", None)
    if (
        app is not None
        and app.APP_VERSION == INSTAGRAM_APP_VERSION
        and app.APP_VERSION_CODE == INSTAGRAM_APP_VERSION_CODE
    ):
        return state
    setattr(
        state,
        "application",
        AndroidApplication(
            APP_VERSION=INSTAGRAM_APP_VERSION,
            APP_VERSION_CODE=INSTAGRAM_APP_VERSION_CODE,
            FACEBOOK_ANALYTICS_APPLICATION_ID=INSTAGRAM_FB_APP_ID,
            BLOKS_VERSION_ID=INSTAGRAM_BLOKS_VERSION_ID,
            CAPABILITIES=INSTAGRAM_CAPABILITIES,
        ),
    )
    return state


def patch_mauigpapi() -> None:
    global _PATCHED
    if _PATCHED:
        return
    LoginResponseUser.deserialize = classmethod(  # type: ignore[method-assign]
        _patched_login_response_user_deserialize
    )
    ChallengeContext.parse_json = classmethod(  # type: ignore[method-assign]
        _patched_challenge_context_parse_json
    )
    _PATCHED = True
