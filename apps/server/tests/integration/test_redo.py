"""One take of a run made again, or a finished run changed: only what's made from it is made again, the take before it
stays within reach, and the price is known first."""

from __future__ import annotations

import uuid
from contextlib import suppress
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select
from test_faceless import answer, steps_of
from test_pipelines import drain, get, start

from studio.api.main import app as api
from studio.db.models import Asset, JobEvent, PipelineStep, StepStatus
from studio.db.session import session_scope

SCRIPT = ("Every spring a crowded hive sends its scouts out to look for a new home in the old trees nearby. "
          "Back on the swarm they dance, and each dance is a vote for the hollow that scout liked best.")
EPISODE = {"script": SCRIPT, "title": "How bees vote", "format": "motion", "theme": "education", "style": "colorful-3d",
           "resolution": "720p", "review_script": False, "thumbnail": False}


@pytest.fixture
async def client(db, in_memory_queue):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as c:
        yield c


async def _made(client, queue, **inp) -> dict:
    run = await start(client, "faceless", **EPISODE, **inp)
    await drain(queue)
    done = await get(client, run["id"])
    assert done["status"] == "succeeded", done["error"]
    return done


async def _redo(client, run: dict, key: str, **body) -> httpx.Response:
    return await client.post(f"/pipelines/{run['id']}/steps/{key}/redo", json=body)


async def _again(client, queue, run: dict, key: str, **body) -> dict:
    r = await _redo(client, run, key, **body)
    assert r.status_code == 200, r.text
    await drain(queue)
    return await get(client, run["id"])


def _takes(run: dict) -> dict[str, str]:
    return {s["key"]: s["generation_id"] for s in run["steps"] if s["generation_id"]}


def _changed(before: dict, after: dict) -> set[str]:
    return {k for k, take in _takes(after).items() if _takes(before).get(k) != take}


async def _step(run: dict, key: str) -> PipelineStep:
    async with session_scope() as s:
        return (await s.execute(select(PipelineStep).where(PipelineStep.run_id == uuid.UUID(run["id"]),
                                                           PipelineStep.key == key))).scalar_one()


async def test_a_picture_made_again_remakes_only_what_shows_it_and_the_first_one_comes_back_free(client, in_memory_queue):
    done = await _made(client, in_memory_queue)
    async with session_scope() as s:
        events = await s.scalar(select(func.count()).select_from(JobEvent))
    price = (await client.post(f"/pipelines/{done['id']}/steps/still[b02]/redo/estimate", json={})).json()
    assert set(price["by_key"]) == {"still[b02]", "clip[b02]"} and price["generations"] == 2
    async with session_scope() as s:
        assert await s.scalar(select(func.count()).select_from(JobEvent)) == events
    assert await get(client, done["id"]) == done  # pricing it changed nothing

    words = "A bee waves two flags. Bright 3D"
    r = await _redo(client, done, "still[b02]", prompt=words)
    assert r.json()["status"] == "running" and r.json()["output_asset"] == done["output_asset"]  # there until the new one
    await drain(in_memory_queue)
    new = await get(client, done["id"])
    assert new["status"] == "succeeded", new["error"]
    assert _changed(done, new) == {"still[b02]", "clip[b02]"}
    assert new["output_asset"]["id"] != done["output_asset"]["id"]
    still, clip = steps_of(new)["still[b02]"], steps_of(new)["clip[b02]"]
    assert still["prompt"] == words and clip["prompt"].startswith("A bee waves two flags")  # the clip goes by them too
    assert still["earlier"]["id"] == steps_of(done)["still[b02]"]["output"]["asset_id"] and clip["earlier"] is None

    for take in (done, new):  # back to the first one, and forth: both videos are made already
        price = (await client.post(f"/pipelines/{done['id']}/steps/still[b02]/redo/estimate", json={"earlier": True})).json()
        assert price["generations"] == 0
        back = await _again(client, in_memory_queue, done, "still[b02]", earlier=True)
        assert back["status"] == "succeeded" and back["output_asset"]["id"] == take["output_asset"]["id"]
        assert _takes(back) == _takes(take)

    async with session_scope() as s:  # its clip deleted since, the first picture needs another
        clip = await s.get(Asset, uuid.UUID(steps_of(done)["clip[b02]"]["output"]["asset_id"]))
        clip.deleted_at = func.now()
    price = (await client.post(f"/pipelines/{done['id']}/steps/still[b02]/redo/estimate", json={"earlier": True})).json()
    assert set(price["by_key"]) == {"clip[b02]"}
    async with session_scope() as s:
        first = await s.get(Asset, uuid.UUID(steps_of(done)["still[b02]"]["output"]["asset_id"]))
        first.deleted_at = func.now()
    assert steps_of(await get(client, done["id"]))["still[b02]"]["earlier"] is None
    assert (await _redo(client, done, "still[b02]", earlier=True)).status_code == 409


