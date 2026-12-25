"""The Cinema cut end to end: takes and title cards in order with cuts and fades, and dialogue, music and SFX
tracks; the exported film has the planned length and order (the preview plans it the same way)."""

from __future__ import annotations

import uuid

import httpx
import pytest
from PIL import Image
from test_pipelines import drain, get, start

from studio.api.main import app as api
from studio.db.models import Asset
from studio.db.session import session_scope
from studio.domain import viewers
from studio.media.ffmpeg import ffmpeg, probe
from studio.media.timeline import FPS, plan
from studio.storage.local import get_storage

RED, GREEN, BLUE, CARD, LATER = "#c81e1e", "#1ec81e", "#1e1ec8", "#101828", "#f0e6c8"


@pytest.fixture
async def client(db, in_memory_queue):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as c:
        yield c


async def upload(client, path) -> dict:
    r = await client.post("/uploads", files={"file": (path.name, path.read_bytes())})
    assert r.status_code == 201, r.text
    return r.json()


async def solid(tmp_path, name: str, color: str, seconds: float, tone: int | None) -> dict:
    dest = tmp_path / f"{name}.mp4"
    audio = ["-f", "lavfi", "-i", f"sine=frequency={tone}:duration={seconds}"] if tone else []
    await ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=24:d={seconds}", *audio,
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", *(["-c:a", "aac", "-shortest"] if tone else []), str(dest))
    return dest


async def sound(tmp_path, name: str, freq: int, seconds: float):
    dest = tmp_path / f"{name}.mp3"
    await ffmpeg("-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}", "-c:a", "libmp3lame", str(dest))
    return dest


async def color_at(film, seconds: float, tmp_path) -> tuple[int, int, int]:
    still = tmp_path / f"at_{seconds:.3f}.png"
    await ffmpeg("-ss", f"{seconds:.3f}", "-i", str(film), "-frames:v", "1", str(still))
    with Image.open(still) as im:
        return im.convert("RGB").getpixel((8, 8))  # a corner: a card's text sits in the middle


def near(rgb: tuple[int, int, int], hex_color: str, tol: int = 40) -> bool:
    want = tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return all(abs(a - b) <= tol for a, b in zip(rgb, want, strict=True))


async def test_the_export_has_the_planned_length_order_and_tracks(client, in_memory_queue, tmp_path):
    red = await upload(client, await solid(tmp_path, "red", RED, 3.0, 440))
    green = await upload(client, await solid(tmp_path, "green", GREEN, 2.0, None))
    blue = await upload(client, await solid(tmp_path, "blue", BLUE, 4.0, 660))
    music = await upload(client, await sound(tmp_path, "music", 220, 12.0))
    line = await upload(client, await sound(tmp_path, "line", 880, 1.5))
    hit = await upload(client, await sound(tmp_path, "hit", 1200, 0.4))
    p = (await client.post("/projects", json={"title": "Colours", "document": {}})).json()

    items = [
        {"card": {"text": "Act one", "subtext": "The harbour", "duration": 2.0, "background": CARD}},
        {"take": {"asset_id": red["id"], "trim_in": 0.5}},
        {"take": {"asset_id": green["id"], "transition": "fade", "volume": 0}},
        {"card": {"text": "Later", "duration": 1.5, "background": LATER, "color": "#101010", "transition": "fade"}},
        {"take": {"asset_id": blue["id"], "trim_out": 2.5}},
    ]
    audio = [
        {"asset_id": music["id"], "track": "music", "start": 0, "volume": 0.6, "fade_in": 1, "fade_out": 2},
        {"asset_id": line["id"], "track": "dialogue", "start": 3.0},
        {"asset_id": hit["id"], "track": "sfx", "start": 5.25, "volume": 0.8},
        {"asset_id": hit["id"], "track": "sfx", "start": 99},  # after the end: left out, never an error
    ]
    run = await start(client, "cinema_export", project_id=p["id"], title="Colours", fade_seconds=0.5, items=items,
                      audio=audio)
    await drain(in_memory_queue)
    done = await get(client, run["id"])
    assert done["status"] == "succeeded", done["error"]

    # the same plan the Cut tab's preview makes
    expected = plan([2.0, 2.5, 2.0, 1.5, 2.5], ["cut", "cut", "fade", "fade", "cut"], 0.5)
    assert done["output"]["frames"] == expected.frames
    async with session_scope() as s:
        film_asset = await s.get(Asset, uuid.UUID(done["output"]["asset_id"]))
    film = get_storage().path_for(film_asset.storage_key)
    info = await probe(film)
    assert info.has_audio and info.width == 320 and info.height == 180
    assert abs(info.duration_ms / 1000 - expected.seconds) <= 2 / FPS

    # each item shows up where the plan puts it (sampled clear of the fades)
    segs = expected.segments
    nexts = [nxt.overlap for nxt in segs[1:]] + [0]
    mids = [(seg.start + (seg.overlap + seg.frames - after) / 2) / FPS for seg, after in zip(segs, nexts, strict=True)]
    colors = [await color_at(film, t, tmp_path) for t in mids]
    for got, want in zip(colors, [CARD, RED, GREEN, LATER, BLUE], strict=True):
        assert near(got, want), (got, want)
    assert film_asset.metadata_["starts"] == [seg.start for seg in expected.segments]

    # what its viewers are followed over once it's posted
    async with session_scope() as s:
        made = await viewers.shots(s, film_asset)
    assert [str(shot.picture.id) if shot.picture else shot.said for shot in made] == [
        "Act one", red["id"], green["id"], "Later", blue["id"]]
    assert [shot.start for shot in made] == [seg.start / FPS for seg in expected.segments]


