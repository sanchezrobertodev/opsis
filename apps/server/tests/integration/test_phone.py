"""A message on the phone when a run waits for its user, is done or failed (studio/phone.py)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import update
from test_pipelines import drain, get, start

from studio import phone
from studio.api.main import app as api
from studio.db.models import PipelineRun
from studio.db.session import session_scope
from studio.worker.app import app as worker

TOPIC = "https://ntfy.example/runs-7f3k2m9q"


@pytest.fixture
async def client(db, in_memory_queue):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as c:
        yield c


@pytest.fixture
async def inbox(client, respx_mock):
    """The phone's address, saved; what arrives there."""
    route = respx_mock.post(TOPIC).respond(200)
    assert (await client.put("/settings/phone", json={"url": TOPIC})).json() == {"url": TOPIC}
    test = route.calls.last.request
    assert test.headers["title"] == "Opsis" and test.headers["click"] == "http://localhost:3000/runs"
    route.calls.clear()
    yield route.calls
    await client.put("/settings/phone", json={"url": ""})


def messages(calls) -> list[tuple[str, str]]:
    return [(c.request.headers["title"], c.request.content.decode()) for c in calls]


async def test_an_address_is_saved_only_if_it_takes_a_message(client, respx_mock):
    async def refused(url: str) -> str:
        r = await client.put("/settings/phone", json={"url": url})
        assert r.status_code == 422, r.text
        assert (await client.get("/settings/phone")).json() == {"url": ""}
        return r.json()["detail"]

    for url in ("runs-7f3k2m9q", "https://ntfy.example", "file:///etc/passwd", "https://ntfy.example/a b"):
        assert "whole address" in await refused(url)
    route = respx_mock.post(TOPIC).respond(404)
    assert "it answered 404" in await refused(TOPIC)
    route.mock(side_effect=httpx.ConnectError("no such host"))
    assert "nothing answered" in await refused(TOPIC)


async def test_it_says_what_a_run_needs_and_never_what_it_is_about(client, in_memory_queue, inbox, monkeypatch):
    monkeypatch.setattr(phone, "AWAY", timedelta(0))
    run = await start(client, "faceless", topic="The keeper of the last lighthouse", minutes=0.5, resolution="720p",
                      music=False, captions=False, thumbnail=False)
    await drain(in_memory_queue)
    link = f"http://localhost:3000/runs/{run['id']}"
    assert messages(inbox) == [("Opsis is waiting for you", f"Faceless video: Approve the script\n{link}")]
    assert inbox.last.request.headers["click"] == link
    inbox.clear()
    await client.post(f"/pipelines/{run['id']}/checkpoints/review", json={"choice": "approve"})
    await drain(in_memory_queue)
    assert messages(inbox) == [("Opsis: it's done", f"Faceless video\n{link}")]
    inbox.clear()
    run = await start(client, "sequence", model_id="veo-3.1", shots=[
        {"prompt": "a griffin [[mock:fail=invalid_request]]", "duration": 4}, {"prompt": "it lands", "duration": 4}])
    await drain(in_memory_queue)
    assert (await get(client, run["id"]))["status"] == "failed"
    assert messages(inbox) == [("Opsis: something went wrong", f"Shot sequence\nhttp://localhost:3000/runs/{run['id']}")]


async def test_it_waits_until_you_have_been_away_for_a_while(client, in_memory_queue, inbox, monkeypatch):
    message, held = worker.tasks["pipeline.message"], []
    send = message.func

    async def later(**args) -> None:
        held.append(args)

    monkeypatch.setattr(message, "func", later)
    run = await start(client, "compare", prompt="a fox", entries=[{"model_id": "kling-4.0"}, {"model_id": "veo-3.1"}])
    await drain(in_memory_queue)
    job = next(j for j in in_memory_queue.jobs.values() if j["task_name"] == "pipeline.message")
    assert timedelta(minutes=2) < job["scheduled_at"] - datetime.now(UTC) <= phone.AWAY
    await send(**held[0])
    assert [text.split("\n")[0] for _, text in messages(inbox)] == ["Compare models: Pick the best take"]

    async with session_scope() as s:  # answered an hour later, which finishes it at once: they're here
        await s.execute(update(PipelineRun).values(updated_at=datetime.now(UTC) - timedelta(hours=1)))
    pick = next(st for st in (await get(client, run["id"]))["steps"] if st["key"] == "pick")
    await client.post(f"/pipelines/{run['id']}/checkpoints/pick", json={"choice": pick["options"][0]["value"]})
    await drain(in_memory_queue)
    assert (await get(client, run["id"]))["status"] == "succeeded"
    await send(**held[0])
    assert len(held) == 1 and len(inbox) == 1
