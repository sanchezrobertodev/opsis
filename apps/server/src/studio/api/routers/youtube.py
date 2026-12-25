"""The user's YouTube channel (studio/youtube.py), the videos sent to it (studio/domain/posts.py) and how they're watched
(studio/domain/viewers.py)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, Field, field_validator, model_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio import youtube
from studio.api.deps import current_user, get_session
from studio.api.schemas import ApiModel
from studio.api.serializers import asset_out
from studio.budget import modes
from studio.budget.guard import BudgetBlocked
from studio.db.models import Asset, Post, PostStatus, User
from studio.domain import viewers
from studio.domain.enums import AssetKind, AssetStatus
from studio.faceless.writer import write_lesson
from studio.llm.client import LLMError, LLMUnavailable
from studio.storage.local import get_storage
from studio.worker.tasks.posts import defer_post

router = APIRouter(prefix="/youtube", tags=["youtube"])


class YouTubeOut(ApiModel):
    client: bool = Field(description="Your Google client's ID and secret are saved")
    return_url: str = Field(description="The return address your Google client has to list")
    channel: str | None = Field(description="The connected channel's name")
    live: bool = Field(description="Generation is live; in any other mode a post is a stand-in and nothing is sent")


class SignIn(ApiModel):
    """What Google's page sent the browser back with."""

    code: str = Field(max_length=2000)
    state: str = Field(max_length=2000)


class PostIn(ApiModel):
    asset_id: uuid.UUID
    title: str = Field(max_length=100)
    description: str = ""
    tags: list[str] = Field([], max_length=100)
    privacy: Literal["private", "unlisted", "public"]
    publish_at: AwareDatetime | None = Field(None, description="Goes public then; it's private until then")
    made_for_kids: bool
    synthetic: bool = Field(description="Show YouTube's label for realistic pictures made with AI")
    cover_asset_id: uuid.UUID | None = None
    channel: str | None = Field(description="Where the form said it goes: the connected channel's name, or null for a stand-in")
    again: bool = Field(False, description="Post it even though it was posted before")

    # YouTube's own limits (read 2026-12-25), refused here before any of the file goes
    @field_validator("title", "description")
    @classmethod
    def _text(cls, v: str) -> str:
        if "<" in v or ">" in v:
            raise ValueError("YouTube takes no < or > here")
        if len(v.encode()) > 5000:
            raise ValueError("too long: YouTube takes 5,000 bytes, and an accented letter counts as two")
        return v.strip()

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        tags = [t for x in v if (t := x.strip())]
        if sum(len(t) + 1 + 2 * (" " in t) for t in tags) > 501 or any(c in t for t in tags for c in "<>,"):
            raise ValueError("too long or with < or >: YouTube takes 500 characters of tags")
        return tags

    @model_validator(mode="after")
    def _whole(self) -> PostIn:
        if not self.title:
            raise ValueError("give it a title")
        if self.publish_at and (self.privacy != "private" or self.publish_at <= datetime.now(UTC)):
            raise ValueError("a time to go public has to be ahead, for a video that's private until then")
        return self


class PostOut(ApiModel):
    id: uuid.UUID
    asset_id: uuid.UUID
    status: PostStatus
    sent: float = Field(description="How much of the file is there, 0 to 1")
    mock: bool = Field(description="A stand-in: nothing went to YouTube")
    title: str
    description: str
    tags: list[str]
    privacy: Literal["private", "unlisted", "public"]
    publish_at: datetime | None
    made_for_kids: bool
    synthetic: bool
    url: str | None = Field(description="Where to watch it")
    note: str | None = Field(description="Why it failed, or what a posted one still needs")
    created_at: datetime


class ShotOut(ApiModel):
    start: float = Field(description="Seconds into the video")
    end: float
    said: str = Field(description="The words in it")
    picture: str | None = Field(description="Where its picture is")
    watching: float = Field(description="The share of the views still there at its end, from 0 to 1; more when it's watched again")
    left: float = Field(description="The share that left during it")


class ViewersOut(ApiModel):
    """How a posted video is watched. Without `views`, YouTube has no numbers yet."""

    mock: bool = Field(description="Made up: nothing went to YouTube")
    read_at: datetime | None = Field(description="When YouTube last told the studio")
    note: str | None = Field(description="Why it couldn't be asked since")
    seconds: float = Field(description="How long the video is")
    views: int | None = None
    average_seconds: float | None = None
    likes: int | None = None
    comments: int | None = None
    shares: int | None = None
    subscribers: int | None = None
    better_than: float | None = Field(None, description="The share of the videos of its length that keep fewer viewers")
    curve: list[tuple[float, float]] = Field([], description="Points of the video, from 0 to 1, and the share of the views "
                                                             "still there")
    shots: list[ShotOut] = []
    worst: int | None = Field(None, description="Which shot loses the most, the first aside")


