"""Claude prompt enhancement: mock by default; in live mode a fake client stands in for the API.

Nothing here reaches Anthropic. Live-mode tests check the request we send (model, structured output,
refusal fallback) and that every paid call lands in the spend ledger, including ones that fail.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from sqlalchemy import select

from studio.api.main import app as api
from studio.config import get_settings
from studio.db.models import SpendLedger
from studio.llm import client as llm_client
from studio.llm import enhance as enhance_mod
from studio.llm.enhance import EnhancedPrompt, build_request
from studio.llm.pricing import cost
from studio.registry.loader import get_registry


@pytest.fixture
async def client(db, in_memory_queue):
    enhance_mod._cache.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as c:
        yield c


class FakeMessages:
    def __init__(self, response):
        self.response = response
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def fake_response(*, text="A red kite climbs over the bay, tail ribbons snapping", stop="end_turn",
                  model="claude-sonnet-5-6", parsed=True):
    answer = EnhancedPrompt(prompt=text, changes=["Added motion beats"]).model_dump_json()
    return SimpleNamespace(
        model=model, stop_reason=stop, stop_details=SimpleNamespace(category="general_harms") if stop == "refusal" else None,
        usage=SimpleNamespace(input_tokens=900, output_tokens=300, cache_read_input_tokens=0, cache_creation_input_tokens=0),
        # an unparsed answer is a cut-off one: its JSON stops partway
        content=[SimpleNamespace(type="text", text=answer if parsed else answer[: len(answer) // 2])],
        _request_id="req_test",
    )


@pytest.fixture
def live(monkeypatch):
    def install(response):
        messages = FakeMessages(response)
        monkeypatch.setattr(get_settings(), "llm_mode", "live")
        monkeypatch.setattr(llm_client, "get_client", lambda: SimpleNamespace(beta=SimpleNamespace(messages=messages)))
        return messages
    return install


async def ledger():
    from studio.db.session import get_sessionmaker

    async with get_sessionmaker()() as s:
        return (await s.execute(select(SpendLedger).where(SpendLedger.provider == "anthropic"))).scalars().all()


def test_request_carries_dialect_direction_and_mention_rules():
    from studio.director.compiler import ShotDirection

    veo = get_registry().model("veo-3.1")
    text = build_request(veo, "i2v", "@maya runs", ShotDirection.model_validate(
        {"camera_moves": [{"id": "dolly_in"}], "lighting": "golden_hour"}))
    assert "Flowing, concrete sentences" in text and "can generate sound" in text
    assert "starts from the user's image" in text
    assert "camera movement" in text and "lighting and colour palette" in text
    assert text.endswith("User's idea:\n@maya runs")


def test_token_pricing():
    assert cost("claude-sonnet-5-6", input_tokens=1_000_000, output_tokens=0) == Decimal("2")
    assert cost("claude-opus-5-6", input_tokens=0, output_tokens=1_000_000) == Decimal("20")
    assert cost("claude-sonnet-5-6", input_tokens=0, output_tokens=0, cache_read=1_000_000) == Decimal("0.1")
    assert cost("claude-opus-5-5", input_tokens=0, output_tokens=1_000_000) == Decimal("20")  # still offered
    assert cost("claude-fable-5-2", input_tokens=1_000_000, output_tokens=1_000_000) == Decimal("48")
    # an id the table doesn't list (one named in .env) is booked at the dearest rates, never too low
    assert cost("claude-fable-9", input_tokens=1_000_000, output_tokens=1_000_000) == Decimal("60")
    assert cost("claude-haiku-5-5", input_tokens=100_000, output_tokens=1_000_000) == Decimal("0.51")
    assert cost("claude-haiku-5-5", input_tokens=200_000, output_tokens=0) == Decimal("0.1")  # the long-prompt card


async def test_calls_name_the_model_and_a_typical_price(client):
    r = await client.get("/llm/calls")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "mock"  # free now; the prices are what it would cost live
    assert body["calls"]["enhance"] == {"model": "claude-sonnet-5-6", "name": "Claude Sonnet 5.6",
                                        "usd": float(cost("claude-sonnet-5-6", input_tokens=1_200, output_tokens=600))}
    assert body["calls"]["cinema.director"]["name"] == "Claude Opus 5.6"
    assert all(0 < c["usd"] < 1 for c in body["calls"].values())


async def test_settings_pick_which_claude_writes(client, live):
    messages = live(fake_response(model="claude-haiku-5-5"))
    bad = await client.patch("/budget", json={"llm_fast_model": "gpt-5"})
    assert bad.status_code == 422 and "isn't a Claude model" in bad.text
    budget = await client.patch("/budget", json={"llm_fast_model": "claude-haiku-5-5"})
    try:
        assert budget.status_code == 200, budget.text
        body = budget.json()
        assert body["llm_fast_model"] == "claude-haiku-5-5" and body["llm_smart_model"] == "claude-opus-5-6"
        assert [m["id"] for m in body["claude_models"]] == ["claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5",
                                                             "claude-opus-5-5", "claude-sonnet-5-5"]
        calls = (await client.get("/llm/calls")).json()["calls"]
        assert calls["enhance"]["model"] == "claude-haiku-5-5" and calls["faceless.script"]["model"] == "claude-opus-5-6"

        r = await client.post("/llm/enhance", json={"model_id": "veo-3.1", "mode": "t2v", "prompt": "a kite, briefly"})
        assert r.status_code == 200, r.text
        call = messages.calls[0]
        # Haiku has no server-side fallback, so the request must not ask for one
        assert call["model"] == "claude-haiku-5-5" and "fallbacks" not in call and "betas" not in call

        # with Claude live, its writing is part of what a run is charged
        est = (await client.post("/pipelines/estimate", json={"recipe": "faceless", "input": {
            "topic": "x", "minutes": 1, "format": "motion"}})).json()
        assert est["claude_usd"] == est["claude_live_usd"] > 0 and est["estimate_usd"] >= est["claude_usd"]
    finally:
        await client.patch("/budget", json={"llm_fast_model": get_settings().llm_fast_model})


async def test_mock_mode_is_free_and_keeps_mentions(client):
    r = await client.post("/llm/enhance", json={"model_id": "kling-4.0", "mode": "t2v", "prompt": "@juno runs"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mock"] is True and body["cost_usd"] == 0
    assert body["prompt"].startswith("@juno runs,") and body["warnings"] == []


async def test_a_prompt_may_be_as_long_as_the_model_takes(client):
    long = {"mode": "t2v", "prompt": "a kite over the bay, " * 250}  # 5,250 characters
    assert (await client.post("/llm/enhance", json={"model_id": "kling-4.0", **long})).status_code == 200
    r = await client.post("/llm/enhance", json={"model_id": "veo-3.1", **long})
    assert r.status_code == 422 and r.json()["detail"] == "Veo 3.1 takes prompts of up to 4000 characters"


async def test_live_call_is_structured_charged_and_cached(client, live):
    messages = live(fake_response())
    before = len(await ledger())
    payload = {"model_id": "seedance-2.6", "mode": "t2v", "prompt": "a kite over the bay"}
    r = await client.post("/llm/enhance", json=payload)
    assert r.status_code == 200, r.text
    assert r.json()["prompt"].startswith("A red kite climbs") and r.json()["mock"] is False

    call = messages.calls[0]
    assert call["model"] == "claude-sonnet-5-6" and call["fallbacks"] == "default"
    assert call["betas"] == ["server-side-fallback-2026-07-01"]
    assert call["output_config"] == {"effort": "low", "format": {
        "type": "json_schema", "schema": anthropic.transform_schema(EnhancedPrompt)}}

    rows = await ledger()
    assert len(rows) == before + 1
    row = max(rows, key=lambda e: e.created_at)
    assert row.amount_usd == cost("claude-sonnet-5-6", input_tokens=900, output_tokens=300)
    assert row.basis["purpose"] == "enhance" and row.route_id == "anthropic/claude-sonnet-5-6"

    again = await client.post("/llm/enhance", json=payload)
    assert again.json()["prompt"] == r.json()["prompt"] and len(messages.calls) == 1  # cached, not re-billed
    assert len(await ledger()) == before + 1
    history = (await client.get("/budget/history")).json()["entries"]
    assert history[0]["kind"] == "claude" and history[0]["label"] == "Claude: enhance"


async def test_a_mock_answer_isnt_served_once_claude_is_live(client, live):
    payload = {"model_id": "seedance-2.6", "mode": "t2v", "prompt": "a kite over the marsh"}
    assert (await client.post("/llm/enhance", json=payload)).json()["mock"] is True
    live(fake_response())
    assert (await client.post("/llm/enhance", json=payload)).json()["mock"] is False


async def test_a_fallback_books_the_declined_attempt_too(client, live):
    """After a refusal fallback, top-level usage is only the attempt that answered; each attempt in `iterations` is
    booked on the model that ran it."""
    response = fake_response(model="claude-opus-4-8")
    response.usage.iterations = [
        SimpleNamespace(type="message", model=None, input_tokens=900, output_tokens=40, cache_read_input_tokens=0,
                        cache_creation_input_tokens=0),
        SimpleNamespace(type="fallback_message", model="claude-opus-4-8", input_tokens=900, output_tokens=300,
                        cache_read_input_tokens=0, cache_creation_input_tokens=0)]
    live(response)
    r = await client.post("/llm/enhance", json={"model_id": "seedance-2.6", "mode": "t2v", "prompt": "a kite falls"})
    assert r.status_code == 200, r.text
    row = max(await ledger(), key=lambda e: e.created_at)
    assert row.amount_usd == (cost("claude-sonnet-5-6", input_tokens=900, output_tokens=40)
                              + cost("claude-opus-4-8", input_tokens=900, output_tokens=300))
    assert row.estimated  # served by another model than the one asked for


async def test_dropped_mentions_are_flagged(client, live):
    live(fake_response(text="A fox runs through tall grass"))
    r = await client.post("/llm/enhance", json={"model_id": "veo-3.1", "mode": "t2v", "prompt": "@juno runs"})
    assert r.json()["warnings"] == ["@juno was dropped; add it back if you need it"]


async def test_refusal_is_reported_and_still_billed(client, live):
    live(fake_response(stop="refusal", parsed=False))
    before = len(await ledger())
    r = await client.post("/llm/enhance", json={"model_id": "veo-3.1", "mode": "t2v", "prompt": "something"})
    assert r.status_code == 502 and "declined" in r.json()["detail"]
    assert len(await ledger()) == before + 1


@pytest.mark.parametrize(("stop", "says"), [("max_tokens", "ran out of room"), ("end_turn", "expected shape")])
async def test_cut_off_answer_is_reported_and_still_billed(client, live, stop, says):
    live(fake_response(stop=stop, parsed=False))
    before = len(await ledger())
    r = await client.post("/llm/enhance", json={"model_id": "veo-3.1", "mode": "t2v", "prompt": "something"})
    assert r.status_code == 502 and says in r.json()["detail"]
    assert len(await ledger()) == before + 1


async def test_an_answer_outside_its_schema_is_thrown_away(client, live):
    """`schema_enforcement_failed` is billed like any answer, and its text isn't used even when it happens to parse."""
    live(fake_response(stop="schema_enforcement_failed"))
    before = len(await ledger())
    r = await client.post("/llm/enhance", json={"model_id": "veo-3.1", "mode": "t2v", "prompt": "something else"})
    assert r.status_code == 502 and "expected shape" in r.json()["detail"]
    assert len(await ledger()) == before + 1


