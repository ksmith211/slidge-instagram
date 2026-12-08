import json
from types import SimpleNamespace

import pytest
from mauigpapi.http import login as mauigpapi_login
from mauigpapi.state import AndroidState
from mauigpapi.state.application import AndroidApplication
from mauigpapi.types.challenge import ChallengeContext
from mauigpapi.types.login import LoginResponseUser

import slidge_instagram
from slidge_instagram.compat import (
    INSTAGRAM_APP_VERSION,
    INSTAGRAM_APP_VERSION_CODE,
    upgrade_android_state,
)


def test_login_response_user_accepts_missing_total_igtv_videos() -> None:
    assert slidge_instagram.__version__
    user = LoginResponseUser.deserialize(
        {
            "pk": 123,
            "username": "tester",
            "profile_pic_url": "https://example.com/pic.jpg",
            "phone_number": "+15555550123",
            "can_boost_post": False,
            "can_see_organic_insights": False,
            "show_insights_terms": False,
            "nametag": {},
            "allow_contacts_sync": False,
            "interop_messaging_user_fbid": 123,
            "is_using_unified_inbox_for_direct": False,
        }
    )

    assert user.pk == 123
    assert user.total_igtv_videos == 0


def test_challenge_context_accepts_none_json() -> None:
    assert slidge_instagram.__version__
    context = ChallengeContext.parse_json(None)

    assert context.step_name is None


def test_upgrade_android_state_refreshes_application_profile() -> None:
    state = SimpleNamespace(application=AndroidApplication())

    upgrade_android_state(state)

    assert state.application.APP_VERSION == INSTAGRAM_APP_VERSION
    assert state.application.APP_VERSION_CODE == INSTAGRAM_APP_VERSION_CODE


def test_login_country_code_patch_does_not_change_global_json() -> None:
    payload = [{"country_code": "1", "source": "default"}]
    assert json.loads(mauigpapi_login.json.dumps(payload))[0]["source"] == ["default"]
    assert json.loads(json.dumps(payload))[0]["source"] == "default"


@pytest.mark.asyncio
async def test_upgrade_android_state_normalizes_saved_device_profile() -> None:
    state = AndroidState()
    state.device.generate("saved-user")
    upgrade_android_state(state)
    state.device.descriptor = "33/13; 420dpi; 1080x2219; Google/google; Pixel 6; oriole; oriole"

    upgrade_android_state(state)

    assert "Pixel 8 Pro" in state.user_agent
    assert state.application.APP_VERSION == INSTAGRAM_APP_VERSION
    assert state.application.APP_VERSION_CODE == INSTAGRAM_APP_VERSION_CODE