class LessonOut(ApiModel):
    lesson: str
    why: str


def _out(p: Post) -> PostOut:
    return PostOut(
        id=p.id, asset_id=p.asset_id, status=p.status, sent=p.sent / p.size if p.size else 0, mock=p.mock, title=p.title,
        description=p.description, tags=p.tags, privacy=p.privacy, publish_at=p.publish_at, made_for_kids=p.made_for_kids,  # type: ignore[arg-type]
        synthetic=p.synthetic, url=f"https://youtu.be/{p.youtube_id}" if p.youtube_id and not p.mock else None,
        note=p.note, created_at=p.created_at)


async def _live(session: AsyncSession, user: User) -> bool:
    return (await modes.current(session, user.id)).provider == "live"


async def _status(session: AsyncSession, user: User) -> YouTubeOut:
    return YouTubeOut(client=youtube.has_client(), return_url=youtube.return_url(),
                      channel=(youtube.channel_of(user) or {}).get("title"), live=await _live(session, user))


def _refused(exc: youtube.YouTubeError) -> HTTPException:
    return HTTPException(502 if exc.again else 422, str(exc))


@router.get("", response_model=YouTubeOut)
async def get_youtube(session: AsyncSession = Depends(get_session), user: User = Depends(current_user)) -> YouTubeOut:
    out = await _status(session, user)
    await session.commit()
    return out


@router.post("/sign-in", response_model=str, responses={422: {"description": "No Google client yet"}})
async def start_sign_in(_: User = Depends(current_user)) -> str:
    """The address of Google's page that asks whether the studio may post to your channel."""
    if not youtube.has_client():
        raise HTTPException(422, "save your Google client's ID and secret first")
    return youtube.consent_url()


@router.post("/connect", response_model=YouTubeOut, responses={422: {"description": "Google or YouTube refused"}})
async def connect(body: SignIn, session: AsyncSession = Depends(get_session),
                  user: User = Depends(current_user)) -> YouTubeOut:
    """Finish the sign-in with what Google's page sent back."""
    try:
        await youtube.connect(session, user, code=body.code, state=body.state)
    except youtube.YouTubeError as exc:
        raise _refused(exc) from None
    out = await _status(session, user)
    await session.commit()
    return out


@router.delete("", response_model=YouTubeOut, responses={409: {"description": "A video is still on its way"}})
async def disconnect(session: AsyncSession = Depends(get_session), user: User = Depends(current_user)) -> YouTubeOut:
    """Give the permission back to Google and forget what the studio knows from YouTube: the channel and the posts. The
    videos stay up."""
    if await session.scalar(select(Post.id).where(Post.user_id == user.id, Post.status == PostStatus.uploading).limit(1)):
        raise HTTPException(409, "a video is still on its way to YouTube; wait for it or stop it first")
    try:
        await youtube.disconnect(session, user)
    except youtube.YouTubeError as exc:
        raise _refused(exc) from None
    await session.execute(delete(Post).where(Post.user_id == user.id))
    out = await _status(session, user)
    await session.commit()
    return out


@router.get("/posts", response_model=list[PostOut])
async def list_posts(asset_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                     user: User = Depends(current_user)) -> list[PostOut]:
    """A video's posts, the latest first."""
    rows = await session.scalars(select(Post).where(Post.user_id == user.id, Post.asset_id == asset_id)
                                 .order_by(Post.created_at.desc()).limit(20))
    return [_out(p) for p in rows]


@router.post("/posts", response_model=PostOut, status_code=201,
             responses={409: {"description": "Not connected, posted before, or it would go somewhere else now"}})
