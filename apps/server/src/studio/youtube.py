"""The user's YouTube channel: connecting it, and what the studio asks of YouTube.

The studio signs in as a Google client of the user's own, whose ID and secret are pasted in Settings beside the provider
keys. What Google hands over after the sign-in, a refresh token, is kept encrypted with them but is never listed, shown
or pasted. Each job trades it for an access token, which lasts an hour.

This file only talks to Google; what a post goes through is in domain/posts.py. Read 2026-12-25:
https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol and
https://developers.google.com/identity/protocols/oauth2/web-server.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from statistics import fmean
from typing import Any, Self
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import anyio
import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from studio import keys
from studio.config import get_settings
from studio.db.models import ProviderKey, User

TOKEN = "youtube_refresh_token"  # its place in provider_keys. Not one of keys.KEYS, so the keys API can't touch it
SCOPES = ("https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly",
          "https://www.googleapis.com/auth/yt-analytics.readonly")
SIGN_IN_S = 900  # how long the user may take at Google
CONSENT_URL = "https://accounts.google.com/o/oauth2/v2/auth"
OAUTH_URL = "https://oauth2.googleapis.com"
API_URL = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3"
REPORT_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
DAYS = ZoneInfo("America/Los_Angeles")  # its reports' days are Pacific time
TOTALS = {"views": "views", "averageViewDuration": "average_seconds", "likes": "likes", "comments": "comments",
          "shares": "shares", "subscribersGained": "subscribers"}
PIECE = 8 << 20  # of a file, per request: YouTube wants multiples of 256 KB, and progress shows after each
# where our words say more than YouTube's
PLAINLY = {
    "quotaExceeded": "your Google project has used up what YouTube allows it a day; it starts again at midnight Pacific time",
    "uploadLimitExceeded": "YouTube won't take more videos from this channel today",
    "youtubeSignupRequired": "this Google account has no YouTube channel yet; make one on youtube.com, then connect again",
    "insufficientPermissions": "the studio may not do this on your channel yet; disconnect it in Settings > YouTube, then connect it again",
}


class YouTubeError(Exception):
    """What went wrong, in words for the user. `again`: there was no clear answer, so the same may work later."""

    def __init__(self, words: str, *, again: bool = False) -> None:
        super().__init__(words)
        self.again = again


class NotConnected(YouTubeError):
    def __init__(self) -> None:
        super().__init__("no YouTube channel is connected; connect yours in Settings > YouTube")


class AddressGone(YouTubeError):
    """YouTube no longer knows the address it gave for a file: they last some days."""


def return_url() -> str:
    """Where Google sends the browser back to; the user's Google client has to list exactly this."""
    return get_settings().web_origin.rstrip("/") + "/settings/youtube"


def has_client() -> bool:
    settings = get_settings()
    return bool(settings.youtube_client_id and settings.youtube_client_secret)


def consent_url() -> str:
    """Google's page that asks the user to let the studio post to their channel."""
    return f"{CONSENT_URL}?" + urlencode({
        "client_id": get_settings().youtube_client_id, "redirect_uri": return_url(), "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        # only this studio can have made it, so nobody else's sign-in can be passed off as the user's
        "state": keys.encrypt(TOKEN).decode()})


async def connect(session: AsyncSession, user: User, *, code: str, state: str) -> None:
    """Trade what Google sent back for the right to post, and keep it. The caller commits."""
    try:
        ours = keys.decrypt(state.encode(), within_s=SIGN_IN_S) == TOKEN
    except InvalidToken:
        ours = False
    if not ours:
        raise YouTubeError("that sign-in is too old or wasn't started here; connect again")
    answer = await _oauth("token", {"code": code, "redirect_uri": return_url(), "grant_type": "authorization_code"})
    token = answer.get("refresh_token", "")
    if not token or not set(SCOPES) <= set(answer.get("scope", "").split()):
        await _oauth("revoke", {"token": token or answer["access_token"]})
        raise YouTubeError("leave every box on Google's page ticked: the studio posts your videos and reads how they "
                           "do, nothing else")
    async with Channel(token) as yt:
        me = await yt.me()
    await keys.save(session, user.id, TOKEN, token)
    user.settings = {**user.settings, "youtube": me}


