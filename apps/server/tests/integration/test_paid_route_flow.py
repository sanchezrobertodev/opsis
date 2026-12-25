"""A paid route end to end (Seedance 2.6 Flash on Replicate) with Replicate's HTTP mocked.

Real API, real worker task code, real Postgres; only api.replicate.com is faked. Pins what matters for
money: the estimate, the reservation -> release + charge ledger trail, the confirmation threshold, and
that an input is uploaded once and then reused.
"""

from __future__ import annotations

import io
import json
import uuid
from decimal import Decimal

import httpx
import pytest
import respx
from PIL import Image
from sqlalchemy import delete, select

from studio.api.main import app as api
from studio.config import get_settings
from studio.db.models import AssetProviderUpload, GenerationAttempt, ProviderRouteHealth, SpendLedger
from studio.db.session import session_scope
from studio.domain.enums import AttemptStatus, ErrorClass
from studio.media.mock_media import make_video
from studio.worker.tasks.generation import run_ingest, run_poll, run_submit

R = "https://api.replicate.com/v1"
DELIVERY = "https://replicate.delivery/test/output.mp4"


@pytest.fixture
async def mp4_bytes(tmp_path):
    dest = tmp_path / "clip.mp4"
    await make_video(dest, tmp_path / "w", model_id="seedance-2.6-flash", mode="i2v", prompt="t", duration=1,
                     resolution="720p", aspect="16:9")
    return dest.read_bytes()


@pytest.fixture
def live(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "provider_mode", "live")
    monkeypatch.setattr(s, "replicate_api_token", "test-token")
    monkeypatch.setattr(s, "fal_key", "")  # only Replicate is configured, so routing must pick it


@pytest.fixture
def http():
    """Fake api.replicate.com for the duration of a test (anything unmocked raises)."""
    with respx.mock(assert_all_called=False) as router:
        yield router


@pytest.fixture
async def client(db, in_memory_queue, live):
    async with session_scope() as s:  # failures in earlier tests would leave a route's breaker open here
        await s.execute(delete(ProviderRouteHealth))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as c:
        yield c


async def upload_image(client) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (854, 480), (30, 90, 160)).save(buf, "PNG")
    r = await client.post("/uploads", files={"file": ("frame.png", buf.getvalue(), "image/png")})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def run(gen_id: uuid.UUID) -> None:
    await run_submit(gen_id)
    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(GenerationAttempt.generation_id == gen_id)
                                   .order_by(GenerationAttempt.attempt_no.desc()))).scalars().first()
    assert attempt is not None, "no attempt was created"
    await run_poll(attempt.id)
    await run_ingest(attempt.id)


def mock_replicate(http: respx.MockRouter, mp4: bytes) -> dict[str, respx.Route]:
    return {
        "files": http.post(f"{R}/files").respond(201, json={"id": "f1", "urls": {"get": f"{R}/files/f1"}}),
        "predict": http.post(f"{R}/models/bytedance/seedance-2.6-flash/predictions").mock(
            side_effect=lambda req: httpx.Response(201, json={"id": f"p-{uuid.uuid4().hex[:6]}", "status": "starting"})),
        "status": http.get(url__regex=rf"{R}/predictions/p-\w+").respond(
            200, json={"status": "succeeded", "output": DELIVERY, "metrics": {"predict_time": 38.0}}),
        "delivery": http.get(DELIVERY).respond(200, content=mp4, headers={"content-type": "video/mp4"}),
    }


