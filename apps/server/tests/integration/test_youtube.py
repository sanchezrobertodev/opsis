"""Posting to YouTube: the sign-in, a file sent in pieces through restarts and lost answers, and never sent twice.

Google is played by `Google` below, after its own pages; nothing here reaches the real one."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import delete, select, update
from test_pipelines import drain

from studio import keys, youtube
from studio.api.main import app as api
from studio.config import get_settings
from studio.db.models import Asset, Post, PostStatus, ProviderKey, User
from studio.db.session import session_scope
from studio.domain import posts, viewers
from studio.domain.enums import AssetKind, AssetSource, AssetStatus
from studio.storage.local import get_storage
from studio.worker.tasks.maintenance import reap

FILM = bytes(range(256)) * 40  # stands in for a video's bytes
REFRESH = "1//the-refresh-token"


class Google:
    """What arrived at Google, and what it answers next."""

    def __init__(self, router) -> None:
        self.scope = " ".join(youtube.SCOPES)
        self.channel: str | None = "Griffin Tales"
        self.withdrawn = False
        self.down = False
        self.files: dict[str, bytearray] = {}  # an upload's address -> what's there of its file
        self.asked: list[dict] = []  # what each upload said was coming
        self.sizes: dict[str, int] = {}
        self.videos: dict[str, str] = {}  # address -> the video it became
        self.lost = 0  # answers to pieces that never reach the studio
        self.refuse: httpx.Response | None = None  # the next upload
        self.no_piece: httpx.Response | None = None  # of a file
        self.status = {"uploadStatus": "processed"}
        self.processing = "succeeded"
        self.covers: list[tuple[str, bytes]] = []
        self.reports: list[dict] = []  # what was asked about viewers
        self.totals: list[float] = []  # and what's known of them
        self.curve: list[list[float]] = []
        self.no_report: httpx.Response | None = None
        self.revoked: list[str] = []
        router.post("https://oauth2.googleapis.com/token").mock(side_effect=self._token)
        router.post("https://oauth2.googleapis.com/revoke").mock(side_effect=self._revoke)
        router.get(f"{youtube.API_URL}/channels").mock(side_effect=self._channels)
        router.get(f"{youtube.API_URL}/videos").mock(side_effect=self._video)
        router.post(f"{youtube.UPLOAD_URL}/videos").mock(side_effect=self._open)
        router.put(url__startswith="https://upload.example/").mock(side_effect=self._piece)
        router.post(f"{youtube.UPLOAD_URL}/thumbnails/set").mock(side_effect=self._cover)
        router.get(youtube.REPORT_URL).mock(side_effect=self._report)

    def _token(self, request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        assert (form["client_id"], form["client_secret"]) == ("my-client", "my-secret")
        if form["grant_type"] == "authorization_code":
            assert form["redirect_uri"] == "http://localhost:3000/settings/youtube"
            return httpx.Response(200, json={"access_token": "a", "refresh_token": REFRESH, "scope": self.scope})
        if self.withdrawn:
            return httpx.Response(400, json={"error": "invalid_grant", "error_description": "Token has been revoked."})
        assert form["refresh_token"] == REFRESH
        return httpx.Response(200, json={"access_token": "a", "expires_in": 3599})

    def _revoke(self, request: httpx.Request) -> httpx.Response:
        self.revoked.append(parse_qs(request.content.decode())["token"][0])
        return httpx.Response(200, json={})

    def _channels(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            return httpx.Response(503)
        mine = [{"id": "UC1", "snippet": {"title": self.channel}}] if self.channel else []
        return httpx.Response(200, json={"items": mine} if mine else {})

    def _open(self, request: httpx.Request) -> httpx.Response:
        if self.refuse:
            answer, self.refuse = self.refuse, None
            return answer
        address = f"https://upload.example/{len(self.asked)}"
        self.asked.append(json.loads(request.content))
        self.files[address], self.sizes[address] = bytearray(), int(request.headers["x-upload-content-length"])
        return httpx.Response(200, headers={"Location": address})

    def _piece(self, request: httpx.Request) -> httpx.Response:
        address = str(request.url)
        if address not in self.files:
            return httpx.Response(404)
        span, size = request.headers["content-range"].removeprefix("bytes ").split("/")
        file = self.files[address]
        assert int(size) == self.sizes[address]
        if self.no_piece and span != "*":
            return self.no_piece
        if span != "*":
            assert int(span.split("-")[0]) == len(file), "a piece has to start where the last one ended"
            file += request.content
        if len(file) == self.sizes[address]:
            self.videos.setdefault(address, f"video-{len(self.videos)}")
        if self.lost:
            self.lost -= 1
            raise httpx.ReadError("the line dropped")
        if address in self.videos:
            return httpx.Response(200, json={"id": self.videos[address]})
        return httpx.Response(308, headers={"Range": f"bytes=0-{len(file) - 1}"} if file else {})

    def _video(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [{"id": request.url.params["id"], "status": self.status,
                                                    "processingDetails": {"processingStatus": self.processing}}]})

    def _cover(self, request: httpx.Request) -> httpx.Response:
        self.covers.append((request.url.params["videoId"], request.content))
        return httpx.Response(200, json={})

    def _report(self, request: httpx.Request) -> httpx.Response:
        asked = dict(request.url.params)
        self.reports.append(asked)
        if self.no_report:
            return self.no_report
        by = [asked["dimensions"]] if "dimensions" in asked else []
        rows = self.curve if by else [self.totals] if self.totals else []
        return httpx.Response(200, json={"columnHeaders": [{"name": n} for n in [*by, *asked["metrics"].split(",")]],
                                         **({"rows": rows} if rows else {})})  # left out when there's nothing yet


@pytest.fixture
async def client(db, in_memory_queue):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as c:
        yield c
    async with session_scope() as s:
        await s.execute(delete(Post))
        await s.execute(delete(ProviderKey))
        user = await s.get_one(User, get_settings().owner_user_id)
        user.settings = {k: v for k, v in user.settings.items() if k != "youtube"}
    keys.apply({})


@pytest.fixture
async def google(client, respx_mock, monkeypatch) -> Google:
    """A live studio with the user's own Google client saved."""
    monkeypatch.setattr(get_settings(), "provider_mode", "live")
    assert (await client.patch("/budget", json={"provider_mode": "live"})).status_code == 200  # whatever a test before chose
    monkeypatch.setattr(youtube, "PIECE", 4000)
    respx_mock._assert_all_called = False
    for setting, value in (("youtube_client_id", "my-client"), ("youtube_client_secret", "my-secret")):
        assert (await client.put(f"/keys/{setting}", json={"value": value})).status_code == 200
    return Google(respx_mock)


