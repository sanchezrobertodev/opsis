"""`post.advance`: a video on its way to YouTube, a stretch at a time (domain/posts.py). `post.viewers`: how those that are
up are watched (domain/viewers.py)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from procrastinate.exceptions import AlreadyEnqueued

from studio.domain import posts, viewers
from studio.worker.app import Q_INGEST, Q_MAINT, app


async def defer_post(post_id: uuid.UUID, delay: float = 0) -> None:
    try:
        await post_advance.configure(queueing_lock=f"post:{post_id}", schedule_in={"seconds": delay} if delay else None
                                     ).defer_async(post_id=str(post_id))
    except AlreadyEnqueued:
        pass  # one waiting is enough: it reads the latest state


@app.task(name="post.advance", queue=Q_INGEST)
async def post_advance(post_id: str) -> None:
    delay = await posts.advance(uuid.UUID(post_id))
    if delay is not None:
        await defer_post(uuid.UUID(post_id), delay)


@app.periodic(cron="41 * * * *")
@app.task(name="post.viewers", queue=Q_MAINT, queueing_lock="post.viewers")
async def post_viewers(timestamp: int) -> None:
    await viewers.refresh(datetime.now(UTC))