async def test_seedance_on_replicate_charges_the_estimate_and_caches_the_upload(client, http, mp4_bytes):
    routes = mock_replicate(http, mp4_bytes)
    image_id = await upload_image(client)
    body = {"model_id": "seedance-2.6-flash", "mode": "i2v", "prompt": "the ship sails out of the harbor",
            "params": {"duration": 4, "resolution": "720p"}, "media": [{"role": "start_image", "asset_id": image_id}],
            "route_policy": "cheapest_healthy"}

    est = (await client.post("/registry/estimate", json=body)).json()
    assert est["chosen_route_id"] == "seedance-2.6-flash@replicate"
    assert est["estimate_usd"] == pytest.approx(4 * 0.1015)

    budget_before = (await client.get("/budget")).json()
    gen = (await client.post("/generations", json=body)).json()
    await run(uuid.UUID(gen["id"]))
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert done["status"] == "succeeded", done["error_message"]
    assert done["actual_cost_usd"] == pytest.approx(0.4060)
    assert done["assets"][0]["kind"] == "video"

    sent = json.loads(routes["predict"].calls.last.request.content)["input"]
    assert sent["image"] == f"{R}/files/f1"  # uploaded once, referenced by Files API URL
    assert sent["duration"] == 4 and sent["resolution"] == "720p" and sent["prompt"].startswith("the ship")

    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalar_one()
        ledger = {e.entry_type.value: e.amount_usd for e in (await s.execute(
            select(SpendLedger).where(SpendLedger.generation_attempt_id == attempt.id))).scalars()}
        cached = (await s.execute(select(AssetProviderUpload).where(
            AssetProviderUpload.asset_id == uuid.UUID(image_id)))).scalar_one()
    assert ledger == {"reservation": Decimal("0.406000"), "release": Decimal("-0.406000"), "charge": Decimal("0.406000")}
    assert cached.provider == "replicate" and cached.remote_ref == f"{R}/files/f1"
    budget_after = (await client.get("/budget")).json()
    assert budget_after["today_usd"] - budget_before["today_usd"] == pytest.approx(0.4060)
    assert budget_after["reserved_usd"] == budget_before["reserved_usd"]

    history = (await client.get("/budget/history")).json()
    entry = next(e for e in history["entries"] if e["generation_id"] == gen["id"])
    assert entry == {**entry, "kind": "generation", "amount_usd": pytest.approx(0.4060),
                     "label": "the ship sails out of the harbor", "model_id": "seedance-2.6-flash"}
    assert any(p["provider"] == "replicate" and p["name"] == "Replicate" and p["usd"] >= 0.4060 for p in history["by_provider"])

    # Second take with the same start frame reuses the upload.
    gen2 = (await client.post("/generations", json=body)).json()
    await run(uuid.UUID(gen2["id"]))
    assert routes["files"].call_count == 1


async def test_expensive_runs_need_confirmation(client, http, mp4_bytes):
    mock_replicate(http, mp4_bytes)
    body = {"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a long take",
            "params": {"duration": 30, "resolution": "720p"}, "route_policy": "cheapest_healthy"}
    r = await client.post("/generations", json=body)
    assert r.status_code == 409
    problem = r.json()
    assert problem["code"] == "confirmation_required"
    assert problem["estimate_usd"] == pytest.approx(30 * 0.1015)
    r = await client.post("/generations", json={**body, "confirm_cost_usd": problem["estimate_usd"]})
    assert r.status_code == 201


async def test_rejected_key_fails_over_and_explains(client, http):
    http.post(f"{R}/models/bytedance/seedance-2.6-flash/predictions").respond(401, json={"detail": "Invalid token."})
    body = {"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "x", "params": {"duration": 4, "resolution": "720p"},
            "route_policy": "cheapest_healthy"}
    gen = (await client.post("/generations", json=body)).json()
    gid = uuid.UUID(gen["id"])
    await run_submit(gid)  # 401 -> route unavailable -> failover requeues
    await run_submit(gid)  # nothing else is configured -> fails with the reasons
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert done["status"] == "failed" and done["error_code"] == "route_unavailable"
    assert "no API key for fal.ai" in done["error_message"]
    budget = (await client.get("/budget")).json()
    assert budget["reserved_usd"] == 0  # the failed attempt's reservation was released