async def create_post(body: PostIn, session: AsyncSession = Depends(get_session),
                      user: User = Depends(current_user)) -> PostOut:
    """Send a finished video to your channel. The worker does it, so the page can be closed."""
    # FOR UPDATE: a second click waits here for the first one's post, then finds it
    asset = await _asset(session, user, body.asset_id, AssetKind.video, lock=True)
    cover = await _asset(session, user, body.cover_asset_id, AssetKind.image) if body.cover_asset_id else None
    live = await _live(session, user)
    goes_to = (youtube.channel_of(user) or {}).get("title") if live else None
    if live and goes_to is None:
        raise HTTPException(409, str(youtube.NotConnected()))
    if body.channel != goes_to:  # Generation or the channel was switched in another tab since the form was read
        raise HTTPException(409, f"it would go to {goes_to} on YouTube now; look it over, then post it again" if goes_to
                            else "Generation isn't live any more, so nothing would go to YouTube")
    before = await session.scalar(select(Post.status).where(
        Post.asset_id == asset.id, Post.mock == (not live),
        Post.status.not_in([PostStatus.failed, PostStatus.canceled])).order_by(Post.created_at.desc()).limit(1))
    if before == PostStatus.uploading:
        raise HTTPException(409, "it's already on its way to YouTube")
    if live and before and not body.again:
        raise HTTPException(409, "it may be on YouTube already" if before == PostStatus.unknown
                            else "it's already on YouTube")
    file = get_storage().path_for(asset.storage_key)
    if not file.exists():
        raise HTTPException(409, "its file is missing from the disk")
    post = Post(user_id=user.id, asset_id=asset.id, cover_asset_id=cover.id if cover else None, mock=not live,
                size=file.stat().st_size, sent=0, tries=0, 
                **body.model_dump(exclude={"asset_id", "cover_asset_id", "channel", "again"}))
    session.add(post)
    await session.commit()
    await defer_post(post.id)
    return _out(post)


@router.post("/posts/{post_id}/stop", response_model=PostOut, responses={409: {"description": "Too late"}})
async def stop_post(post_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                    user: User = Depends(current_user)) -> PostOut:
    """Stop a video that's still on its way: a part of one never shows on the channel."""
    post = await _post(session, user, post_id, lock=True)
    if post.status != PostStatus.uploading or post.sent >= post.size:  # the last piece may be there already
        raise HTTPException(409, "too late: YouTube has it")
    post.status = PostStatus.canceled
    await session.commit()
    return _out(post)


@router.get("/posts/{post_id}/viewers", response_model=ViewersOut)
async def get_viewers(post_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                      user: User = Depends(current_user)) -> ViewersOut:
    """How a posted video is watched, and which of its shots lose viewers. The worker asks YouTube once a day."""
    post = await _post(session, user, post_id)
    video = await session.get_one(Asset, post.asset_id)
    numbers = post.viewers or {}
    shots = await viewers.shots(session, video) if numbers.get("curve") else []
    lost = viewers.losses(numbers.get("curve", []), shots)
    return ViewersOut(
        mock=post.mock, read_at=post.viewers_at, note=post.viewers_note, seconds=(video.duration_ms or 0) / 1000, **numbers,
        shots=[ShotOut(start=s.start, end=s.end, said=s.said, picture=asset_out(s.picture).thumb_url if s.picture else None,
                       **loss._asdict()) for s, loss in zip(shots, lost, strict=True)],
        worst=viewers.worst(lost))


@router.post("/posts/{post_id}/lesson", response_model=LessonOut,
             responses={402: {"description": "Spending limit"}, 409: {"description": "No numbers yet"},
                        502: {"description": "Claude failed"}, 503: {"description": "No Anthropic key"}})
async def post_lesson(post_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                      user: User = Depends(current_user)) -> LessonOut:
    """What the next episodes can learn from how this one was watched. Billed to your budget in live LLM mode; nothing keeps
    it but you."""
    post = await _post(session, user, post_id)
    shots = await viewers.shots(session, await session.get_one(Asset, post.asset_id))
    if not shots or not (post.viewers or {}).get("curve"):
        raise HTTPException(409, "YouTube can't say yet where this video's viewers leave" if shots
                            else "this video has no shots the studio knows of")
    try:
        result = await write_lesson(session, user.id, watched=viewers.told(post.title, post.viewers or {}, shots))
    except BudgetBlocked as exc:
        raise HTTPException(402, f"Asking Claude would go over your spending limit: {exc}") from exc
    except LLMUnavailable as exc:
        raise HTTPException(503, exc.message) from exc
    except LLMError as exc:
        await session.commit()  # a refusal was still billed
        raise HTTPException(502, exc.message) from exc
    await session.commit()
    return LessonOut(**result.output.model_dump())


async def _post(session: AsyncSession, user: User, post_id: uuid.UUID, lock: bool = False) -> Post:
    post = await session.get(Post, post_id, with_for_update=lock or None)
    if post is None or post.user_id != user.id:
        raise HTTPException(404, "post not found")
    return post


async def _asset(session: AsyncSession, user: User, asset_id: uuid.UUID, kind: AssetKind, lock: bool = False) -> Asset:
    asset = await session.get(Asset, asset_id, with_for_update=True if lock else {"read": True})
    if asset is None or asset.user_id != user.id or asset.deleted_at is not None or asset.kind != kind:
        raise HTTPException(404, f"{kind.value} not found")
    if asset.status != AssetStatus.ready:
        raise HTTPException(409, f"this {kind.value} isn't ready")
    return asset
