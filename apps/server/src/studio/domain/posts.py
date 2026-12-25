"""A video on its way to the user's YouTube channel, and what became of it.

uploading -> processing -> posted, or failed, canceled or unknown. The worker moves a post on a stretch at a time
(`advance`), and the row holds what it takes to go on after a restart: the address YouTube gave for the file and how much
of it was handed over. A video is never sent twice: the address is saved before any of the file goes there, and after a
lost connection it's asked how much arrived. Only when all of the file may have arrived and the address no longer says is
a post `unknown`, for the user to look on YouTube.

In any mode but live a post is a stand-in: Google is never contacted.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
from sqlalchemy import update
from sqlalchemy.engine import CursorResult

from studio import youtube
from studio.config import get_settings
from studio.db.models import Asset, Post, PostStatus, User
from studio.db.session import session_scope
from studio.domain import viewers
from studio.media.ffmpeg import ffmpeg
from studio.storage.local import get_storage

log = logging.getLogger(__name__)

GOING = (PostStatus.uploading, PostStatus.processing)
TRIES = 8  # without an answer, waiting twice as long each time from 5 s: about 20 minutes in all
SOON_S, LATER_S = 30, 300  # between looks at whether YouTube is done with a video: at first, and after half an hour
WATCHED = timedelta(days=1)


async def advance(post_id: uuid.UUID) -> float | None:
    """Move a post on. Returns the seconds until it should be moved on again, or None once there's nothing left to do."""
    async with session_scope() as s:
        post = await s.get(Post, post_id, with_for_update=True)
        if post is None or post.status not in GOING:
            return None
        asset = await s.get_one(Asset, post.asset_id)
        if post.mock:
            if post.status == PostStatus.processing:
                post.status = PostStatus.posted
                post.viewers, post.viewers_at = viewers.stand_in((asset.duration_ms or 0) / 1000), datetime.now(UTC)
                return None
            post.status, post.sent, post.youtube_id = PostStatus.processing, post.size, f"mock-{post.id.hex[-6:]}"
            return get_settings().mock_run_seconds
        cover = await s.get(Asset, post.cover_asset_id) if post.cover_asset_id else None
    try:
        async with session_scope() as s:
            token = await youtube.saved_token(s, post.user_id)
        async with youtube.Channel(token) as yt:
            if post.status == PostStatus.uploading:
                return await _upload(yt, post, asset)
            return await _watch(yt, post, cover)
    except youtube.YouTubeError as exc:
        return await _stumble(post_id, exc)
    except Exception as exc:  # its file is gone from the disk, say, or an answer nobody expected: don't try forever
        log.exception("post %s", post_id)
        return await _stumble(post_id, youtube.YouTubeError(f"something went wrong here: {exc}", again=True))


def _video(post: Post) -> dict[str, Any]:
    status = {"privacyStatus": post.privacy, "selfDeclaredMadeForKids": post.made_for_kids,
              "containsSyntheticMedia": post.synthetic}
    if post.publish_at:
        status["publishAt"] = post.publish_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"snippet": {"title": post.title, "description": post.description, "tags": post.tags}, "status": status}


async def _upload(yt: youtube.Channel, post: Post, asset: Asset) -> float | None:
    async with session_scope() as s:  # the row stays locked meanwhile, so a post never gets two addresses
        row = await s.get_one(Post, post.id, with_for_update=True)
        if row.status != PostStatus.uploading:
            return None
        begun = row.session_url is not None
        address = row.session_url or await yt.open_upload(_video(row), size=row.size, mime=asset.mime)
        row.session_url = address
    at = await yt.send(address, b"", at=0, size=post.size) if begun else 0
    moved = False
    async with await anyio.open_file(get_storage().path_for(asset.storage_key), "rb") as f:
        while isinstance(at, int):
            await f.seek(at)
            piece = await f.read(youtube.PIECE)
            if not await _sending(post.id, at + len(piece), moved):
                return None  # stopped meanwhile
            try:
                have = await yt.send(address, piece, at=at, size=post.size)
            except youtube.YouTubeError as exc:
                if type(exc) is youtube.YouTubeError and not exc.again:  # refused, so this piece isn't there
                    await _sending(post.id, at, moved)
                raise
            if isinstance(have, int) and have <= at:
                raise youtube.YouTubeError("YouTube isn't taking the file in", again=True)
            at, moved = have, True
    async with session_scope() as s:  # whatever happened to the row meanwhile: the video is there now
        row = await s.get_one(Post, post.id, with_for_update=True)
        row.status, row.youtube_id, row.session_url, row.tries = PostStatus.processing, at, None, 0
    return SOON_S