async def sign_in(client) -> httpx.Response:
    page = parse_qs(urlsplit((await client.post("/youtube/sign-in")).json()).query)
    assert page["redirect_uri"] == ["http://localhost:3000/settings/youtube"] and page["client_id"] == ["my-client"]
    return await client.post("/youtube/connect", json={"code": "from-google", "state": page["state"][0]})


async def file(kind: AssetKind, mime: str, data: bytes) -> str:
    async with session_scope() as s:
        user_id = get_settings().owner_user_id
        asset = Asset(user_id=user_id, kind=kind, status=AssetStatus.ready, source=AssetSource.upload, mime=mime,
                      storage_key="", title="A film")
        s.add(asset)
        await s.flush()
        asset.storage_key = f"u/{user_id}/a/{asset.id}/original"
        path = get_storage().path_for(asset.storage_key)
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        return str(asset.id)


async def post(client, asset_id: str, **more) -> httpx.Response:
    return await client.post("/youtube/posts", json={
        "asset_id": asset_id, "title": "The griffin", "description": "A film.", "tags": ["griffin", "tall tales"],
        "privacy": "private", "made_for_kids": False, "synthetic": True, "channel": "Griffin Tales", **more})


async def latest(client, asset_id: str) -> dict:
    return (await client.get("/youtube/posts", params={"asset_id": asset_id})).json()[0]


