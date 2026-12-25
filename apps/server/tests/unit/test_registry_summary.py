"""The model picker's "from" price: only routes that are set up count, so a model isn't shown free when it isn't."""

from __future__ import annotations

from datetime import date, timedelta

from studio.api.routers.presets import _live_price
from studio.api.routers.registry import _from_price, _gone, _not_held
from studio.config import get_settings
from studio.pipelines.recipes.common import start_frame_mode
from studio.providers.local_status import local_blockers
from studio.registry.loader import load_registry
from studio.registry.routing import NormalizedRequest, RoutingEnv, candidates, cheapest_live_estimate

REG = load_registry(get_settings().resolve_registry_dir())


def test_a_free_route_counts_only_once_it_is_set_up(monkeypatch):
    spec = REG.models["gpt-image-2.6"]  # fal (paid) and Codex (the ChatGPT plan's allowance, $0)
    s = get_settings()
    monkeypatch.setattr(s, "fal_key", "k")
    monkeypatch.setattr(s, "codex_bin", "")
    assert _from_price(REG, spec) > 0
    monkeypatch.setattr(s, "codex_bin", "codex")
    assert _from_price(REG, spec) == 0
    monkeypatch.setattr(s, "fal_key", "")
    monkeypatch.setattr(s, "codex_bin", "")
    assert _from_price(REG, spec) == 0  # nothing set up yet: every route's price, as before


def test_stories_and_films_leave_out_models_that_need_more_than_a_picture():
    assert start_frame_mode(REG.models["wan-move"]) is None  # motion paths, drawn on the frame
    assert start_frame_mode(REG.models["wan-uni3c"]) is None  # a clip whose camera it copies
    assert start_frame_mode(REG.models["kling-4-flash"]).id == "i2v"


def test_a_free_route_whose_runner_is_down_doesnt_make_the_model_look_free(monkeypatch):
    spec = REG.models["gpt-image-2.6"]
    s = get_settings()
    monkeypatch.setattr(s, "fal_key", "k")
    monkeypatch.setattr(s, "codex_bin", "codex")
    env = RoutingEnv(provider_mode="live", live_allowlist=set(), has_key=lambda _p: True, has_adapter=lambda _a: True)
    assert _from_price(REG, spec, env) == 0
    env.reachable = lambda p: p != "codex"  # the Codex runner is down or signed out: fal draws, and is billed
    assert _from_price(REG, spec, env) > 0


def test_a_model_whose_routes_were_all_retired_is_no_longer_offered():
    spec = REG.models["gpt-image-2.6"].model_copy(deep=True)
    assert not _gone(spec)
    fal, codex = (next(r for r in spec.routes if r.provider == p) for p in ("fal", "codex"))
    fal.sunset = date(2026, 1, 1)
    assert not _gone(spec) and _from_price(REG, spec) == 0  # Codex still draws, for free
    codex.sunset = date.today() + timedelta(days=30)
    assert not _gone(spec)  # its day hasn't come
    codex.sunset = date(2026, 1, 1)
    assert _gone(spec) and _from_price(REG, spec) is None


def test_the_price_beside_a_mock_take_skips_retired_routes():
    spec = REG.models["veo-3.1"].model_copy(deep=True)
    env = RoutingEnv(provider_mode="mock", live_allowlist=set(), has_key=lambda _p: True, has_adapter=lambda _a: True)
    req = NormalizedRequest("veo-3.1", "t2v", "a boat", None, {"resolution": "720p", "duration": 8}, [])
    preset = next(p for p in REG.presets.values() if p.model_id in REG.models).model_copy(update={
        "model_id": "veo-3.1", "mode": "t2v", "params": {}})
    assert cheapest_live_estimate(candidates(REG, spec, req, env)) is not None and _live_price(REG, spec, preset)
    for r in spec.routes:
        r.sunset = None if r.provider == "mock" else date(2026, 1, 1)
    assert cheapest_live_estimate(candidates(REG, spec, req, env)) is None and _live_price(REG, spec, preset) is None


async def test_models_your_endpoints_volume_doesnt_hold_are_hidden(monkeypatch):
    async def env(held: str, local: bool = False) -> RoutingEnv:
        monkeypatch.setattr(get_settings(), "runpod_wan_core_models", held)
        blocked = await local_blockers(REG, {})
        return RoutingEnv(provider_mode="live", live_allowlist=set(), has_key=lambda p: local or p != "comfy_local",
                          has_adapter=lambda _a: True, blocked=lambda r, m: blocked.get((r.id, m)))

    def hidden(e: RoutingEnv) -> set[str]:
        return {m.id for m in REG.models.values() if _not_held(REG, m, e)}

    everything = await env("")
    assert not hidden(everything)
    only_there = {m.id for m in REG.models.values()
                  if {r.provider for r in m.routes} - {"mock", "comfy_local"} == {"runpod_wan_core"}}
    assert {"wan-vace", "wan-move"} <= only_there
    some = await env("wan-vace, wan-vace-depth")
    assert hidden(some) == only_there - {"wan-vace", "wan-vace-depth"}
    assert not hidden(await env("wan-vace", local=True))  # your own ComfyUI runs them all

    # LTX-2.5 is on fal too: it stays, at fal's price, and its takes go there
    ltx = REG.models["ltx-2.5"]
    assert _from_price(REG, ltx, everything) < _from_price(REG, ltx, some) == 0.54  # 6 s, fal's shortest
    req = NormalizedRequest("ltx-2.5", "t2v", "a boat", None, {"resolution": "720p", "duration": 6}, [])
    assert next(c for c in candidates(REG, ltx, req, everything)).route.id == "ltx-2.5@wan_core"
    ranked = candidates(REG, ltx, req, some)
    assert ranked[0].route.id == "ltx-2.5@fal" and ranked[0].eligible
    assert "RUNPOD_WAN_CORE_MODELS" in next(c.reason for c in ranked if c.route.id == "ltx-2.5@wan_core")
    some.provider_mode = "mock"  # what a mock take says it would cost live
    assert cheapest_live_estimate(candidates(REG, ltx, req, some)).route.id == "ltx-2.5@fal"