def channel_of(user: User) -> dict[str, str] | None:
    """The connected channel's {id, title}."""
    return user.settings.get("youtube")


async def saved_token(session: AsyncSession, user_id: uuid.UUID) -> str:
    row = await session.get(ProviderKey, (user_id, TOKEN))
    if row is None:
        raise NotConnected
    try:
        return keys.decrypt(row.ciphertext)
    except InvalidToken:  # KEYS_SECRET was lost
        raise NotConnected from None


async def forget(session: AsyncSession, user: User) -> None:
    await session.execute(delete(ProviderKey).where(ProviderKey.user_id == user.id, ProviderKey.setting == TOKEN))
    user.settings = {k: v for k, v in user.settings.items() if k != "youtube"}


async def disconnect(session: AsyncSession, user: User) -> None:
    """Give the right to post back to Google, then forget the channel. The caller commits."""
    try:
        await _oauth("revoke", {"token": await saved_token(session, user.id)})
    except YouTubeError as exc:
        if exc.again:  # Google couldn't be reached: the studio could still post, so stay connected and say so
            raise
    await forget(session, user)


def _http() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(120, connect=15))


async def _request(http: httpx.AsyncClient, method: str, url: str, **kw: Any) -> httpx.Response:
    try:
        return await http.request(method, url, **kw)
    except httpx.HTTPError as exc:
        raise YouTubeError(f"YouTube couldn't be reached ({type(exc).__name__})", again=True) from exc


async def _oauth(call: str, form: dict[str, str]) -> dict[str, Any]:
    """Google's sign-in service, as the user's client."""
    settings = get_settings()
    if call == "token":
        form = {**form, "client_id": settings.youtube_client_id, "client_secret": settings.youtube_client_secret}
    async with _http() as http:
        r = await _request(http, "POST", f"{OAUTH_URL}/{call}", data=form)
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code == 200:
        return body
    if r.status_code == 429 or r.status_code >= 500:
        raise YouTubeError(f"Google's sign-in service answered {r.status_code}", again=True)
    error = body.get("error")
    if error == "invalid_grant" and form.get("grant_type") == "refresh_token":
        raise NotConnected  # the user withdrew it at Google, or it ran out
    if error == "invalid_client":
        raise YouTubeError("Google doesn't know this client ID and secret; check them in Settings > YouTube")
    raise YouTubeError(f"Google refused the sign-in: {body.get('error_description') or error or r.status_code}")


def _refusal(r: httpx.Response) -> YouTubeError:
    try:
        error = r.json()["error"]
        reason, words = error["errors"][0]["reason"], re.sub(r"<[^>]*>", "", error["message"])
    except (ValueError, KeyError, IndexError, TypeError):
        reason = words = ""
    return YouTubeError(PLAINLY.get(reason) or words[:400] or f"YouTube answered {r.status_code}",
                        again=r.status_code in (408, 429) or r.status_code >= 500)


