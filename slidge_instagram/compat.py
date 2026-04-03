from __future__ import annotations

import json

from mauigpapi.types.challenge import ChallengeContext
from mauigpapi.types.login import LoginResponseUser
from mautrix.types import JSON
from mautrix.types.util.serializable_attrs import _dict_to_attrs

_PATCHED = False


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