async def test_connecting_keeps_the_token_out_of_sight_and_takes_only_its_own_sign_in(client, google):
    assert (await client.get("/youtube")).json() == {
        "client": True, "return_url": "http://localhost:3000/settings/youtube", "channel": None, "live": True}
    assert (await sign_in(client)).json()["channel"] == "Griffin Tales"
    async with session_scope() as s:
        kept = await s.scalar(select(ProviderKey.ciphertext).where(ProviderKey.setting == youtube.TOKEN))
    assert REFRESH.encode() not in kept
    listed = await client.get("/keys")  # nor does the keys API know of it
    assert youtube.TOKEN not in listed.text and REFRESH not in listed.text
    assert (await client.put(f"/keys/{youtube.TOKEN}", json={"value": "someone-elses"})).status_code == 404

    for state in ("made-up", keys.encrypt("something else").decode()):
        r = await client.post("/youtube/connect", json={"code": "x", "state": state})
        assert r.status_code == 422 and "wasn't started here" in r.json()["detail"]
    google.scope = youtube.SCOPES[1]  # a box was left unticked on Google's page
    r = await sign_in(client)
    assert r.status_code == 422 and "ticked" in r.json()["detail"] and google.revoked == [REFRESH]
    google.scope, google.channel = " ".join(youtube.SCOPES), None
    assert "no YouTube channel" in (await sign_in(client)).json()["detail"]


async def test_a_video_goes_in_pieces_and_its_cover_follows(client, google, in_memory_queue):
    film, cover = await file(AssetKind.video, "video/mp4", FILM), await file(AssetKind.image, "image/png", b"a picture")
    r = await post(client, film)
    assert r.status_code == 409 and "connect yours" in r.json()["detail"]
    await sign_in(client)
    when = datetime.now(UTC).replace(microsecond=0) + timedelta(days=1)
    assert (await post(client, film, cover_asset_id=cover, publish_at=when.isoformat())).status_code == 201
    assert "on its way" in (await post(client, film, again=True)).json()["detail"]  # a second click
    # nor can its files go meanwhile
    assert "on its way to YouTube" in (await client.delete(f"/assets/{film}")).text
    assert "on its way to YouTube" in (await client.delete(f"/assets/{cover}")).text
    await drain(in_memory_queue)

    done = await latest(client, film)
    assert (done["status"], done["sent"], done["url"], done["note"]) == ("posted", 1, "https://youtu.be/video-0", None)
    assert bytes(google.files["https://upload.example/0"]) == FILM and google.covers == [("video-0", b"a picture")]
    assert google.asked == [{
        "snippet": {"title": "The griffin", "description": "A film.", "tags": ["griffin", "tall tales"]},
        "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True,
                   "publishAt": when.strftime("%Y-%m-%dT%H:%M:%SZ")}}]
    assert "already on YouTube" in (await post(client, film)).json()["detail"]
    for channel in (None, "Another"):  # the form was read before Generation or the channel was switched
        r = await post(client, film, channel=channel, again=True)
        assert r.status_code == 409 and "would go to Griffin Tales" in r.json()["detail"]
    assert len(google.asked) == 1
    assert (await post(client, film, again=True)).status_code == 201


