from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from studio.db.base import Base, IdMixin, TimestampMixin
from studio.db.models._types import str_enum


class PostStatus(StrEnum):
    uploading = "uploading"
    processing = "processing"  # YouTube has all of it and is still working on it
    posted = "posted"
    failed = "failed"
    canceled = "canceled"
    unknown = "unknown"  # all of it may have arrived, but YouTube never said so


class Post(IdMixin, TimestampMixin, Base):
    """A video sent to the user's YouTube channel (studio/domain/posts.py)."""

    __tablename__ = "posts"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assets.id"), index=True)
    cover_asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assets.id"))
    status: Mapped[PostStatus] = mapped_column(str_enum(PostStatus), default=PostStatus.uploading)
    mock: Mapped[bool]  # a stand-in: nothing went to YouTube

    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text))
    privacy: Mapped[str] = mapped_column(String(10))  # private, unlisted or public
    publish_at: Mapped[datetime | None]  # private until then, public after
    made_for_kids: Mapped[bool]
    synthetic: Mapped[bool]  # YouTube's label for realistic pictures made with AI

    size: Mapped[int] = mapped_column(BigInteger)
    sent: Mapped[int] = mapped_column(BigInteger, default=0)  # bytes handed over, the piece on its way included
    session_url: Mapped[str | None] = mapped_column(Text)  # where YouTube takes this file, while it's uploading
    tries: Mapped[int] = mapped_column(default=0)  # in a row without an answer
    youtube_id: Mapped[str | None] = mapped_column(String(40))
    note: Mapped[str | None] = mapped_column(Text)  # why it failed, or what a posted one still needs

    # studio/domain/viewers.py: what YouTube says of its viewers (youtube.Channel.viewers), when it last said so, and why
    # it couldn't be asked since
    viewers: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    viewers_at: Mapped[datetime | None]
    viewers_note: Mapped[str | None] = mapped_column(Text)