async def test_a_line_read_again_keeps_its_clip_and_the_music(client, in_memory_queue):
    done = await _made(client, in_memory_queue)
    words = "They dance to vote, and the best dancer of them all wins the hive its next home."
    price = (await client.post(f"/pipelines/{done['id']}/steps/voice[b02]/redo/estimate", json={"prompt": words})).json()
    assert set(price["by_key"]) == {"voice[b02]"}
    new = await _again(client, in_memory_queue, done, "voice[b02]", prompt=words)
    assert new["status"] == "succeeded", new["error"]
    assert _changed(done, new) == {"voice[b02]"}
    assert new["output_asset"]["id"] != done["output_asset"]["id"]
    assert words in (await _step(new, "captions")).input["narrations"]


async def test_a_new_narrator_keeps_the_script_the_pictures_the_clips_and_the_music(client, in_memory_queue):
    run = await start(client, "faceless", topic="How bees vote", format="motion", theme="education", minutes=0.5,
                      style="colorful-3d", resolution="720p", thumbnail=False)
    await drain(in_memory_queue)
    await answer(client, run["id"], "review", "approve")
    await drain(in_memory_queue)
    done = await get(client, run["id"])
    body = {"input": {**done["input"], "voice": {"voice_id": "BNgbHR0DNeZixGQVzloa"}}}
    price = (await client.post(f"/pipelines/{run['id']}/revise/estimate", json=body)).json()
    voices = {k for k in _takes(done) if k.startswith("voice[")}
    assert set(price["by_key"]) == voices and price["claude_live_usd"] == 0
    r = await client.post(f"/pipelines/{run['id']}/revise", json=body)
    assert r.status_code == 200 and r.json()["output_asset"] == done["output_asset"]
    await drain(in_memory_queue)
    new = await get(client, run["id"])
    assert new["status"] == "succeeded", new["error"]
    assert _changed(done, new) == voices and steps_of(new)["script"]["output"] == steps_of(done)["script"]["output"]
    assert all(steps_of(new)[k]["earlier"] is None for k in voices)  # the old narrator isn't a take of this one


async def test_a_new_take_that_fails_or_is_stopped_leaves_the_one_there_was(client, in_memory_queue):
    done = await _made(client, in_memory_queue, music=False)
    failed = await _again(client, in_memory_queue, done, "clip[b01]", prompt="Bees [[mock:fail=invalid_request]]")
    assert failed["status"] == "succeeded" and failed["output_asset"] == done["output_asset"]
    assert _takes(failed) == _takes(done)
    clip = steps_of(failed)["clip[b01]"]
    assert "the one before it stays" in clip["error"] and clip["prompt"] == steps_of(done)["clip[b01]"]["prompt"]

    r = await _redo(client, done, "still[b01]")
    assert r.status_code == 200, r.text
    stopped = (await client.post(f"/pipelines/{done['id']}/cancel")).json()
    assert stopped["status"] == "succeeded" and _takes(stopped) == _takes(done)  # as finished as it was
    await drain(in_memory_queue)
    assert _takes(await get(client, done["id"])) == _takes(done)

    # stopped once its picture is in: the video there is stays, and a retry goes on from the new picture
    r = await _redo(client, done, "still[b01]")
    while _takes(now := await get(client, done["id"])).get("clip[b01]") == _takes(done)["clip[b01]"]:
        with suppress(AssertionError):  # there's more to do
            await drain(in_memory_queue, rounds=1)
    stopped = (await client.post(f"/pipelines/{done['id']}/cancel")).json()
    assert stopped["status"] == "canceled" and stopped["output_asset"] == done["output_asset"]
    await client.post(f"/pipelines/{done['id']}/retry")
    await drain(in_memory_queue)
    again = await get(client, done["id"])
    assert again["status"] == "succeeded" and _changed(done, again) == {"still[b01]", "clip[b01]"}
    assert _takes(again)["still[b01]"] == _takes(now)["still[b01]"]