async def test_a_film_with_subtitles_comes_clean_too_and_with_a_captions_file(client, in_memory_queue, tmp_path):
    sea = await upload(client, await solid(tmp_path, "sea", BLUE, 8.0, 200))
    line = await client.post("/generations", json={"model_id": "eleven-v4", "mode": "tts", "prompt":
                                                   "The lamp has burned for forty years. Nobody knows who lights it, or why."})
    assert line.status_code == 201, line.text
    await drain(in_memory_queue)
    voice = (await client.get(f"/generations/{line.json()['id']}")).json()["assets"][0]
    mine = await upload(client, await sound(tmp_path, "mine", 300, 1.0))
    p = (await client.post("/projects", json={"title": "Lamp", "document": {}})).json()

    # the narration loses its last words where the cut leaves it; a take's own line is spread over its shot
    speech = [{"asset_id": voice["id"], "start": 1.0, "length": 4.0}, {"lines": ["Is anyone up there?"], "start": 6, "length": 1.5},
              {"asset_id": mine["id"], "start": 0.0}]
    told = (await client.post(f"/projects/{p['id']}/subtitles", json={"speech": speech})).json()
    assert told["untimed"] == 1  # nobody timed the words of a recording of your own
    said = " ".join(c["text"].replace("\n", " ") for c in told["cues"])
    assert said.startswith("The lamp has burned for forty years. Nobody knows who") and "why" not in said
    assert said.endswith("Is anyone up there?")
    assert told["cues"][0]["start"] == 1.0 and told["cues"][-1]["start"] == 6.0 and told["cues"][-2]["end"] <= 5.0
    assert all(len(row) <= 42 for c in told["cues"] for row in c["text"].split("\n"))
    # a take cut in two says half of its line in each part
    line = "One two three four, five six seven eight."
    halves = [{"lines": [line], "take_length": 8, "trim_in": at, "length": 4, "start": at} for at in (0, 4)]
    cut_up = (await client.post(f"/projects/{p['id']}/subtitles", json={"speech": halves})).json()["cues"]
    first, second = (" ".join(c["text"].replace("\n", " ") for c in cut_up if (c["start"] < 4) == early) for early in (True, False))
    assert f"{first} {second}" == line and len(first.split()) in (3, 4, 5), (first, second)

    async def shown(*speech: dict) -> list[tuple[float, float]]:
        told = (await client.post(f"/projects/{p['id']}/subtitles", json={"speech": speech})).json()["cues"]
        return [(c["start"], c["end"]) for c in told]

    # a word cut through at both ends doesn't show over the shots around it
    fog = {"lines": ["Fog."], "take_length": 1, "start": 5}
    assert await shown({**fog, "trim_in": 0.2, "length": 0.6}) == [(5, 5.6)]
    # one that's heard whole stays up a moment longer, until another's line comes
    assert await shown(fog) == [(5, 6.4)]
    assert await shown(fog, {**fog, "start": 6.2}) == [(5, 6.2), (6.2, 7.6)]
    assert await shown(fog, {**fog, "start": 5.5}) == [(5, 6), (5.5, 6.9)]  # both talk at once
    phone = (await client.post(f"/projects/{p['id']}/subtitles", json={"speech": speech, "tall": True})).json()
    assert all(len(row) <= 30 for c in phone["cues"] for row in c["text"].split("\n"))

    async def export(**extra) -> dict:
        run = await start(client, "cinema_export", project_id=p["id"], title="Lamp", items=[{"take": {"asset_id": sea["id"]}}],
                          audio=[{"asset_id": voice["id"], "track": "dialogue", "start": 1.0, "length": 4.0}], **extra)
        await drain(in_memory_queue)
        done = await get(client, run["id"])
        assert done["status"] == "succeeded", done["error"]
        return done

    async def words_at(asset: dict, seconds: float) -> bool:
        still = tmp_path / f"words_{asset['id']}_{seconds}.png"
        await ffmpeg("-ss", str(seconds), "-i", str(get_storage().path_for(asset["url"].removeprefix("/media/"))),
                     "-frames:v", "1", str(still))
        with Image.open(still) as im:
            return im.convert("L").crop((0, 120, 320, 170)).getextrema()[1] > 150

    burned = await export(subtitles="burn", speech=speech)
    assert set(burned["files"]) == {"master", "captions"} and burned["output"]["frames"] == 192
    assert await words_at(burned["output_asset"], 2.0) and not await words_at(burned["output_asset"], 5.7)
    assert not await words_at(burned["files"]["master"], 2.0)
    srt = get_storage().path_for(burned["files"]["captions"]["url"].removeprefix("/media/")).read_text(encoding="utf-8")
    assert srt.startswith("1\n00:00:01,000 --> ") and srt.count(" --> ") == len(told["cues"])

    alone = await export(subtitles="file", speech=speech)
    assert set(alone["files"]) == {"captions"} and not await words_at(alone["output_asset"], 2.0)
    # nothing said: the film as it is, with words its last shot cut short to a frame
    silent = await export(subtitles="burn", speech=[], texts=[{"text": "The end", "start": 191 / 24, "length": 1 / 24}])
    assert silent["files"] == {} and silent["output_asset"]["kind"] == "video"


