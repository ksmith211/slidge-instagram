"""Normalize Instagram Slide inbox records without conflating its ID namespaces."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class MetaUser:
    fbid: int
    igid: str
    username: str
    name: str
    avatar_url: str


@dataclass(frozen=True)
class MetaThread:
    # A thread has separate short Facebook and long Instagram identifiers.
    key: int
    igid: str
    chat_id: str
    title: str
    avatar_url: str
    is_group: bool
    users: tuple[MetaUser, ...]
    messages: tuple[dict[str, Any], ...]


def parse_mailbox(mailbox: dict[str, Any]) -> list[MetaThread]:
    result = []
    for edge in mailbox.get("threads_by_folder", {}).get("edges", []):
        info = (edge.get("node") or {}).get("as_ig_direct_thread")
        if not info:
            continue
        key = int(info.get("thread_key") or 0)
        igid = str(info.get("thread_id") or "")
        chat_id = str(info.get("id") or "")
        if not key or not igid or not chat_id:
            raise ValueError("Instagram thread is missing an identifier")
        users = []
        for user in info.get("users") or []:
            fbid = int(user.get("interop_messaging_user_fbid") or 0)
            if not fbid:
                raise ValueError("Instagram thread participant is missing a messaging ID")
            users.append(MetaUser(
                fbid=fbid,
                igid=str(user.get("id") or ""),
                username=user.get("username") or "",
                name=user.get("full_name") or "",
                avatar_url=user.get("profile_pic_url") or "",
            ))
        messages = tuple(
            item["node"] for item in (info.get("slide_messages") or {}).get("edges", [])
            if item.get("node")
        )
        result.append(MetaThread(
            key=key,
            igid=igid,
            chat_id=chat_id,
            title=info.get("thread_title") or "",
            avatar_url=info.get("thread_image_url") or "",
            is_group=bool(info.get("is_group")),
            users=tuple(users),
            messages=messages,
        ))
    return result
