"""Voice tools on the mock provider: cloning a voice (a stand-in in mock mode), using it anywhere a voice is picked,
and re-voicing a clip or a recording in it."""

from __future__ import annotations

import math
import uuid

import httpx
import pytest
from test_pipelines import drain, get, start
from test_talking import CLIP, SPEECH, upload

from studio.api.main import app as api
from studio.db.models import Generation
from studio.db.session import session_scope
from studio.media.ffmpeg import ffmpeg


@pytest.fixture
async def client(db, in_memory_queue):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as c:
        yield c


async def test_a_cloned_voice_is_kept_and_speaks_anywhere(client, in_memory_queue):
    sample = await upload(client, SPEECH, "audio/mpeg")
    no = await client.post("/elements/clone-voice", json={"name": "My voice", "samples": [sample["id"]], "consent": False})
    assert no.status_code == 422  # consent is required
    r = await client.post("/elements/clone-voice", json={"name": "My voice", "samples": [sample["id"]], "consent": True})
    assert r.status_code == 201, r.text
    voice = r.json()
    assert voice["kind"] == "voice" and voice["voice"]["params"]["voice_id"].startswith("mock-voice-")
    vid = voice["voice"]["params"]["voice_id"]

    # its id works for text to speech, though it isn't one of the listed voices
    tts = await client.post("/generations", json={"model_id": "eleven-v4", "mode": "tts", "prompt": "Hello there.",
                                                  "params": {"voice_id": vid}})
    assert tts.status_code == 201, tts.text

    # and in a template's voice field
    rendered = await client.post("/templates/change-the-voice/render", json={
        "fields": {"voice": vid}, "media": {"audio_asset_id": sample["id"]}})
    assert rendered.status_code == 200 and rendered.json()["input"]["voice_id"] == vid
    assert (await client.delete(f"/elements/{voice['id']}")).status_code == 204  # mock voices skip the service


async def test_deleting_a_clone_takes_it_off_who_spoke_with_it(client):
    sample = await upload(client, SPEECH, "audio/mpeg")
    clone = (await client.post("/elements/clone-voice", json={
        "name": "Mine", "samples": [sample["id"]], "consent": True})).json()
    listed = (await client.post("/elements", json={"kind": "voice", "name": "By its ID", "voice": {
        "params": {"voice_id": "abcdefghij12345"}}})).json()  # still in the ElevenLabs account once it leaves the list
    left = {}
    for voice in (clone, listed):
        vid = voice["voice"]["params"]["voice_id"]
        who = (await client.post("/elements", json={"kind": "character", "name": "Ana", "voice": {
            "params": {"voice_id": vid, "tier": "turbo"}}})).json()
        channel = (await client.post("/faceless/channels", json={
            "name": "Tides", "theme": "history", "style": "watercolor-chronicle",
            "defaults": {"voice": {"voice_id": vid, "tier": "turbo"}}})).json()
        assert (await client.delete(f"/elements/{voice['id']}")).status_code == 204
        left[voice["name"]] = ((await client.get(f"/elements/{who['id']}")).json()["voice"]["params"],
                               (await client.get(f"/faceless/channels/{channel['id']}")).json()["defaults"]["voice"])
    assert left["Mine"] == ({"tier": "turbo"}, {"tier": "turbo"})
    kept = {"voice_id": "abcdefghij12345", "tier": "turbo"}
    assert left["By its ID"] == (kept, kept)

    cleared = (await client.post("/elements/clone-voice", json={
        "name": "Cleared", "samples": [sample["id"]], "consent": True})).json()
    assert (await client.patch(f"/elements/{cleared['id']}", json={"clear_voice": True})).status_code == 200
    assert (await client.delete(f"/elements/{cleared['id']}")).status_code == 204