async def _sending(post_id: uuid.UUID, sent: int, moved: bool) -> bool:
    """Note what's about to be handed over, before it is. False once the user has stopped the post."""
    async with session_scope() as s:
        done: CursorResult = await s.execute(
            update(Post).where(Post.id == post_id, Post.status == PostStatus.uploading)
            .values(sent=sent, updated_at=datetime.now(UTC), **({"tries": 0} if moved else {})))
        return done.rowcount == 1


async def _watch(yt: youtube.Channel, post: Post, cover: Asset | None) -> float | None:
    video = await yt.video(post.youtube_id or "")
    if video is None:
        return await _end(post.id, PostStatus.failed, "it's no longer on YouTube")
    status, processing = video.get("status", {}), video.get("processingDetails", {}).get("processingStatus")
    if status.get("uploadStatus") in ("failed", "rejected", "deleted") or processing in ("failed", "terminated"):
        why = status.get("rejectionReason") or status.get("failureReason") or processing or status["uploadStatus"]
        why = re.sub(r"(?=[A-Z])", " ", why).lower()  # uploaderAccountSuspended
        return await _end(post.id, PostStatus.failed, f"YouTube got the video but won't show it: {why}")
    age = datetime.now(UTC) - post.created_at
    if processing != "succeeded" and status.get("uploadStatus") != "processed":
        if age > WATCHED:
            return await _end(post.id, PostStatus.posted, "YouTube is still working on it after a day; see YouTube Studio")
        async with session_scope() as s:
            await s.execute(update(Post).where(Post.id == post.id).values(updated_at=datetime.now(UTC), tries=0))
        return SOON_S if age < timedelta(minutes=30) else LATER_S
    note = None
    if cover:  # a Short's cover is only taken once YouTube is done with the video
        try:
            await _set_cover(yt, post, cover)
        except youtube.YouTubeError as exc:
            if exc.again and post.tries < TRIES:
                raise
            note = f"YouTube didn't take the cover: {exc}"
    return await _end(post.id, PostStatus.posted, note)


async def _set_cover(yt: youtube.Channel, post: Post, cover: Asset) -> None:
    path, mime = get_storage().path_for(cover.storage_key), cover.mime
    if mime in ("image/jpeg", "image/png"):
        return await yt.set_cover(post.youtube_id or "", path, mime)
    jpeg = get_storage().temp_dir() / f"cover-{post.id.hex}.jpg"
    try:
        await ffmpeg("-i", str(path), "-frames:v", "1", "-q:v", "2", str(jpeg))
        await yt.set_cover(post.youtube_id or "", jpeg, "image/jpeg")
    finally:
        jpeg.unlink(missing_ok=True)


async def _end(post_id: uuid.UUID, status: PostStatus, note: str | None) -> None:
    async with session_scope() as s:
        await s.execute(update(Post).where(Post.id == post_id).values(status=status, note=note, session_url=None))


async def _stumble(post_id: uuid.UUID, exc: youtube.YouTubeError) -> float | None:
    """YouTube refused, or gave no answer: try again in a while, or end the post with what's known of it."""
    async with session_scope() as s:
        post = await s.get_one(Post, post_id, with_for_update=True)
        if post.status not in GOING:
            return None
        if isinstance(exc, youtube.NotConnected):  # its token is of no use any more
            await youtube.forget(s, await s.get_one(User, post.user_id))
        there = post.status == PostStatus.uploading and post.sent >= post.size  # all of it may have arrived
        gone = isinstance(exc, youtube.AddressGone)
        if gone and not there:  # and what did arrive shows nowhere
            post.session_url, post.sent = None, 0
        if (exc.again or (gone and not there)) and post.tries < TRIES:
            post.tries += 1
            return 5.0 * 2 ** (post.tries - 1)
        post.session_url = None
        if post.status == PostStatus.processing:
            post.status, post.note = PostStatus.posted, f"it's on YouTube, but the studio can't follow it there: {exc}"
        elif there:
            post.status = PostStatus.unknown
            post.note = "YouTube never said whether it got all of it; look in YouTube Studio before you post it again"
        else:
            post.status, post.note = PostStatus.failed, str(exc)
    return None