class Channel:
    """The connected channel, for one job: `async with Channel(token) as yt`."""

    def __init__(self, refresh_token: str) -> None:
        self._refresh_token = refresh_token
        self._access = ""
        self._http = _http()

    async def __aenter__(self) -> Self:
        await self._http.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def _ask(self, method: str, url: str, **kw: Any) -> httpx.Response:
        headers = kw.pop("headers", {})
        for _ in range(2):  # an access token lasts an hour, and a long upload longer
            if not self._access:
                form = {"refresh_token": self._refresh_token, "grant_type": "refresh_token"}
                self._access = (await _oauth("token", form))["access_token"]
            r = await _request(self._http, method, url, headers={**headers, "Authorization": f"Bearer {self._access}"}, **kw)
            if r.status_code != 401:
                break
            self._access = ""
        return r

    async def _json(self, method: str, url: str, **kw: Any) -> dict[str, Any]:
        r = await self._ask(method, url, **kw)
        if r.status_code != 200:
            raise _refusal(r)
        return r.json()

    async def me(self) -> dict[str, str]:
        found = (await self._json("GET", f"{API_URL}/channels", params={"part": "snippet", "mine": "true"})).get("items")
        if not found:
            raise YouTubeError(PLAINLY["youtubeSignupRequired"])
        return {"id": found[0]["id"], "title": found[0]["snippet"]["title"]}

    async def open_upload(self, video: dict[str, Any], *, size: int, mime: str) -> str:
        """Say what's coming; returns the address its file goes to. Nothing shows on the channel until all of it is there."""
        r = await self._ask("POST", f"{UPLOAD_URL}/videos", params={"uploadType": "resumable", "part": "snippet,status"},
                            json=video, headers={"X-Upload-Content-Length": str(size), "X-Upload-Content-Type": mime})
        if r.status_code != 200 or "location" not in r.headers:
            raise _refusal(r)
        return r.headers["location"]

    async def send(self, address: str, piece: bytes, *, at: int, size: int) -> int | str:
        """The next piece of a file, or an empty one to ask how much is there. Returns how many bytes YouTube has, or the
        video's id once it has them all (asked again later, it gives the same answer)."""
        span = f"{at}-{at + len(piece) - 1}" if piece else "*"
        r = await self._ask("PUT", address, content=piece, headers={"Content-Range": f"bytes {span}/{size}"})
        if r.status_code in (200, 201):
            return r.json()["id"]
        if r.status_code == 308:
            have = r.headers.get("range")  # "bytes=0-524287"; none: nothing yet
            return int(have.rsplit("-", 1)[1]) + 1 if have else 0
        if r.status_code in (404, 410):
            raise AddressGone("YouTube closed this upload before it was done")
        raise _refusal(r)

    async def video(self, video_id: str) -> dict[str, Any] | None:
        found = await self._json("GET", f"{API_URL}/videos", params={"part": "status,processingDetails", "id": video_id})
        return next(iter(found.get("items", [])), None)

    async def viewers(self, video_id: str, since: datetime) -> dict[str, Any] | None:
        """How a video has done: its totals, and at each hundredth of it, the share of its views still watching. None until
        YouTube has numbers, two or three days after it's out."""
        first, last = (t.astimezone(DAYS).date().isoformat() for t in (since, datetime.now(UTC)))

        async def report(**what: str) -> list[dict[str, Any]]:
            body = await self._json("GET", REPORT_URL, params={
                "ids": "channel==MINE", "startDate": first, "endDate": last, "filters": f"video=={video_id}", **what})
            names = [h["name"] for h in body.get("columnHeaders", [])]
            return [dict(zip(names, row, strict=True)) for row in body.get("rows", [])]

        totals = await report(metrics=",".join(TOTALS))
        if not totals or not totals[0]["views"]:
            return None
        curve = await report(dimensions="elapsedVideoTimeRatio", metrics="audienceWatchRatio,relativeRetentionPerformance")
        beside = [x for r in curve if (x := r["relativeRetentionPerformance"]) is not None]
        return {**{ours: totals[0][theirs] for theirs, ours in TOTALS.items()},
                "curve": sorted([r["elapsedVideoTimeRatio"], r["audienceWatchRatio"]] for r in curve),
                "better_than": fmean(beside) if beside else None}  # the share of videos its length that keep fewer

    async def set_cover(self, video_id: str, picture: Path, mime: str) -> None:
        await self._json("POST", f"{UPLOAD_URL}/thumbnails/set", params={"videoId": video_id},
                         content=await anyio.Path(picture).read_bytes(), headers={"Content-Type": mime})