async def test_a_clip_is_revoiced_with_its_picture_kept(client, in_memory_queue, tmp_path):
    talking = tmp_path / "talking.mp4"  # a clip with sound (the fixture clip is silent)
    await ffmpeg("-i", str(CLIP), "-f", "lavfi", "-i", "sine=frequency=300:duration=3", "-map", "0:v", "-map", "1:a",
                 "-c:v", "copy", "-c:a", "aac", "-shortest", str(talking))
    clip = await upload(client, talking, "video/mp4")
    est = (await client.post("/pipelines/estimate", json={"recipe": "revoice", "input": {
        "video_asset_id": clip["id"], "voice_id": "g7LVvkPWALzPxOQbF6OE"}})).json()
    assert est["live_estimate_usd"] == pytest.approx(clip["duration_ms"] / 1000 * 0.002, abs=0.001)  # priced by the clip
    run = await start(client, "revoice", video_asset_id=clip["id"], voice_id="g7LVvkPWALzPxOQbF6OE")
    await drain(in_memory_queue)
    done = await get(client, run["id"])
    assert done["status"] == "succeeded", done["error"]
    assert [s["key"] for s in done["steps"]] == ["audio", "change", "mux"]
    change = next(s for s in done["steps"] if s["key"] == "change")
    async with session_scope() as s:
        gen = await s.get(Generation, uuid.UUID(change["generation_id"]))
    assert gen and gen.request["params"]["voice_id"] == "g7LVvkPWALzPxOQbF6OE"
    out = (await client.get(f"/assets/{done['output']['asset_id']}")).json()
    assert out["kind"] == "video" and out["has_audio"]
    assert abs(out["duration_ms"] - clip["duration_ms"]) < 200  # the clip's length, with the new voice under it


async def test_a_recording_is_revoiced_and_priced_by_its_length(client, in_memory_queue):
    rec = await upload(client, SPEECH, "audio/mpeg")
    body = {"recipe": "revoice", "input": {"audio_asset_id": rec["id"], "voice_id": "g7LVvkPWALzPxOQbF6OE"}}
    est = (await client.post("/pipelines/estimate", json=body)).json()
    assert est["live_estimate_usd"] == pytest.approx(rec["duration_ms"] / 1000 * 0.002, abs=0.001)
    run = await start(client, "revoice", **body["input"])
    await drain(in_memory_queue)
    done = await get(client, run["id"])
    assert done["status"] == "succeeded" and [s["key"] for s in done["steps"]] == ["change"]
    both = await client.post("/pipelines", json={"recipe": "revoice", "input": {
        "audio_asset_id": rec["id"], "video_asset_id": rec["id"], "voice_id": "x"}})
    assert both.status_code == 422 and "not both" in both.text


async def test_only_a_voice_the_clone_endpoint_made_is_removed_from_the_service(client, monkeypatch):
    import respx

    from studio.config import get_settings
    from studio.providers.elevenlabs import BASE_URL

    s = get_settings()
    monkeypatch.setattr(s, "elevenlabs_api_key", "test-key")
    sample = await upload(client, SPEECH, "audio/mpeg")
    with respx.mock(assert_all_called=False) as service:
        add = service.post(f"{BASE_URL}/voices/add").respond(200, json={"voice_id": "vREAL"})
        remove = service.delete(url__regex=rf"{BASE_URL}/voices/.*").respond(200, json={})

        # mixed mode with nothing ElevenLabs allowlisted: a stand-in, nothing sent
        monkeypatch.setattr(s, "provider_mode", "mixed")
        monkeypatch.setattr(s, "live_route_allowlist", "")
        mixed = (await client.post("/elements/clone-voice", json={
            "name": "Mixed", "samples": [sample["id"]], "consent": True})).json()
        assert mixed["voice"]["params"]["voice_id"].startswith("mock-voice-") and not add.called

        # live: the real clone, which deleting removes from the service
        monkeypatch.setattr(s, "provider_mode", "live")
        real = (await client.post("/elements/clone-voice", json={
            "name": "Real", "samples": [sample["id"]], "consent": True})).json()
        assert real["voice"]["params"]["voice_id"] == "vREAL" and add.called

        # an element dressed up as a clone of someone else's voice never reaches the service
        fake = (await client.post("/elements", json={"kind": "voice", "name": "Fake", "attributes": {"cloned": "elevenlabs"},
                                                     "voice": {"params": {"voice_id": "victimVoice"}}})).json()
        assert (await client.delete(f"/elements/{fake['id']}")).status_code == 204
        assert not remove.called

        # the clone's own id goes, even once its element was given another voice
        ana, bo = [(await client.post("/elements", json={
            "kind": "character", "name": n, "voice": {"params": {"voice_id": v}}})).json()
            for n, v in (("Ana", "vREAL"), ("Bo", "otherVoice1"))]
        moved = await client.patch(f"/elements/{real['id']}", json={"voice": {"params": {"voice_id": "otherVoice1"}}})
        assert moved.status_code == 200, moved.text
        assert (await client.delete(f"/elements/{real['id']}")).status_code == 204
        assert remove.call_count == 1 and remove.calls.last.request.url.path.endswith("/voices/vREAL")
        voices = [(await client.get(f"/elements/{x['id']}")).json()["voice"] for x in (ana, bo)]
        assert voices == [None, bo["voice"]]
    await client.patch("/budget", json={"provider_mode": "mock"})