async def test_your_own_clips_keep_the_films_shape(client, in_memory_queue, tmp_path):
    """A phone clip first in a wide film: the film stays wide, with the clip inside it."""
    phone = tmp_path / "phone.mp4"
    await ffmpeg("-f", "lavfi", "-i", f"color=c={RED}:s=180x320:r=30:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(phone))
    mine = await upload(client, phone)
    wide = await upload(client, await solid(tmp_path, "wide", BLUE, 1.0, None))
    p = (await client.post("/projects", json={"title": "Mixed", "document": {}})).json()
    sizes = {}
    for name, takes, aspect in (("mixed", [mine, wide], "16:9"), ("alone", [mine], "16:9"), ("older", [mine], None)):
        run = await start(client, "cinema_export", project_id=p["id"], aspect_ratio=aspect,
                          items=[{"take": {"asset_id": t["id"]}} for t in takes])
        await drain(in_memory_queue)
        done = await get(client, run["id"])
        assert done["status"] == "succeeded", done["error"]
        film = (await client.get(f"/assets/{done['output']['asset_id']}")).json()
        sizes[name] = (film["width"], film["height"])
    assert sizes == {"mixed": (320, 180), "alone": (320, 180), "older": (180, 320)}


async def test_the_cut_lives_in_the_document_and_follows_the_storyboard(client, in_memory_queue, tmp_path):
    music = await upload(client, await sound(tmp_path, "bed", 300, 3.0))
    doc = {"scenes": [{"id": "cone", "shots": [{"id": "sone", "action": "a"}, {"id": "stwo", "action": "b"}]}],
           "cut": {"items": [{"id": "ifirst", "card": {"text": "Title"}}, {"id": "ishot", "shot_id": "stwo"},
                             {"id": "iother", "shot_id": "sone", "volume": 0}],
                   "audio": [{"id": "abed", "track": "music", "asset_id": music["id"], "start": 1.0},
                             {"id": "aline", "track": "dialogue", "asset_id": music["id"], "shot_id": "stwo"}]}}
    p = (await client.post("/projects", json={"title": "Order", "document": doc})).json()
    assert [i["id"] for i in p["document"]["cut"]["items"]] == ["ifirst", "ishot", "iother"]

    # deleting a shot takes it out of the cut, with the dialogue tied to it
    doc["scenes"][0]["shots"] = [{"id": "sone", "action": "a"}]
    r = await client.put(f"/projects/{p['id']}", json={"version": 1, "document": doc})
    cut = r.json()["document"]["cut"]
    assert [i["id"] for i in cut["items"]] == ["ifirst", "iother"] and [a["id"] for a in cut["audio"]] == ["abed"]

    stranger = {**doc, "cut": {"audio": [{"track": "sfx", "asset_id": str(uuid.uuid4())}]}}
    r = await client.put(f"/projects/{p['id']}", json={"version": 2, "document": stranger})
    assert r.status_code == 422 and "assets not found" in r.text

    # a sound the cut plays can't be deleted; once it's out, restoring an old version that had it drops it
    assert (await client.delete(f"/assets/{music['id']}")).status_code == 409
    r = await client.put(f"/projects/{p['id']}", json={"version": 2, "document": {**doc, "cut": {**doc["cut"], "audio": []}}})
    assert r.status_code == 200, r.text
    assert (await client.delete(f"/assets/{music['id']}")).status_code == 204
    r = await client.post(f"/projects/{p['id']}/revisions/1/restore")
    assert r.status_code == 200, r.text
    assert r.json()["document"]["cut"]["audio"] == []
