from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import slidge_instagram.session as session_module
from slidge_instagram.gateway import Gateway
from slidge_instagram.session import Session


@pytest.mark.asyncio
async def test_retry_code_takes_precedence_and_password_is_preserved(monkeypatch) -> None:
    class NotLoggedIn(Exception):
        pass

    class TwoFactorRequired(Exception):
        def __init__(self):
            self.body = SimpleNamespace(
                two_factor_info=SimpleNamespace(
                    two_factor_identifier="attempt-id",
                    sms_two_factor_on=True,
                    totp_two_factor_on=True,
                )
            )

    monkeypatch.setattr(session_module, "IGNotLoggedInError", NotLoggedIn)
    monkeypatch.setattr(session_module, "IGLoginTwoFactorRequiredError", TwoFactorRequired)
    user = object()
    api = SimpleNamespace(
        current_user=AsyncMock(side_effect=[NotLoggedIn(), SimpleNamespace(user=user)]),
        get_mobile_config=AsyncMock(),
        login=AsyncMock(side_effect=TwoFactorRequired()),
        two_factor_login=AsyncMock(),
    )
    session = SimpleNamespace(
        user=SimpleNamespace(registration_form={
            "username": " example ",
            "password": " password ",
            "two_factor_code": "old-code",
        }),
        auth_inputs={"two_factor_code": "new-code", "two_factor_is_totp": False},
        pending_auth=None,
        _set_pending_auth=lambda _: None,
        _set_auth_inputs=lambda _: None,
    )
    session._submit_two_factor = lambda *args: Session._submit_two_factor(session, *args)

    assert await Session._authenticate(session, api) is user
    api.login.assert_awaited_once_with("example", " password ")
    api.two_factor_login.assert_awaited_once_with(
        "example", code="new-code", identifier="attempt-id", is_totp=False
    )


@pytest.mark.asyncio
async def test_retry_uses_original_two_factor_attempt(monkeypatch) -> None:
    class NotLoggedIn(Exception):
        pass

    monkeypatch.setattr(session_module, "IGNotLoggedInError", NotLoggedIn)
    user = object()
    api = SimpleNamespace(
        current_user=AsyncMock(side_effect=[NotLoggedIn(), SimpleNamespace(user=user)]),
        get_mobile_config=AsyncMock(),
        login=AsyncMock(),
        two_factor_login=AsyncMock(),
    )
    session = SimpleNamespace(
        user=SimpleNamespace(registration_form={"username": "example", "password": "password"}),
        auth_inputs={"two_factor_code": "123456", "two_factor_is_totp": True},
        pending_auth={"type": "two_factor", "identifier": "original-attempt"},
        _set_pending_auth=lambda _: None,
        _set_auth_inputs=lambda _: None,
    )
    session._submit_two_factor = lambda *args: Session._submit_two_factor(session, *args)

    assert await Session._authenticate(session, api) is user
    api.login.assert_not_awaited()
    api.two_factor_login.assert_awaited_once_with(
        "example", code="123456", identifier="original-attempt", is_totp=True
    )


@pytest.mark.asyncio
async def test_registration_accepts_password_with_spaces() -> None:
    await Gateway.validate(None, None, {"username": "example", "password": " "})
