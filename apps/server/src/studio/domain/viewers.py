"""Where a posted video's viewers leave: what YouTube says of them, read once a day, over the shots of the video's cut.

YouTube wants it checked every 30 days that the studio may still have the numbers, so those it can't read again for that
long go; and figures worked out from its numbers have to be marked as the studio's own
(https://developers.google.com/youtube/terms/developer-policies, III.E.4, read 2026-12-25).
"""

from __future__ import annotations

import logging
import math
import textwrap
import uuid
from bisect import bisect_left
from datetime import datetime, timedelta
from itertools import pairwise
from statistics import fmean
from typing import Any, NamedTuple

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from studio import youtube
from studio.db.models import Asset, AssetLineage, Post, PostStatus, ProviderKey, User
from studio.db.session import session_scope

log = logging.getLogger(__name__)

EVERY = timedelta(hours=20)  # looked at each hour, so a studio that's off at night still asks once a day
KEPT = timedelta(days=30)


async def refresh(now: datetime) -> None:
    """Read the numbers of every connected channel's videos that hasn't been asked for a day."""
    async with session_scope() as s:
        connected = (await s.scalars(select(ProviderKey.user_id).where(ProviderKey.setting == youtube.TOKEN))).all()
    for user_id in connected:
        try:
            await _read(user_id, now)
        except youtube.NotConnected as exc:  # withdrawn at Google: what was read with it goes too
            async with session_scope() as s:
                await youtube.forget(s, await s.get_one(User, user_id))
                await s.execute(update(Post).where(Post.user_id == user_id, Post.mock.is_(False))
                                .values(viewers=None, viewers_at=None, viewers_note=str(exc)))
        except youtube.YouTubeError as exc:
            log.warning("YouTube's numbers: %s", exc)  # asked again in an hour
    async with session_scope() as s:
        await s.execute(update(Post).where(Post.mock.is_(False), Post.viewers_at < now - KEPT)
                        .values(viewers=None, viewers_at=None))


async def _read(user_id: uuid.UUID, now: datetime) -> None:
    async with session_scope() as s:
        asked = (youtube.channel_of(await s.get_one(User, user_id)) or {}).get("asked_at")
        if asked and now - datetime.fromisoformat(asked) < EVERY:
            return
        token = await youtube.saved_token(s, user_id)
        posts = (await s.scalars(select(Post).where(Post.user_id == user_id, Post.status == PostStatus.posted,
                                                    Post.mock.is_(False)))).all()
    # shortcut: every video every day, two requests each; read old ones less often once a channel has thousands
    async with youtube.Channel(token) as yt:
        channel = await yt.me()
        for post in posts:
            try:
                read = {"viewers": await yt.viewers(post.youtube_id or "", post.created_at), "viewers_at": now,
                        "viewers_note": None}
            except youtube.YouTubeError as exc:
                if exc.again or isinstance(exc, youtube.NotConnected):
                    raise
                read = {"viewers_note": str(exc)}  # what was read before stays until it's too old
            async with session_scope() as s:
                await s.execute(update(Post).where(Post.id == post.id).values(**read))
    async with session_scope() as s:
        user = await s.get_one(User, user_id, with_for_update=True)
        if await s.get(ProviderKey, (user_id, youtube.TOKEN)):  # not disconnected meanwhile
            user.settings = {**user.settings, "youtube": {**channel, "asked_at": now.isoformat()}}


class Shot(NamedTuple):
    start: float  # seconds
    end: float
    said: str
    shown: str  # what its picture was asked to show
    picture: Asset | None