async def test_clone_samples_are_size_capped(client, monkeypatch):
    from studio.api.routers import elements

    sample = await upload(client, SPEECH, "audio/mpeg")
    monkeypatch.setattr(elements, "SAMPLE_MAX_BYTES", 10)
    r = await client.post("/elements/clone-voice", json={"name": "Big", "samples": [sample["id"]], "consent": True})
    assert r.status_code == 422 and "keep each sample under" in r.text


async def _talking_clip(client, tmp_path) -> dict:
    talking = tmp_path / "talking.mp4"
    await ffmpeg("-i", str(CLIP), "-f", "lavfi", "-i", "sine=frequency=300:duration=3", "-map", "0:v", "-map", "1:a",
                 "-c:v", "copy", "-c:a", "aac", "-shortest", str(talking))
    return await upload(client, talking, "video/mp4")


async def test_a_clip_is_dubbed_with_its_picture_kept(client, in_memory_queue, tmp_path):
    clip = await _talking_clip(client, tmp_path)
    seconds = clip["duration_ms"] / 1000
    rendered = (await client.post("/templates/dub-a-video/render", json={
        "fields": {"language": "es-MX", "quality": "dubbing_v2.5", "lip_sync": "false"},
        "media": {"video_asset_id": clip["id"]}})).json()
    est = (await client.post("/pipelines/estimate", json=rendered)).json()
    assert est["live_estimate_usd"] == pytest.approx(seconds * 0.036667, abs=0.002)  # v2.5, priced by the clip
    run = await start(client, "dub", **rendered["input"])
    await drain(in_memory_queue)
    done = await get(client, run["id"])
    assert done["status"] == "succeeded", done["error"]
    assert [s["key"] for s in done["steps"]] == ["audio", "change", "mux"]
    change = next(s for s in done["steps"] if s["key"] == "change")
    async with session_scope() as s:
        gen = await s.get(Generation, uuid.UUID(change["generation_id"]))
    assert gen and gen.model_id == "eleven-dubbing" and gen.request["params"]["target_language"] == "es-MX"
    out = (await client.get(f"/assets/{done['output']['asset_id']}")).json()
    assert out["kind"] == "video" and out["has_audio"] and abs(out["duration_ms"] - clip["duration_ms"]) < 200


async def test_a_dub_can_be_lip_synced_and_v1_takes_plain_languages(client, in_memory_queue, tmp_path):
    clip = await _talking_clip(client, tmp_path)
    seconds = clip["duration_ms"] / 1000
    body = {"video_asset_id": clip["id"], "target_language": "fr", "quality": "dubbing_v1", "lip_sync": True}
    est = (await client.post("/pipelines/estimate", json={"recipe": "dub", "input": body})).json()
    assert est["live_estimate_usd"] == pytest.approx(seconds * 0.008333 + math.ceil(seconds) * 0.1333, abs=0.01)
    run = await start(client, "dub", **body)
    await drain(in_memory_queue)
    done = await get(client, run["id"])
    assert done["status"] == "succeeded", done["error"]
    mux = next(s for s in done["steps"] if s["key"] == "mux")
    assert mux["kind"] == "generate"  # the lip-sync model makes the clip
    async with session_scope() as s:
        gen = await s.get(Generation, uuid.UUID(mux["generation_id"]))
    assert gen and gen.model_id == "sync-lipsync-3"

    accent = await client.post("/generations", json={"model_id": "eleven-dubbing", "mode": "dub", "prompt": "",
                                                     "params": {"target_language": "es-MX", "quality": "dubbing_v1"},
                                                     "media": [{"role": "input_audio", "asset_id": clip["id"]}]})
    assert accent.status_code == 422 and "plain languages" in accent.text


async def test_a_recording_is_dubbed_and_lip_sync_needs_a_clip(client, in_memory_queue):
    rec = await upload(client, SPEECH, "audio/mpeg")
    run = await start(client, "dub", audio_asset_id=rec["id"], target_language="de")
    await drain(in_memory_queue)
    done = await get(client, run["id"])
    assert done["status"] == "succeeded" and [s["key"] for s in done["steps"]] == ["change"]
    r = await client.post("/pipelines", json={"recipe": "dub", "input": {
        "audio_asset_id": rec["id"], "target_language": "de", "lip_sync": True}})
    assert r.status_code == 422 and "needs a clip" in r.text