async def test_spending_switch_blocks_live_calls(client, live):
    messages = live(fake_response())
    assert (await client.patch("/budget", json={"live_enabled": False})).status_code == 200
    try:
        r = await client.post("/llm/enhance", json={"model_id": "veo-3.1", "mode": "t2v", "prompt": "x"})
        assert r.status_code == 402 and messages.calls == []
    finally:
        await client.patch("/budget", json={"live_enabled": True})


async def test_a_runs_claude_step_keeps_to_the_runs_cap(client, live):
    """A Claude call made for a run counts toward the run's cap like its takes: one that wouldn't fit isn't sent."""
    from studio.db.models import PipelineRun, RunStatus
    from studio.db.session import session_scope

    messages = live(fake_response())
    user = get_settings().owner_user_id
    async with session_scope() as s:
        run = PipelineRun(user_id=user, recipe="faceless", title="tight", status=RunStatus.running, input={},
                          cap_usd=Decimal("0.0001"))
        s.add(run)
    token = llm_client.CURRENT_RUN.set(run.id)
    try:
        async with session_scope() as s:
            with pytest.raises(llm_client.BudgetBlocked, match=r"the run's \$0\.00 cap would be exceeded"):
                await llm_client.structured(s, user, purpose="enhance", model="claude-sonnet-5-6", system="s",
                                            prompt="p", output=EnhancedPrompt, mock=lambda: None)
    finally:
        llm_client.CURRENT_RUN.reset(token)
        async with session_scope() as s:  # the test database is shared: no run left for the reaper to wake
            await s.delete(await s.get(PipelineRun, run.id))
    assert messages.calls == []


async def test_missing_key_explains_itself(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_mode", "live")
    monkeypatch.setattr(llm_client, "_client", None)
    r = await client.post("/llm/enhance", json={"model_id": "veo-3.1", "mode": "t2v", "prompt": "x"})
    assert r.status_code == 503 and "Settings > Providers" in r.json()["detail"]
