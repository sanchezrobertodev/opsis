"""The model picker's "from" price: only routes that are set up count, so a model isn't shown free when it isn't."""

from __future__ import annotations

from datetime import date, timedelta

from studio.api.routers.registry import _from_price, _gone
from studio.config import get_settings
from studio.pipelines.recipes.common import start_frame_mode
from studio.registry.loader import load_registry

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
    from studio.registry.routing import RoutingEnv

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
