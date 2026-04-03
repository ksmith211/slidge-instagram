from mauigpapi.types.challenge import ChallengeStateData, ChallengeStateResponse

from slidge_instagram.session import _describe_challenge


def test_describe_challenge_mentions_contact_point() -> None:
    pending = _describe_challenge(
        ChallengeStateResponse(
            status="fail",
            step_name="verify_email",
            step_data=ChallengeStateData(contact_point="k***@example.com"),
        )
    )

    assert pending["type"] == "challenge"
    assert pending["contact_point"] == "k***@example.com"
    assert "k***@example.com" in pending["instructions"]


def test_describe_challenge_handles_login_review() -> None:
    pending = _describe_challenge(
        ChallengeStateResponse(
            status="fail",
            step_name="delta_login_review",
        )
    )

    assert pending["allow_retry_without_code"] is True
    assert "Approve it there" in pending["instructions"]