async def test_a_take_is_not_made_again_while_its_clip_renders_or_past_the_cap(client, in_memory_queue, monkeypatch):
    from studio.api.routers import pipelines

    done = await _made(client, in_memory_queue, music=False)

    async def pretend(session, model_id, *args, **kwargs):
        return (Decimal("0.75"),) * 2

    monkeypatch.setattr(pipelines, "quick_estimate", pretend)
    r = await _redo(client, done, "still[b01]", cap_usd=1)
    assert r.status_code == 422 and r.json()["needs_cap_usd"] == 1.5
    assert await get(client, done["id"]) == done

    async with session_scope() as s:
        clip = await s.get(PipelineStep, (await _step(done, "clip[b01]")).id)
        clip.status = StepStatus.running
    r = await _redo(client, done, "still[b01]")
    assert r.status_code == 409 and "Clip 1 is being made from it" in r.json()["detail"]
    assert (await _redo(client, done, "cut")).status_code == 404  # only takes
    assert (await _redo(client, done, "still[b01]", earlier=True)).status_code == 409


async def test_a_picture_made_again_at_the_stop_is_asked_about_again(client, in_memory_queue):
    run = await start(client, "faceless", **EPISODE, music=False, review_pictures=True)
    await drain(in_memory_queue)
    held = await get(client, run["id"])
    assert held["status"] == "waiting"
    price = (await client.post(f"/pipelines/{run['id']}/steps/still[b01]/redo/estimate", json={})).json()
    assert set(price["by_key"]) == {"still[b01]"}  # its clip waits for the answer
    r = await _redo(client, held, "still[b01]", prompt="One bee, close up")
    with suppress(AssertionError):  # there's more to do
        await drain(in_memory_queue, rounds=1)
    drawing = steps_of(await get(client, run["id"]))  # the question stays, with the others, but isn't answered yet
    assert drawing["pictures"]["status"] == "waiting" and drawing["still[b01]"]["status"] != "succeeded"
    assert drawing["still[b01]"]["earlier"]["id"] == steps_of(held)["still[b01]"]["output"]["asset_id"]
    r = await client.post(f"/pipelines/{run['id']}/checkpoints/pictures", json={"choice": "approve"})
    assert r.status_code == 409 and "Image 1 is being made again" in r.json()["detail"]
    await drain(in_memory_queue)
    again = await get(client, run["id"])
    assert again["status"] == "waiting" and _changed(held, again) == {"still[b01]"}
    pictures = (await _step(again, "pictures")).input["pictures"]
    assert pictures[0] == steps_of(again)["still[b01]"]["output"]["asset_id"] != steps_of(held)["still[b01]"]["output"]["asset_id"]
    await answer(client, run["id"], "pictures", "approve")
    await drain(in_memory_queue)
    done = await get(client, run["id"])
    assert done["status"] == "succeeded" and steps_of(done)["clip[b01]"]["prompt"].startswith("One bee, close up")

    # on the finished video the question comes back only for the new picture, and going back needs no answer
    asked = await _again(client, in_memory_queue, done, "still[b02]")
    assert asked["status"] == "waiting" and _changed(done, asked) == {"still[b02]"}
    price = (await client.get(f"/pipelines/{run['id']}/checkpoints/pictures/estimate")).json()
    assert set(price["by_key"]) == {"clip[b02]"}
    back = await _again(client, in_memory_queue, done, "still[b02]", earlier=True)
    assert back["status"] == "succeeded" and back["output_asset"]["id"] == done["output_asset"]["id"]