async def test_a_pinned_provider_runs_there_and_never_falls_back(client, http, monkeypatch):
    """The Create form's Provider choice: fal is dearer than Replicate, but a take pinned to it is priced and sent
    there, and when fal refuses it, it fails instead of moving to Replicate."""
    monkeypatch.setattr(get_settings(), "fal_key", "test-key")
    fal = http.post("https://queue.fal.run/bytedance/seedance-2.6/flash/text-to-video").respond(401, json={"detail": "bad key"})
    replicate = http.post(f"{R}/models/bytedance/seedance-2.6-flash/predictions").respond(201, json={"id": "p-1"})
    body = {"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "x", "params": {"duration": 4, "resolution": "720p"}}
    auto = (await client.post("/registry/estimate", json=body)).json()
    assert auto["chosen_route_id"] == "seedance-2.6-flash@replicate"

    body["route_policy"] = "pinned:seedance-2.6-flash@fal"
    pinned = (await client.post("/registry/estimate", json=body)).json()
    assert pinned["chosen_route_id"] == "seedance-2.6-flash@fal" and pinned["estimate_usd"] > auto["estimate_usd"]

    gen = (await client.post("/generations", json=body)).json()
    gid = uuid.UUID(gen["id"])
    await run_submit(gid)  # 401 -> route unavailable -> failover requeues
    await run_submit(gid)  # the pin leaves no other route -> fails
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert done["status"] == "failed" and done["error_code"] == "route_unavailable"
    assert fal.call_count == 1 and not replicate.called


async def test_a_prompt_limit_counts_what_the_director_adds(client, monkeypatch):
    """Veo on Runway takes 1,000 characters: a prompt under it that the director's look pushes over is refused at
    the estimate, not accepted and then failed by the worker (which routes on the compiled prompt)."""
    monkeypatch.setattr(get_settings(), "runway_api_key", "rw-key")
    body = {"model_id": "veo-3.1", "mode": "t2v", "prompt": "a lighthouse keeper climbs the stairs " * 26,
            "params": {"duration": 8}, "route_policy": "pinned:veo-3.1@runway"}
    assert len(body["prompt"]) < 1000
    plain = (await client.post("/registry/estimate", json=body)).json()
    assert plain["chosen_route_id"] == "veo-3.1@runway"

    body["direction"] = {"subject": "the keeper", "camera_moves": [{"id": "dolly_in"}], "shot_size": "wide",
                         "lighting": "golden_hour"}
    directed = (await client.post("/registry/estimate", json=body)).json()
    assert len(directed["compiled_prompt"]) > 1000
    assert directed["chosen_route_id"] is None
    runway = next(c for c in directed["candidates"] if c["route_id"] == "veo-3.1@runway")
    assert "at most 1000 characters" in runway["reason"]
    refused = await client.post("/generations", json=body)
    assert refused.status_code == 422 and "at most 1000 characters" in refused.text

async def test_runpod_public_endpoint_charges_what_runpod_reports(client, http, mp4_bytes, monkeypatch):
    """Wan 2.2 14B on a RunPod public endpoint: the input image goes inline (no FAL_KEY), and the take is
    charged RunPod's reported `cost` rather than the price-list estimate."""
    monkeypatch.setattr(get_settings(), "runpod_api_key", "rp-key")
    RP = "https://api.runpod.ai/v2/wan-2-2-i2v-720"
    video = "https://video.runpod.ai/test/output.mp4"
    run_route = http.post(f"{RP}/run").respond(200, json={"id": "job-9", "status": "IN_QUEUE"})
    http.get(f"{RP}/status/job-9").respond(200, json={
        "status": "COMPLETED", "output": {"video_url": video, "cost": 0.29}})
    http.get(video).respond(200, content=mp4_bytes, headers={"content-type": "video/mp4"})

    image_id = await upload_image(client)
    body = {"model_id": "wan-2.2-14b", "mode": "i2v", "prompt": "grass sways", "params": {"duration": 5},
            "media": [{"role": "start_image", "asset_id": image_id}], "route_policy": "cheapest_healthy"}
    est = (await client.post("/registry/estimate", json=body)).json()
    assert est["chosen_route_id"] == "wan-2.2-14b@runpod" and est["estimate_usd"] == pytest.approx(0.30)

    gen = (await client.post("/generations", json=body)).json()
    await run(uuid.UUID(gen["id"]))
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert done["status"] == "succeeded", done["error_message"]
    assert done["actual_cost_usd"] == pytest.approx(0.29)

    sent = json.loads(run_route.calls.last.request.content)["input"]
    assert sent["image"].startswith("data:image/png;base64,") and sent["size"] == "1280*720"
    assert sent["duration"] == 5 and sent["num_inference_steps"] == 30
    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalar_one()
        charge = (await s.execute(select(SpendLedger).where(
            SpendLedger.generation_attempt_id == attempt.id, SpendLedger.entry_type == "charge"))).scalar_one()
    assert charge.amount_usd == Decimal("0.290000") and charge.estimated is False


async def test_a_runs_cap_stops_a_take_however_cheap(client, in_memory_queue):
    """A take under the confirmation threshold still has to fit in what's left of its run's cap."""
    from test_pipelines import drain, get

    from studio.db.models import PipelineRun

    r = await client.post("/pipelines", json={"recipe": "sequence", "input": {
        "model_id": "seedance-2.6-flash", "shots": [{"prompt": "a lighthouse at dusk", "duration": 4}]}})
    assert r.status_code == 201, r.text
    run_id = r.json()["id"]
    async with session_scope() as s:  # the cap shrinks to less than the take costs (as if earlier takes spent it)
        run = await s.get(PipelineRun, uuid.UUID(run_id))
        run.cap_usd = Decimal("0.01")
    await drain(in_memory_queue)
    done = await get(client, run_id)
    assert done["status"] == "failed" and "cap" in done["steps"][0]["error"]
    assert done["steps"][0]["generation_id"] is None  # nothing was created, so nothing was sent


async def test_a_run_over_its_cap_starts_and_goes_on_once_the_cap_is_raised(client, in_memory_queue):
    from test_pipelines import drain, get

    from studio.db.models import PipelineRun

    usual = (await client.get("/budget")).json()["default_run_cap_usd"]
    assert (await client.patch("/budget", json={"default_run_cap_usd": 0.01})).json()["default_run_cap_usd"] == 0.01
    body = {"recipe": "sequence", "input": {
        "model_id": "seedance-2.6-flash", "shots": [{"prompt": "a lighthouse at dusk", "duration": 4}]}}
    try:
        price = (await client.post("/pipelines/estimate", json=body)).json()["estimate_usd"]
        r = await client.post("/pipelines", json=body)
        assert r.status_code == 422 and r.json()["needs_cap_usd"] == price and "over its $0.01 cap" in r.json()["errors"][0]
    finally:
        await client.patch("/budget", json={"default_run_cap_usd": usual})
    run_id = (await client.post("/pipelines", json={**body, "cap_usd": 1})).json()["id"]
    async with session_scope() as s:  # as if its earlier takes had used it up
        (await s.get(PipelineRun, uuid.UUID(run_id))).cap_usd = Decimal("0.01")
    await drain(in_memory_queue)
    assert (await get(client, run_id))["status"] == "failed"

    r = await client.post(f"/pipelines/{run_id}/retry")  # it would fail again at the same take
    assert r.status_code == 422 and r.json()["needs_cap_usd"] == price
    assert (await get(client, run_id))["status"] == "failed"
    r = await client.post(f"/pipelines/{run_id}/retry", json={"cap_usd": 2})
    assert r.status_code == 200 and (r.json()["status"], r.json()["cap_usd"]) == ("running", 2)


async def test_an_unreadable_status_parks_the_take_instead_of_paying_again(client, http, mp4_bytes):
    """The status call fails with 401 (a rotated key) while the accepted job runs: no failover, a human decides."""
    routes = mock_replicate(http, mp4_bytes)
    routes["status"].respond(401, json={"detail": "Invalid token"})
    body = {"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a calm sea", "params": {"duration": 4}}
    gen = (await client.post("/generations", json=body)).json()
    await run_submit(uuid.UUID(gen["id"]))
    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalar_one()
    await run_poll(attempt.id)
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert done["status"] == "unknown" and "401" in done["error_message"]
    assert routes["predict"].call_count == 1  # never sent again
    budget = (await client.get("/budget")).json()
    assert budget["reserved_usd"] > 0  # its money stays held until someone checks the provider


async def test_a_reroute_never_goes_over_what_is_left_of_the_runs_cap(client, http, mp4_bytes):
    """The take was affordable when made; by the time the worker routes it (a failover, a cheaper route gone) the
    route it picks must still fit the limit the take carries."""
    from studio.db.models import Generation

    routes = mock_replicate(http, mp4_bytes)
    gen = (await client.post("/generations", json={"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a calm sea",
                                                   "params": {"duration": 4}})).json()
    async with session_scope() as s:  # as if made by a run with $0.10 left
        g = await s.get(Generation, uuid.UUID(gen["id"]))
        g.routing = {**g.routing, "max_cost_usd": 0.10}
    await run_submit(uuid.UUID(gen["id"]))
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert done["status"] == "failed" and "approved for" in done["error_message"]
    assert "$0.10" in done["error_message"] and ": $" in done["error_message"]  # the limit and the cheapest route left
    assert routes["predict"].call_count == 0  # nothing sent


async def test_a_failover_over_the_limit_says_why_the_first_route_refused(client, http, mp4_bytes):
    """The route it was priced on refused it and the next costs more than it was approved for: the error leads with
    the refusal, or it reads like the estimate was wrong."""
    from studio.db.models import Generation

    routes = mock_replicate(http, mp4_bytes)
    gen = (await client.post("/generations", json={"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a calm sea",
                                                   "params": {"duration": 4}})).json()
    async with session_scope() as s:  # as if Pika's quote came in high and the take failed over
        g = await s.get(Generation, uuid.UUID(gen["id"]))
        g.routing = {**g.routing, "max_cost_usd": 0.10, "tried": ["seedance-2.6-flash@pika"]}
        s.add(GenerationAttempt(generation_id=g.id, attempt_no=1, route_id="seedance-2.6-flash@pika", provider="pika",
                                status=AttemptStatus.failed, error_class=ErrorClass.route_unavailable,
                                error_message="Pika quoted $5.59, above the $1.63 the studio priced it at"))
    await run_submit(uuid.UUID(gen["id"]))
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert done["error_message"].startswith("Pika couldn't take it: Pika quoted $5.59")
    assert "approved for" in done["error_message"] and routes["predict"].call_count == 0


async def test_a_take_canceled_while_its_send_is_in_doubt_says_so(client, http, mp4_bytes, monkeypatch):
    """Canceled while being sent, and the send ends with no answer: the provider may bill it, so the take says to
    check instead of showing a clean cancel."""
    from studio.providers.base import AmbiguousSubmitError
    from studio.providers.replicate import ReplicateAdapter

    mock_replicate(http, mp4_bytes)
    gen = (await client.post("/generations", json={"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a calm sea",
                                                   "params": {"duration": 4}})).json()

    async def cancel_then_drop(self, route, endpoint, payload, *, client_ref):
        assert (await client.post(f"/generations/{gen['id']}/cancel")).status_code == 200
        raise AmbiguousSubmitError("Replicate submit may have gone through: server disconnected")

    monkeypatch.setattr(ReplicateAdapter, "submit", cancel_then_drop)
    await run_submit(uuid.UUID(gen["id"]))
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert done["status"] == "canceled" and "may have taken it" in done["error_message"]
    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalar_one()
    assert attempt.status.value == "unknown"
    held = (await client.get("/budget")).json()["reserved_usd"]
    assert held >= float(attempt.estimated_cost_usd) > 0  # held while nobody knows whether it's billed

    # checked on the provider's dashboard: marking it releases the money; the take stays canceled
    r = await client.post(f"/generations/{gen['id']}/resolve-unknown")
    assert r.status_code == 200 and r.json()["status"] == "canceled"
    assert (await client.get("/budget")).json()["reserved_usd"] == pytest.approx(held - float(attempt.estimated_cost_usd))


async def test_a_take_canceled_while_sending_that_was_taken_is_canceled_there(client, http, mp4_bytes, monkeypatch):
    """The send that a cancel raced with got a job id: the job is canceled at the provider and the money released."""
    from studio.domain.generations import cancel_generation
    from studio.providers.base import SubmitResult
    from studio.providers.replicate import ReplicateAdapter

    mock_replicate(http, mp4_bytes)
    gen = (await client.post("/generations", json={"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a calm sea",
                                                   "params": {"duration": 4}})).json()

    async def cancel_then_taken(self, route, endpoint, payload, *, client_ref):
        assert (await client.post(f"/generations/{gen['id']}/cancel")).status_code == 200
        return SubmitResult(job_id="p-taken")

    monkeypatch.setattr(ReplicateAdapter, "submit", cancel_then_taken)
    await run_submit(uuid.UUID(gen["id"]))
    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalar_one()
        kinds = {e.entry_type.value for e in (await s.execute(
            select(SpendLedger).where(SpendLedger.generation_attempt_id == attempt.id))).scalars()}
    assert attempt.status.value == "canceled" and attempt.provider_job_id == "p-taken"
    assert kinds == {"reservation", "release"}
    assert cancel_generation  # the cancel itself left the attempt to the send


async def test_a_take_carries_the_most_it_was_approved_for(client, http, mp4_bytes):
    """Without a run, the limit is what the user saw: the estimate, a confirmed amount, or the no-confirmation line."""
    mock_replicate(http, mp4_bytes)
    cheap = (await client.post("/generations", json={"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a calm sea",
                                                     "params": {"duration": 4}})).json()
    policy = (await client.get("/budget")).json()
    assert cheap["routing"]["max_cost_usd"] == pytest.approx(max(cheap["estimated_cost_usd"], policy["confirm_over_usd"]))


@pytest.mark.parametrize(("cancel_status", "status"), [(500, "unknown"), (200, "queued")])
async def test_a_take_past_its_routes_limit_fails_over_only_once_it_is_stopped(client, http, mp4_bytes, cancel_status,
                                                                              status):
    """Still running when its route's time is up: sent elsewhere only if Replicate confirms the cancel; otherwise
    it may still finish and bill, so it waits for a human with its money held."""
    from datetime import UTC, datetime, timedelta

    routes = mock_replicate(http, mp4_bytes)
    routes["status"].mock(side_effect=[httpx.Response(200, json={"status": "processing"}),
                                       httpx.Response(200, json={"status": "canceled"})])
    cancel = http.post(url__regex=rf"{R}/predictions/p-\w+/cancel").respond(cancel_status)
    held_before = (await client.get("/budget")).json()["reserved_usd"]
    gen = (await client.post("/generations", json={"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a calm sea",
                                                   "params": {"duration": 4}})).json()
    await run_submit(uuid.UUID(gen["id"]))
    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalar_one()
        attempt.submitted_at = datetime.now(UTC) - timedelta(days=1)
    await run_poll(attempt.id)
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert done["status"] == status and cancel.call_count == 1
    held = (await client.get("/budget")).json()["reserved_usd"] - held_before
    if status == "unknown":
        assert "may still finish and bill" in done["error_message"] and held > 0
    else:
        assert done["routing"]["tried"] == ["seedance-2.6-flash@replicate"] and held == pytest.approx(0)


@pytest.mark.parametrize("then", ["succeeded", "canceled"])
async def test_a_take_just_past_its_limit_is_still_watched(client, http, mp4_bytes, then):
    """Replicate won't confirm the cancel: the take is neither sent elsewhere nor given up on. If it finishes after
    all, its result is kept; if it stops later, it goes elsewhere then, like any take that timed out."""
    from datetime import UTC, datetime, timedelta

    from studio.registry.loader import get_registry
    from studio.worker.tasks.generation import PAST_LIMIT

    routes = mock_replicate(http, mp4_bytes)
    later = {"status": then, "output": DELIVERY, "metrics": {"predict_time": 38.0}}
    routes["status"].mock(side_effect=[httpx.Response(200, json={"status": "processing"}), httpx.Response(200, json=later)])
    cancel = http.post(url__regex=rf"{R}/predictions/p-\w+/cancel").respond(500)
    gen = (await client.post("/generations", json={"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a calm sea",
                                                   "params": {"duration": 4}})).json()
    await run_submit(uuid.UUID(gen["id"]))
    limit = get_registry().model("seedance-2.6-flash").route("seedance-2.6-flash@replicate").timeout_s
    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalar_one()
        attempt.submitted_at = datetime.now(UTC) - timedelta(seconds=limit * 1.5)
    await run_poll(attempt.id)
    assert (await client.get(f"/generations/{gen['id']}")).json()["status"] == "in_progress"
    async with session_scope() as s:
        watched = await s.get(GenerationAttempt, attempt.id)
        assert watched.error_message.startswith(PAST_LIMIT) and watched.next_poll_at is not None

    await run_poll(attempt.id)
    if then == "succeeded":
        await run_ingest(attempt.id)
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert cancel.call_count == 1  # asked once
    if then == "succeeded":
        assert done["status"] == "succeeded" and routes["predict"].call_count == 1
    else:
        assert done["status"] == "queued" and done["routing"]["tried"] == ["seedance-2.6-flash@replicate"]


async def test_failovers_never_take_a_run_past_its_cap(client, http, mp4_bytes):
    """Each take was approved for what was left of the run when it was made; one that fails over to a dearer route
    must still fit what the run's other takes have left since."""
    from studio.db.models import Generation, PipelineRun

    routes = mock_replicate(http, mp4_bytes)
    async with session_scope() as s:
        run = PipelineRun(user_id=get_settings().owner_user_id, recipe="sequence", title="two shots",
                          cap_usd=Decimal("0.80"))
        s.add(run)
        await s.flush()
        run_id = run.id
    body = {"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a calm sea",
            "params": {"duration": 4, "resolution": "720p"}, "group_id": str(run_id)}
    first = (await client.post("/generations", json=body)).json()
    second = (await client.post("/generations", json=body)).json()
    async with session_scope() as s:  # as if priced at $0.30 on a route that then refused it, with $0.80 left
        g = await s.get(Generation, uuid.UUID(second["id"]))
        g.estimated_cost_usd = Decimal("0.30")
        g.routing = {**g.routing, "max_cost_usd": 0.80, "tried": ["seedance-2.6-flash@pika"]}
    await run_submit(uuid.UUID(first["id"]))  # $0.41 of the $0.80
    await run_submit(uuid.UUID(second["id"]))  # $0.41 more on Replicate would make $0.82
    done = (await client.get(f"/generations/{second['id']}")).json()
    assert done["status"] == "failed" and "$0.39 left in the run's $0.80 cap" in done["error_message"]
    assert routes["predict"].call_count == 1


async def test_a_fal_take_still_running_past_its_limit_never_goes_elsewhere(client, http, monkeypatch):
    """fal answers the cancel of a running request with 202 (asked, not done): the take waits for a human instead of
    paying a second provider, and the route's breaker still counts each timeout."""
    from datetime import UTC, datetime, timedelta

    import fal_client

    from studio.domain.enums import BreakerState
    from studio.providers.fal import FalAdapter

    class StillRunning:
        async def status(self, app, request_id, with_logs=False):
            return fal_client.InProgress(logs=[])

    monkeypatch.setattr(get_settings(), "fal_key", "test-key")
    monkeypatch.setattr(get_settings(), "replicate_api_token", "")
    monkeypatch.setattr(FalAdapter, "client", property(lambda self: StillRunning()))
    submit = http.post("https://queue.fal.run/bytedance/seedance-2.6/flash/text-to-video").mock(
        side_effect=lambda req: httpx.Response(200, json={"request_id": uuid.uuid4().hex}))
    http.put(url__regex=r"https://queue\.fal\.run/.+/cancel").respond(202, json={"status": "CANCELLATION_REQUESTED"})
    for _ in range(3):
        gen = (await client.post("/generations", json={"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a calm sea",
                                                       "params": {"duration": 4, "resolution": "720p"}})).json()
        await run_submit(uuid.UUID(gen["id"]))
        async with session_scope() as s:
            attempt = (await s.execute(select(GenerationAttempt).where(
                GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalar_one()
            attempt.submitted_at = datetime.now(UTC) - timedelta(days=1)
        await run_poll(attempt.id)
        done = (await client.get(f"/generations/{gen['id']}")).json()
        assert done["status"] == "unknown" and "may still finish and bill" in done["error_message"]
    assert submit.call_count == 3
    async with session_scope() as s:
        assert (await s.get(ProviderRouteHealth, "seedance-2.6-flash@fal")).breaker_state == BreakerState.open


SEEDANCE = {"model_id": "seedance-2.6-flash", "mode": "t2v", "prompt": "a lantern drifts over the bay",
            "params": {"duration": 4, "resolution": "720p"}, "route_policy": "cheapest_healthy"}


async def _ledger(attempt_id: uuid.UUID) -> dict[str, Decimal]:
    async with session_scope() as s:
        return {e.entry_type.value: e.amount_usd for e in (await s.execute(
            select(SpendLedger).where(SpendLedger.generation_attempt_id == attempt_id))).scalars()}


@pytest.mark.parametrize(("status", "charged"), [(200, False), (422, True)])
async def test_a_cancel_the_provider_wont_stop_is_charged(client, http, mp4_bytes, status, charged):
    """Cancel books $0 at once; a provider that then says it couldn't stop the job bills it, so its estimate is charged."""
    from studio.worker.tasks.generation import gen_cancel_remote

    mock_replicate(http, mp4_bytes)
    http.post(url__regex=rf"{R}/predictions/p-\w+/cancel").respond(status)
    gen = (await client.post("/generations", json=SEEDANCE)).json()
    await run_submit(uuid.UUID(gen["id"]))
    assert (await client.post(f"/generations/{gen['id']}/cancel")).status_code == 200
    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalar_one()
    assert "charge" not in await _ledger(attempt.id)
    assert attempt.finished_at is not None  # RunPod's bill check shares an hour by who ran when

    await gen_cancel_remote(str(attempt.id))
    ledger = await _ledger(attempt.id)
    assert ("charge" in ledger) is charged
    if charged:
        assert ledger["charge"] == attempt.estimated_cost_usd


async def test_a_take_waits_for_its_only_route_to_recover(client, http, mp4_bytes, in_memory_queue):
    """A burst of errors opened the only route's breaker: queued takes wait for it to close, not fail (and their run)."""
    from datetime import UTC, datetime, timedelta

    from studio.domain.enums import BreakerState

    mock_replicate(http, mp4_bytes)
    gen = (await client.post("/generations", json=SEEDANCE)).json()  # queued, then the route starts failing
    async with session_scope() as s:
        s.add(ProviderRouteHealth(route_id="seedance-2.6-flash@replicate", provider="replicate", consecutive_failures=3,
                                  success_24h=0, failure_24h=3, breaker_state=BreakerState.open,
                                  open_until=datetime.now(UTC) + timedelta(minutes=4)))
    for job in in_memory_queue.jobs.values():  # the worker is running the submit job it queued
        job["status"] = "doing"
    await run_submit(uuid.UUID(gen["id"]))
    waiting = (await client.get(f"/generations/{gen['id']}")).json()
    assert waiting["status"] == "queued" and waiting["status_reason"] == "route_resting"
    async with session_scope() as s:
        assert not (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalars().all()
    again = [j for j in in_memory_queue.jobs.values()
             if j["task_name"] == "gen.submit" and j["args"]["generation_id"] == gen["id"]]
    assert again and again[-1]["scheduled_at"] > datetime.now(UTC) + timedelta(minutes=3)

    async with session_scope() as s:  # the breaker closes: the take goes
        (await s.get(ProviderRouteHealth, "seedance-2.6-flash@replicate")).open_until = datetime.now(UTC)
    await run(uuid.UUID(gen["id"]))
    assert (await client.get(f"/generations/{gen['id']}")).json()["status"] == "succeeded"


async def test_an_unknown_take_can_be_checked_again(client, http, mp4_bytes):
    """Its status couldn't be read (a 404), so it went to unknown with its money held. Checked again once the
    provider answers, its result is saved and charged like any other."""
    routes = mock_replicate(http, mp4_bytes)
    finished = routes["status"].return_value
    routes["status"].return_value = httpx.Response(404, json={"detail": "not found"})
    gen = (await client.post("/generations", json=SEEDANCE)).json()
    gid = uuid.UUID(gen["id"])
    await run_submit(gid)
    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(GenerationAttempt.generation_id == gid))).scalar_one()
    await run_poll(attempt.id)
    assert (await client.get(f"/generations/{gid}")).json()["status"] == "unknown"

    routes["status"].return_value = finished
    r = await client.post(f"/generations/{gid}/check-again")
    assert r.status_code == 200 and r.json()["status"] == "in_progress", r.text
    await run_poll(attempt.id)
    await run_ingest(attempt.id)
    done = (await client.get(f"/generations/{gid}")).json()
    assert done["status"] == "succeeded" and done["assets"]
    assert (await _ledger(attempt.id))["charge"] == attempt.estimated_cost_usd
    assert (await client.post(f"/generations/{gid}/check-again")).status_code == 409


async def test_a_take_whose_route_left_the_registry_keeps_its_money_held(client, http, mp4_bytes):
    """The provider took the job and may still bill it: with its route gone nobody can follow it, so it waits for a
    person with its money held instead of being written off as free."""
    mock_replicate(http, mp4_bytes)
    held_before = (await client.get("/budget")).json()["reserved_usd"]
    gen = (await client.post("/generations", json=SEEDANCE)).json()
    await run_submit(uuid.UUID(gen["id"]))
    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalar_one()
        attempt.route_id = "seedance-2.6-flash@gone"
        attempt.payload = {k: v for k, v in attempt.payload.items() if k != "route"}  # sent before routes were kept
    await run_poll(attempt.id)
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert done["status"] == "unknown" and "no longer in the registry" in done["error_message"]
    held = (await client.get("/budget")).json()["reserved_usd"] - held_before
    assert held == pytest.approx(float(attempt.estimated_cost_usd)) and held > 0
    assert (await client.post(f"/generations/{gen['id']}/resolve-unknown")).status_code == 200  # checked: released


async def test_a_take_sent_before_an_update_removed_its_route_is_still_finished(client, http, mp4_bytes):
    mock_replicate(http, mp4_bytes)
    gen = (await client.post("/generations", json=SEEDANCE)).json()
    await run_submit(uuid.UUID(gen["id"]))
    async with session_scope() as s:
        attempt = (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.generation_id == uuid.UUID(gen["id"])))).scalar_one()
        attempt.route_id = "seedance-2.6-flash@gone"
    await run_poll(attempt.id)
    await run_ingest(attempt.id)
    done = (await client.get(f"/generations/{gen['id']}")).json()
    assert done["status"] == "succeeded" and done["assets"], done["error_message"]


async def test_a_take_can_be_held_to_the_price_it_was_planned_at(client, http, mp4_bytes):
    """The live smoke script holds each take to its planned price, on whatever route it ends up on."""
    mock_replicate(http, mp4_bytes)
    planned = (await client.post("/registry/estimate", json=SEEDANCE)).json()["estimate_usd"]
    gen = (await client.post("/generations", json={**SEEDANCE, "max_cost_usd": planned})).json()
    assert gen["routing"]["max_cost_usd"] == pytest.approx(planned)
    assert (await client.post(f"/generations/{gen['id']}/cancel")).status_code == 200
    r = await client.post("/generations", json={**SEEDANCE, "max_cost_usd": planned / 2})
    assert r.status_code == 409
