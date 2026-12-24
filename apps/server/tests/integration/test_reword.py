"""A take the provider refuses on content grounds gets one more try with a prompt Claude rewords."""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import select

from studio.api.main import app as api
from studio.config import get_settings
from studio.db.models import Generation, PipelineStep
from studio.db.session import session_scope
from studio.pipelines.llm_ops import Reworded
from studio.pipelines.ops import StepFailed

REFUSED = "[[mock:fail=moderation]]"


@pytest.fixture
async def client(db, in_memory_queue):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as c:
        yield c


async def _sequence(client, queue, first_prompt: str) -> tuple[dict, list[Generation], PipelineStep]:
    from tests.integration.test_pipelines import drain, get, start  # importable once the suite is collected

    run = await start(client, "sequence", model_id="veo-3.1", shots=[
        {"prompt": first_prompt, "duration": 4}, {"prompt": "the lamp turns on", "duration": 4}])
    await drain(queue)
    done = await get(client, run["id"])
    async with session_scope() as s:
        step = (await s.execute(select(PipelineStep).where(
            PipelineStep.run_id == uuid.UUID(run["id"]), PipelineStep.key == "shot[01]"))).scalar_one()
        gens = (await s.execute(select(Generation).where(Generation.pipeline_step_id == step.id)
                                .order_by(Generation.created_at))).scalars().all()
    return done, list(gens), step


async def test_a_refused_take_is_reworded_once_and_the_run_goes_on(client, in_memory_queue):
    done, gens, step = await _sequence(client, in_memory_queue, f"a lighthouse keeper falls on the rocks {REFUSED}")
    assert done["status"] == "succeeded", done["error"]
    assert [g.status.value for g in gens] == ["failed", "succeeded"]
    assert gens[0].error_code.value == "moderation"
    assert gens[1].request["prompt"] == "a lighthouse keeper falls on the rocks Gently worded."
    assert step.input["_reworded"]["from"] == [f"a lighthouse keeper falls on the rocks {REFUSED}"]
    assert "_reword" not in step.input


async def test_a_reworded_take_refused_again_fails_as_before(client, in_memory_queue, monkeypatch):
    async def still_refused(session, run, prompt, reason):
        return Reworded(prompts=[f"a softer fall {REFUSED}"], changed="softer")

    monkeypatch.setattr("studio.pipelines.engine.reword", still_refused)
    done, gens, step = await _sequence(client, in_memory_queue, f"a fall {REFUSED}")
    assert done["status"] == "failed" and [g.status.value for g in gens] == ["failed", "failed"]
    assert step.input["prompt"] == f"a softer fall {REFUSED}"  # one rewording, never a second


async def test_a_prompt_claude_wont_reword_fails_with_both_reasons(client, in_memory_queue, monkeypatch):
    async def kept(session, run, prompt, reason):
        raise StepFailed("Claude kept the prompt as it was: it shouldn't be made")

    monkeypatch.setattr("studio.pipelines.engine.reword", kept)
    done, gens, step = await _sequence(client, in_memory_queue, f"a fall {REFUSED}")
    assert done["status"] == "failed" and len(gens) == 1
    assert "a reworded try wasn't possible: Claude kept the prompt" in done["error"]
    assert step.input["_reworded"]["failed"].startswith("Claude kept")


def test_a_multi_shot_takes_shot_prompts_are_what_gets_reworded():
    from studio.db.models import PipelineStep, StepKind
    from studio.pipelines.engine import _texts, _with_texts

    step = PipelineStep(key="scene[c1:1]", kind=StepKind.generate, input={
        "model_id": "kling-4.0", "mode": "multi_shot", "prompt": "",
        "params": {"duration": 8, "shots": [{"prompt": "a fall", "duration": 4}, {"prompt": "", "duration": 4}]}})
    texts = _texts(step)
    assert texts == [("shots", 0, "a fall")]
    out = _with_texts(step.input, texts, ["a stumble"])
    assert out["params"]["shots"] == [{"prompt": "a stumble", "duration": 4}, {"prompt": "", "duration": 4}]
    assert step.input["params"]["shots"][0]["prompt"] == "a fall"  # the stored input isn't touched in place


async def test_rewordings_stay_within_their_originals_length(db):
    from types import SimpleNamespace

    from studio.pipelines.llm_ops import _within, reword

    assert _within("a much gentler and longer wording", 20) == "a much gentler and"
    run = SimpleNamespace(user_id=get_settings().owner_user_id)
    async with session_scope() as s:
        out = await reword(s, run, [f"a fall {REFUSED}", "@mara waits"], "refused")  # type: ignore[arg-type]
        assert out.prompts == ["a fall Gently worded.", "@mara waits"]  # the mock's rewording, cut to fit
        with pytest.raises(StepFailed, match="kept the prompt"):
            await reword(s, run, ["@mara waits"], "refused")  # type: ignore[arg-type]


async def test_a_retry_drops_a_rewording_that_never_ran(client, in_memory_queue):
    """The run failed (or was canceled) while a refused take waited for its rewording: Retry starts one fresh take for
    the step, not that take plus a reworded one."""
    from tests.integration.test_pipelines import drain, get

    from studio.db.models import PipelineRun, RunStatus, StepStatus

    done, gens, step = await _sequence(client, in_memory_queue, "a lighthouse at dusk")
    assert done["status"] == "succeeded"
    async with session_scope() as s:
        st = await s.get(PipelineStep, step.id)
        st.status, st.error = StepStatus.failed, "canceled"
        st.input = {**st.input, "_reword": {"reason": "refused"}}
        run = await s.get(PipelineRun, uuid.UUID(done["id"]))
        run.status, run.error = RunStatus.failed, "canceled"
    r = await client.post(f"/pipelines/{done['id']}/retry")
    assert r.status_code == 200, r.text
    await drain(in_memory_queue)
    assert (await get(client, done["id"]))["status"] == "succeeded"
    async with session_scope() as s:
        after = (await s.execute(select(Generation).where(Generation.pipeline_step_id == step.id))).scalars().all()
        assert "_reword" not in (await s.get(PipelineStep, step.id)).input
    assert len(after) == len(gens) + 1


async def test_a_run_that_ended_never_pays_for_a_rewording(client, in_memory_queue, monkeypatch):
    """Failed on another step, or stopped after a restore: the refused take settles as refused, without asking Claude."""
    from tests.integration.test_pipelines import drain

    from studio.db.models import StepStatus
    from studio.worker.tasks.pipeline import run_step

    asked: list[int] = []

    async def reword(*args):
        asked.append(1)
        raise StepFailed("Claude kept the prompt as it was")

    monkeypatch.setattr("studio.pipelines.engine.reword", reword)
    done, _, step = await _sequence(client, in_memory_queue, f"a fall {REFUSED}")
    assert done["status"] == "failed" and len(asked) == 1
    async with session_scope() as s:  # as it was when the run ended, its rewording still queued
        st = await s.get(PipelineStep, step.id)
        st.status, st.error = StepStatus.running, None
        st.input = {**{k: v for k, v in st.input.items() if k != "_reworded"}, "_reword": {"reason": "refused"}}
    await run_step(step.id)
    await drain(in_memory_queue)
    async with session_scope() as s:
        st = await s.get(PipelineStep, step.id)
    assert len(asked) == 1 and st.status == StepStatus.failed and st.error