async def test_a_lost_line_goes_on_where_it_stopped_and_never_makes_two_videos(client, google, in_memory_queue):
    await sign_in(client)
    film = await file(AssetKind.video, "video/mp4", FILM)
    google.lost = 1  # YouTube got the first piece, but the studio never heard
    first = uuid.UUID((await post(client, film)).json()["id"])
    assert await posts.advance(first) == 5
    assert (await latest(client, film))["status"] == "uploading"
    assert await posts.advance(first) == posts.SOON_S
    assert bytes(google.files["https://upload.example/0"]) == FILM and len(google.asked) == 1

    # the last piece's answer is lost: asked again, the address says which video it became
    google.lost, youtube.PIECE = 1, len(FILM)
    second = uuid.UUID((await post(client, film, again=True)).json()["id"])
    assert await posts.advance(second) == 5
    r = await client.post(f"/youtube/posts/{second}/stop")
    assert r.status_code == 409 and "too late" in r.json()["detail"]
    assert await posts.advance(second) == posts.SOON_S
    assert (await latest(client, film))["url"] == "https://youtu.be/video-1" and len(google.asked) == 2

    # and if the address has gone by then, nobody knows: it's never sent again by itself
    google.lost = 1
    third = uuid.UUID((await post(client, film, again=True)).json()["id"])
    await posts.advance(third)
    google.files.clear()
    assert await posts.advance(third) is None
    lost = await latest(client, film)
    assert lost["status"] == "unknown" and "look in YouTube Studio" in lost["note"] and len(google.asked) == 3
    assert "may be on YouTube" in (await post(client, film)).json()["detail"]

    # nor when the user takes the permission back before the address is asked
    google.lost = 1
    fourth = uuid.UUID((await post(client, film, again=True)).json()["id"])
    await posts.advance(fourth)
    google.withdrawn = True
    assert await posts.advance(fourth) is None and (await latest(client, film))["status"] == "unknown"


async def test_a_last_piece_thats_refused_is_not_there(client, google):
    await sign_in(client)
    film = await file(AssetKind.video, "video/mp4", FILM)
    pid = uuid.UUID((await post(client, film)).json()["id"])
    youtube.PIECE = len(FILM)
    google.no_piece = httpx.Response(403, json={"error": {"message": "Not today.", "errors": [{"reason": "x"}]}})
    assert await posts.advance(pid) is None
    done = await latest(client, film)
    assert (done["status"], done["note"]) == ("failed", "Not today.")


async def test_an_address_that_ran_out_midway_starts_the_file_over(client, google):
    await sign_in(client)
    film = await file(AssetKind.video, "video/mp4", FILM)
    google.lost = 1
    pid = uuid.UUID((await post(client, film)).json()["id"])
    await posts.advance(pid)
    google.files.clear()  # only part of it was there, so there's no video
    assert await posts.advance(pid) == 10
    assert await posts.advance(pid) == posts.SOON_S and len(google.asked) == 2
    assert bytes(google.files["https://upload.example/1"]) == FILM


async def test_a_refusal_ends_it_in_plain_words(client, google, in_memory_queue):
    await sign_in(client)
    film = await file(AssetKind.video, "video/mp4", FILM)

    async def refused(answer: httpx.Response) -> str:
        google.refuse = answer
        assert (await post(client, film)).status_code == 201  # one that failed doesn't stand in the way
        await drain(in_memory_queue)
        done = await latest(client, film)
        assert done["status"] == "failed" and done["url"] is None
        return done["note"]

    quota = {"error": {"message": "exceeded your <a href='/x'>quota</a>", "errors": [{"reason": "quotaExceeded"}]}}
    assert "midnight Pacific" in await refused(httpx.Response(403, json=quota))
    other = {"error": {"message": "The <code>API</code> is off.", "errors": [{"reason": "accessNotConfigured"}]}}
    assert await refused(httpx.Response(403, json=other)) == "The API is off."

    google.status, google.processing = {"uploadStatus": "rejected", "rejectionReason": "termsOfUse"}, "terminated"
    await post(client, film)
    await drain(in_memory_queue)
    done = await latest(client, film)
    assert done["status"] == "failed" and done["note"].endswith("terms of use")

    google.withdrawn = True  # the user took the permission back on Google's page
    await post(client, film)
    await drain(in_memory_queue)
    assert "connect yours" in (await latest(client, film))["note"]
    assert (await client.get("/youtube")).json()["channel"] is None