async def shots(session: AsyncSession, video: Asset) -> list[Shot]:
    """The shots of a cut, from what its assembly noted about it; none for a video that wasn't cut here."""
    cut: Asset | None = video
    if "starts" not in video.metadata_:  # the clean version its captions were burned into knows
        cut = await session.scalar(select(Asset).join(AssetLineage, AssetLineage.parent_asset_id == Asset.id).where(
            AssetLineage.child_asset_id == video.id, AssetLineage.relation == "captioned_from"))
    if cut is None or not cut.metadata_.get("starts") or not video.duration_ms:
        return []
    noted = cut.metadata_
    parts = {relation: part for relation, part in (await session.execute(
        select(AssetLineage.relation, Asset).join(Asset, Asset.id == AssetLineage.parent_asset_id)
        .where(AssetLineage.child_asset_id == cut.id))).all()}
    starts = [at / noted.get("fps", 1) for at in noted["starts"]]  # a film's are in frames
    ends = [*starts[1:], video.duration_ms / 1000]
    by_id = {str(part.id): part for part in parts.values()}
    out = []
    for i, (start, end) in enumerate(zip(starts, ends, strict=True)):
        item = noted["items"][i] if "items" in noted else {}  # a film's take or title card
        voice = parts.get(f"narration_{i + 1:02d}")
        picture = by_id.get(item["take"]["asset_id"]) if item.get("take") else parts.get(f"block_{i + 1:02d}")
        out.append(Shot(start, end, voice.metadata_.get("prompt", "") if voice else (item.get("card") or {}).get("text", ""),
                        picture.metadata_.get("prompt", "") if picture else "", picture))
    return out


class Loss(NamedTuple):
    """Shares of the views, from 0 to 1 (more when a part is watched again)."""

    watching: float  # still there at the shot's end
    left: float  # gone during it; below 0 when more came back to it


def losses(curve: list[list[float]], shots: list[Shot]) -> list[Loss]:
    if not curve or not shots:
        return []
    whole = shots[-1].end
    at = [watching(curve, seconds / whole) for seconds in (shots[0].start, *(shot.end for shot in shots))]
    return [Loss(after, before - after) for before, after in pairwise(at)]


def worst(lost: list[Loss]) -> int | None:
    """The shot that loses the most, the first aside: every video loses many at once."""
    i = max(range(1, len(lost)), key=lambda i: lost[i].left, default=None)
    return i if i and lost[i].left > 0 else None


def told(title: str, numbers: dict[str, Any], shots: list[Shot]) -> str:
    """A video and how it was watched, in words for Claude."""
    beside = numbers["better_than"]
    return "\n".join([
        f"Title: {title}",
        f"{shots[-1].end:.0f} s long, {numbers['views']} views, watched for {numbers['average_seconds']} s on average.",
        *([f"It keeps its viewers better than {beside:.0%} of the videos of its length."] if beside is not None else []),
        "Its shots, each with how many of every 100 views were still on at its end:",
        *(f"{i}. {shot.start:.0f} to {shot.end:.0f} s, {loss.watching * 100:.0f} still on, {loss.left * 100:.0f} left during it."
          + (f' Said: "{shot.said}"' if shot.said else "")
          + (f" Shown: {textwrap.shorten(shot.shown, 200, placeholder='…')}" if shot.shown else "")
          for i, (shot, loss) in enumerate(zip(shots, losses(numbers["curve"], shots), strict=True), 1))])


def watching(curve: list[list[float]], at: float) -> float:
    """The share of the views still watching at `at`, 0 to 1 of the video, between the points YouTube gives."""
    i = bisect_left(curve, at, key=lambda point: point[0])
    if i in (0, len(curve)):
        return curve[min(i, len(curve) - 1)][1]
    (x0, y0), (x1, y1) = curve[i - 1], curve[i]
    return y0 + (y1 - y0) * (at - x0) / (x1 - x0)


def stand_in(seconds: float) -> dict[str, Any]:
    """The numbers of a post that never went to YouTube: made up, with a dip two thirds in."""
    curve = [[i / 100, round(0.3 + 0.65 * math.exp(-i / 25) - 0.12 / (1 + math.exp(62 - i)), 3)] for i in range(1, 101)]
    return {"views": 1240, "average_seconds": round(seconds * fmean(share for _, share in curve)), "likes": 86,
            "comments": 9, "shares": 14, "subscribers": 5, "curve": curve, "better_than": 0.62}
