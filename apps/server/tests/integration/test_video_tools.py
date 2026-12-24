"""Local video tools on real ffmpeg, directly and as a normal take through the job pipeline."""

from __future__ import annotations

import asyncio
import os
import shutil
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from studio.api.main import app as api
from studio.db.models import Generation, GenerationAttempt
from studio.db.session import session_scope
from studio.domain.enums import GenStatus
from studio.media import tools
from studio.media.assemble import Block, render_segment
from studio.media.ffmpeg import ffmpeg, probe
from studio.worker.tasks.generation import run_ingest, run_poll, run_submit

CLIP = Path(__file__).resolve().parents[4] / "fixtures" / "videos" / "clip_3s.mp4"


@pytest.fixture
def clip(tmp_path) -> Path:
    dest = tmp_path / "in.mp4"
    shutil.copy(CLIP, dest)
    return dest


async def test_reframe_keeps_pixel_count_and_hits_the_aspect(clip, tmp_path):
    src = await probe(clip)
    for fit in ("crop", "blur_fill", "pad"):
        out = tmp_path / f"{fit}.mp4"
        await tools.reframe(clip, out, "9:16", fit)
        info = await probe(out)
        assert info.width / info.height == pytest.approx(9 / 16, abs=0.01)
        assert info.width * info.height == pytest.approx(src.width * src.height, rel=0.05)
        assert info.duration_ms == pytest.approx(src.duration_ms, abs=150)


async def test_trim_retime_reverse_and_loop_change_length_as_expected(clip, tmp_path):
    src = (await probe(clip)).duration_ms / 1000
    cases = [
        (tools.trim(clip, tmp_path / "t.mp4", 0.5, 2.0), "t.mp4", 1.5),
        (tools.retime(clip, tmp_path / "f.mp4", 2.0), "f.mp4", src / 2),
        (tools.retime(clip, tmp_path / "s.mp4", 0.5), "s.mp4", src * 2),
        (tools.reverse(clip, tmp_path / "r.mp4"), "r.mp4", src),
        (tools.loop(clip, tmp_path / "l.mp4", 3), "l.mp4", src * 3),
        (tools.loop(clip, tmp_path / "b.mp4", 1, boomerang=True), "b.mp4", src * 2),
    ]
    for job, name, seconds in cases:
        await job
        assert (await probe(tmp_path / name)).duration_ms / 1000 == pytest.approx(seconds, abs=0.25), name
    with pytest.raises(ValueError, match="empty"):
        await tools.trim(clip, tmp_path / "x.mp4", 2.0, 2.0)
    with pytest.raises(ValueError, match="between"):
        await tools.retime(clip, tmp_path / "x.mp4", 10)


async def test_a_clip_shorter_than_its_block_fills_it(clip, tmp_path):
    # ffmpeg 7 drops the frame rate in setpts, after which tpad added nothing: held clips ended early
    src = (await probe(clip)).duration_ms / 1000
    for hold in (True, False):
        out = tmp_path / f"seg-{hold}.mp4"
        await render_segment(Block(clip, "video", clip, src + 2.5, hold=hold), src + 2.5, out, size=(640, 360), fps=24)
        assert (await probe(out)).duration_ms / 1000 == pytest.approx(src + 2.5, abs=0.1), hold
    # a clip whose sound runs past its picture is as long as its sound, but its picture still fills the block
    long_sound = tmp_path / "long_sound.mp4"
    await ffmpeg("-f", "lavfi", "-i", "testsrc=d=2:r=24:s=320x180", "-f", "lavfi", "-i", "sine=d=2.5",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(long_sound))
    out = tmp_path / "seg-sound.mp4"
    await render_segment(Block(long_sound, "video", clip, 2.4), 2.4, out, size=(640, 360), fps=24)
    assert (await probe(out)).duration_ms / 1000 == pytest.approx(2.4, abs=0.1)
    await tools.retime(clip, tmp_path / "slow.mp4", 0.5)  # and a slowed clip keeps its frame rate
    assert (await probe(tmp_path / "slow.mp4")).fps == pytest.approx((await probe(clip)).fps, abs=0.5)


