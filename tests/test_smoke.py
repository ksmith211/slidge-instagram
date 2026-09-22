from types import SimpleNamespace

from mauigpapi.types import MediaType

from slidge_instagram.contact import _jid_username_for_legacy_id
from slidge_instagram.group import _jid_localpart_for_thread
from slidge_instagram.session import Session


def test_jid_prefix_helpers() -> None:
    assert _jid_username_for_legacy_id(123456) == "u-123456"
    assert _jid_localpart_for_thread("340282366841710300949128176969") == (
        "t-340282366841710300949128176969"
    )


def test_thread_classification_and_names() -> None:
    session = Session.__new__(Session)
    session.contacts = SimpleNamespace(user_legacy_id=1)

    dm_thread = SimpleNamespace(
        is_group=False,
        users=[SimpleNamespace(pk=1), SimpleNamespace(pk=2, username="other", full_name=None)],
        thread_title="",
        thread_id="dm-1",
    )
    group_thread = SimpleNamespace(
        is_group=True,
        users=[SimpleNamespace(pk=2), SimpleNamespace(pk=3)],
        thread_title="Test Group",
        thread_id="group-1",
    )

    assert Session.thread_is_group(session, dm_thread) is False
    assert Session.thread_is_group(session, group_thread) is True
    assert Session.format_thread_name(session, group_thread) == "Test Group"
    assert Session.format_thread_name(session, dm_thread) == "@other"


def test_message_body_and_media_attachment_helpers() -> None:
    session = Session.__new__(Session)

    link_item = SimpleNamespace(
        text="link",
        link_context=SimpleNamespace(link_url="https://example.com"),
        client_context="ctx",
    )
    location = SimpleNamespace(name="Coffee Shop", address="123 Bean St")
    message = SimpleNamespace(
        text=None,
        like=None,
        link=link_item,
        action_log=None,
        placeholder=None,
        media=None,
        profile=None,
        location=location,
        reel_share=None,
        story_share=None,
        direct_media_share=None,
        felix_share=None,
        xma_media_share=None,
        xma_story_share=None,
        xma_reel_share=None,
        xma_reel_mention=None,
        xma_clip=None,
        generic_xma=None,
        avatar_sticker=None,
    )
    assert Session._message_body(session, message) == "link\nhttps://example.com"

    image = SimpleNamespace(
        id="img-1",
        media_type=MediaType.IMAGE,
        best_image=SimpleNamespace(url="https://example.com/photo.jpg"),
        carousel_media=None,
    )
    video = SimpleNamespace(
        id="vid-1",
        media_type=MediaType.VIDEO,
        best_video=SimpleNamespace(url="https://example.com/video.mp4"),
        carousel_media=None,
    )

    image_attachments = Session._attachments_from_regular_media(session, "fallback", image)
    video_attachments = Session._attachments_from_regular_media(session, "fallback", video)

    assert image_attachments[0].url == "https://example.com/photo.jpg"
    assert image_attachments[0].content_type == "image/jpeg"
    assert video_attachments[0].url == "https://example.com/video.mp4"
    assert video_attachments[0].content_type == "video/mp4"
