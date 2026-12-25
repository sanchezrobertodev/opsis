"""A message on the user's phone when a run has a question for them, is done or failed, posted to the address they gave in
Settings (an ntfy topic, or anything else that takes a plain-text POST). Whoever knows a public topic can read it, so a
message says what kind of run it is and links to it, never its title, its words or its error."""

from __future__ import annotations

from datetime import timedelta

import httpx

from studio.config import get_settings
from studio.db.models import RunStatus, User

# a run that stops sooner than this after its user last started, answered or changed it probably has them still there
AWAY = timedelta(minutes=3)
TITLES = {RunStatus.waiting: "Opsis is waiting for you", RunStatus.succeeded: "Opsis: it's done",
          RunStatus.failed: "Opsis: something went wrong"}


def address(user: User) -> str:
    return user.settings.get("phone_url", "")


async def send(url: str, title: str, text: str, path: str) -> None:
    """`path`: the studio's page that opens from the message."""
    link = get_settings().web_origin.rstrip("/") + path
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(url, content=f"{text}\n{link}".encode(), headers={"Title": title, "Click": link})
        r.raise_for_status()