async def test_interpolate_upscale_and_stabilize(clip, tmp_path):
    src = await probe(clip)
    await tools.interpolate(clip, tmp_path / "i.mp4", 60, "blend")
    assert (await probe(tmp_path / "i.mp4")).fps == pytest.approx(60, abs=0.5)
    await tools.upscale(clip, tmp_path / "u.mp4", 2)
    up = await probe(tmp_path / "u.mp4")
    assert (up.width, up.height) == (src.width * 2, src.height * 2)
    await tools.stabilize(clip, tmp_path / "st.mp4")
    assert (await probe(tmp_path / "st.mp4")).duration_ms == pytest.approx(src.duration_ms, abs=150)


@pytest.fixture
async def client(db, in_memory_queue):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as c:
        yield c


async def status_of(gen_id: uuid.UUID) -> Generation:
    async with session_scope() as s:
        gen = await s.get(Generation, gen_id)
        assert gen is not None
        return gen


async def latest_attempt(gen_id: uuid.UUID) -> GenerationAttempt | None:
    async with session_scope() as s:
        return (await s.execute(select(GenerationAttempt).where(GenerationAttempt.generation_id == gen_id)
                                .order_by(GenerationAttempt.attempt_no.desc()).limit(1))).scalar_one_or_none()


async def drive_local(gen_id: uuid.UUID, timeout: float = 60):
    await run_submit(gen_id)
    attempt = await latest_attempt(gen_id)
    assert attempt is not None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        gen = await status_of(gen_id)
        if gen.status == GenStatus.ingesting:
            await run_ingest(attempt.id)
            break
        if gen.status.terminal:
            break
        await run_poll(attempt.id)
        await asyncio.sleep(0.2)
    return await status_of(gen_id)


async def test_reframe_runs_as_a_free_take_with_lineage(client):
    up = (await client.post("/uploads", files={"file": ("clip.mp4", CLIP.read_bytes(), "video/mp4")})).json()
    body = {"model_id": "video-tools", "mode": "reframe", "params": {"aspect_ratio": "1:1", "fit": "pad"},
            "media": [{"role": "input_video", "asset_id": up["id"]}], "route_policy": "cheapest_healthy"}
    est = (await client.post("/registry/estimate", json=body)).json()
    assert est["chosen_route_id"] == "video-tools@local_tools" and est["estimate_usd"] == 0
    chosen = next(c for c in est["candidates"] if c["route_id"] == est["chosen_route_id"])
    assert chosen["provider_kind"] == "local" and chosen["eta_seconds"] > 2

    gen = (await client.post("/generations", json=body)).json()
    done = await drive_local(uuid.UUID(gen["id"]))
    assert done.status == GenStatus.succeeded, done.error_message
    out = (await client.get(f"/generations/{gen['id']}")).json()["assets"][0]
    assert out["width"] == out["height"]
    lineage = (await client.get(f"/assets/{out['id']}/lineage")).json()
    assert lineage["parents"][0]["parent_asset_id"] == up["id"]


async def test_tool_errors_fail_the_take_with_the_reason(client):
    up = (await client.post("/uploads", files={"file": ("clip.mp4", CLIP.read_bytes(), "video/mp4")})).json()
    gen = (await client.post("/generations", json={
        "model_id": "video-tools", "mode": "trim", "params": {"start": 2.9, "end": 2.95},
        "media": [{"role": "input_video", "asset_id": up["id"]}], "route_policy": "cheapest_healthy"})).json()
    done = await drive_local(uuid.UUID(gen["id"]))
    assert done.status == GenStatus.failed and "empty" in (done.error_message or "")