async def test_no_answer_for_long_gives_up_on_what_never_arrived(client, google):
    await sign_in(client)
    film = await file(AssetKind.video, "video/mp4", FILM)
    pid = uuid.UUID((await post(client, film)).json()["id"])
    google.lost = 99
    waits = [await posts.advance(pid) for _ in range(posts.TRIES + 1)]
    # each try after the first asks how much is there, and the line drops before that's answered
    assert waits == [5, 10, 20, 40, 80, 160, 320, 640, None]
    assert (await latest(client, film))["status"] == "failed" and not google.videos


async def test_a_file_gone_from_the_disk_ends_it(client, google):
    await sign_in(client)
    film = await file(AssetKind.video, "video/mp4", FILM)
    pid = uuid.UUID((await post(client, film)).json()["id"])
    get_storage().path_for(f"u/{get_settings().owner_user_id}/a/{film}/original").unlink()
    while await posts.advance(pid) is not None:
        pass
    done = await latest(client, film)
    assert done["status"] == "failed" and "No such file" in done["note"]


async def test_the_reaper_wakes_a_post_whose_job_was_lost(client, google, in_memory_queue):
    await sign_in(client)
    film = await file(AssetKind.video, "video/mp4", FILM)
    pid = uuid.UUID((await post(client, film)).json()["id"])
    in_memory_queue.reset()  # the worker was killed
    assert (await reap(datetime.now(UTC)))["posts"] == 0
    async with session_scope() as s:
        await s.execute(update(Post).where(Post.id == pid).values(updated_at=datetime.now(UTC) - timedelta(minutes=11)))
    assert (await reap(datetime.now(UTC)))["posts"] == 1
    await drain(in_memory_queue)
    assert (await latest(client, film))["status"] == "posted"


async def test_stopping_and_disconnecting(client, google, in_memory_queue):
    await sign_in(client)
    film = await file(AssetKind.video, "video/mp4", FILM)
    pid = (await post(client, film)).json()["id"]
    assert (await client.delete("/youtube")).status_code == 409  # one is still on its way
    assert (await client.post(f"/youtube/posts/{pid}/stop")).json()["status"] == "canceled"
    await drain(in_memory_queue)
    assert not google.asked and (await latest(client, film))["status"] == "canceled"

    r = await client.delete("/youtube")
    assert r.json()["channel"] is None and google.revoked == [REFRESH]
    assert (await client.get("/youtube/posts", params={"asset_id": film})).json() == []
    async with session_scope() as s:
        assert await s.scalar(select(ProviderKey).where(ProviderKey.setting == youtube.TOKEN)) is None


async def test_how_its_watched_is_read_once_a_day_and_kept_only_as_long_as_youtube_allows(client, google, in_memory_queue):
    await sign_in(client)
    pid = (await post(client, await file(AssetKind.video, "video/mp4", FILM))).json()["id"]
    await drain(in_memory_queue)
    now = datetime.now(UTC)

    async def after(**time) -> dict:
        await viewers.refresh(now + timedelta(**time))
        return (await client.get(f"/youtube/posts/{pid}/viewers")).json()

    new = await after(minutes=1)  # YouTube takes days
    assert (new["views"], new["curve"], new["note"], new["mock"]) == (None, [], None, False)
    assert google.reports[0]["filters"] == "video==video-0" and google.reports[0]["ids"] == "channel==MINE"
    assert (await client.post(f"/youtube/posts/{pid}/lesson")).status_code == 409

    google.totals, google.curve = [120, 7, 3, 2, 1, 4], [[1.0, 0.35, 0.8], [0.5, 1.1, 0.6]]
    google.channel = "Griffin Stories"
    assert (await after(hours=2))["views"] is None and len(google.reports) == 1
    google.down = True
    assert (await after(hours=24))["views"] is None
    google.down = False
    read = await after(hours=25)
    assert [read[k] for k in ("views", "average_seconds", "likes", "comments", "shares", "subscribers")] == google.totals
    assert read["curve"] == [[0.5, 1.1], [1.0, 0.35]] and read["better_than"] == pytest.approx(0.7)
    assert (await client.get("/youtube")).json()["channel"] == "Griffin Stories"

    google.no_report = httpx.Response(403, json={"error": {"message": "Insufficient Permission", "errors": [
        {"reason": "insufficientPermissions"}]}})
    kept = await after(days=3)
    assert kept["views"] == 120 and "connect it again" in kept["note"]
    assert (await after(days=32))["views"] is None

    google.no_report = None
    assert (await after(days=33))["note"] is None
    google.withdrawn = True  # on Google's own page: what the permission gave goes with it
    gone = await after(days=34)
    assert gone["views"] is None and "no YouTube channel is connected" in gone["note"]
    assert (await client.get("/youtube")).json()["channel"] is None