async def test_prompt_free_modes_drop_a_leftover_prompt_and_camera_moves(client):
    """A prompt typed for another model (and a camera move) must not reach a mode that takes no prompt."""
    up = (await client.post("/uploads", files={"file": ("clip.mp4", CLIP.read_bytes(), "video/mp4")})).json()
    gen = (await client.post("/generations", json={
        "model_id": "video-tools", "mode": "reverse", "prompt": "a leftover prompt from Kling",
        "direction": {"camera_moves": [{"id": "dolly_in"}]},
        "media": [{"role": "input_video", "asset_id": up["id"]}],
    })).json()
    assert gen["request"]["prompt"] == "" and gen["request"]["compiled_prompt"] == ""
    assert any("ignores the prompt" in w for w in gen["request"]["warnings"])


async def test_local_jobs_are_visible_to_poll_workers_in_other_processes(monkeypatch, tmp_path):
    """Submit and poll can run in different worker processes (`--queues`): liveness comes from the job's
    heartbeat file, not the submitting process's memory."""
    from studio.config import get_settings
    from studio.providers import local_tools
    from studio.providers.local_tools import LocalToolsAdapter
    from studio.registry.loader import get_registry

    monkeypatch.setattr(get_settings(), "media_root", tmp_path / "media")
    release = asyncio.Event()

    async def slow_copy(src, dest, params):
        await release.wait()
        shutil.copy(src, dest)

    monkeypatch.setitem(local_tools.OPS, "reverse", slow_copy)
    route = get_registry().model("video-tools").route("video-tools@local_tools")
    clip = tmp_path / "in.mp4"
    shutil.copy(CLIP, clip)
    submitter, poller = LocalToolsAdapter(), LocalToolsAdapter()  # two processes, two adapters
    job = (await submitter.submit(route, "reverse", {"input_video": str(clip)}, client_ref="c")).job_id

    assert (await poller.poll(route, job)).status == "running"
    release.set()
    for _ in range(50):
        res = await poller.poll(route, job)
        if res.status != "running":
            break
        await asyncio.sleep(0.05)
    assert res.status == "succeeded" and res.outputs[0].ref.endswith(".mp4")

    # A job whose worker died stops refreshing its heartbeat: after STALE_S it's reported for a retry.
    job2 = (await submitter.submit(route, "reverse", {"input_video": str(clip)}, client_ref="d")).job_id
    running = submitter.store.root / job2 / "running"
    old = running.stat().st_mtime - local_tools.STALE_S - 1
    os.utime(running, (old, old))
    gone = await poller.poll(route, job2)
    assert gone.status == "failed" and gone.error_class.value == "transient"
    # Cancel from the other process stops it through the cancel file.
    running.touch()
    assert await poller.cancel(route, job2) and (running.parent / "cancel").exists()
    await submitter.cancel(route, job2)


async def test_a_free_job_cut_off_by_a_restart_runs_again(client, monkeypatch):
    """Its worker was restarted mid-job: the tools have no other route to fail over to, and running it again is free."""
    from studio.providers import local_tools
    from studio.providers.factory import get_adapter

    release, reverse = asyncio.Event(), local_tools.OPS["reverse"]

    async def held(src, dest, params):
        await release.wait()
        await reverse(src, dest, params)

    monkeypatch.setitem(local_tools.OPS, "reverse", held)
    up = (await client.post("/uploads", files={"file": ("clip.mp4", CLIP.read_bytes(), "video/mp4")})).json()
    gen = uuid.UUID((await client.post("/generations", json={
        "model_id": "video-tools", "mode": "reverse", "media": [{"role": "input_video", "asset_id": up["id"]}],
    })).json()["id"])
    await run_submit(gen)
    attempt = await latest_attempt(gen)
    running = get_adapter("local_tools").store.root / attempt.provider_job_id / "running"
    old = running.stat().st_mtime - local_tools.STALE_S - 1
    os.utime(running, (old, old))  # nobody refreshes it any more
    await run_poll(attempt.id)
    release.set()
    assert (await status_of(gen)).status == GenStatus.queued
    done = await drive_local(gen)
    assert done.status == GenStatus.succeeded and (await latest_attempt(gen)).attempt_no == 2