def test_the_shot_that_loses_the_most_after_the_first():
    shots = [viewers.Shot(0, 4, "It wakes.", "a griffin", None), viewers.Shot(4, 8, "", "a lake", None),
             viewers.Shot(8, 12, "It flies.", "", None)]
    curve = [[0.01, 1.0], [1 / 3, 0.6], [2 / 3, 0.35], [1.0, 0.4]]
    lost = viewers.losses(curve, shots)
    assert [round(x.left, 2) for x in lost] == [0.4, 0.25, -0.05] and viewers.worst(lost) == 1
    assert viewers.watching(curve, 0.5) == pytest.approx(0.475)
    assert viewers.worst(lost[:1]) is None and viewers.worst([]) is None and viewers.losses([], shots) == []
    told = viewers.told("Griffin", {"views": 9, "average_seconds": 5, "better_than": 0.7, "curve": curve}, shots).splitlines()
    assert "better than 70%" in told[2]
    assert told[-3:] == ['1. 0 to 4 s, 60 still on, 40 left during it. Said: "It wakes." Shown: a griffin',
                         "2. 4 to 8 s, 35 still on, 25 left during it. Shown: a lake",
                         '3. 8 to 12 s, 40 still on, -5 left during it. Said: "It flies."']


async def test_a_stand_in_never_reaches_google(client, in_memory_queue, respx_mock):
    film = await file(AssetKind.video, "video/mp4", FILM)  # mock mode, no Google client, nothing connected
    assert "isn't live" in (await post(client, film)).json()["detail"]  # the form said it goes to a channel
    assert (await post(client, film, channel=None)).json()["mock"] is True
    await drain(in_memory_queue)
    done = await latest(client, film)
    assert (done["status"], done["url"], done["mock"]) == ("posted", None, True)
    assert (await post(client, film, channel=None)).status_code == 201  # nothing is there twice
    assert (await client.post("/youtube/sign-in")).status_code == 422


@pytest.mark.parametrize("wrong", [
    {"title": " "}, {"title": "a < b"}, {"description": "é" * 2501}, {"tags": ["x" * 250, "y" * 250]}, {"tags": ["a,b"]},
    {"privacy": "public", "publish_at": "2999-01-01T00:00:00Z"}, {"publish_at": "2020-01-01T00:00:00Z"}])
async def test_what_youtube_would_refuse_is_refused_first(client, wrong):
    film = await file(AssetKind.video, "video/mp4", FILM)
    assert (await post(client, film, **wrong)).status_code == 422
    async with session_scope() as s:
        assert await s.scalar(select(Post.status).where(Post.asset_id == uuid.UUID(film))) is None


def test_every_post_status_ends_or_goes_on():
    assert set(posts.GOING) | {PostStatus.posted, PostStatus.failed, PostStatus.canceled, PostStatus.unknown} == set(PostStatus)
