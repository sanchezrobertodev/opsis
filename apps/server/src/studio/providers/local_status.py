"""Is a local engine (ComfyUI) up, and can it run each local route? Cached briefly so routing can ask on every
request."""

from __future__ import annotations

import time
from typing import Any

import httpx

from studio.config import get_settings
from studio.registry.loader import Registry

TTL_SECONDS = 5.0
_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}


async def comfy_stats(url: str) -> dict[str, Any] | None:
    """ComfyUI /system_stats, or None when the server isn't reachable. One that takes the request but answers late is
    busy (it stalls for seconds while it loads a model), not down: its last stats come back with `busy: True`."""
    now = time.monotonic()
    hit = _cache.get(url)
    if hit and now - hit[0] < TTL_SECONDS:
        return hit[1]
    stats: dict[str, Any] | None
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            r = await client.get(f"{url.rstrip('/')}/api/system_stats")
            stats = r.json() if r.status_code == 200 else None
    except httpx.ReadTimeout:
        stats = {**((hit and hit[1]) or {}), "busy": True}
    except (httpx.HTTPError, ValueError):
        stats = None
    _cache[url] = (now, stats)
    return stats


async def local_reachability(reg: Registry) -> dict[str, bool]:
    """provider id -> reachable, for local engines and providers marked `probe` (the Codex runner's heartbeat); the
    others are remote APIs, assumed up and left out, so their SDKs aren't loaded to ask."""
    from studio.providers.factory import adapter_implemented, get_adapter

    settings = get_settings()
    out: dict[str, bool] = {}
    for provider in reg.providers.values():
        if not (provider.kind == "local" or provider.probe) or not adapter_implemented(provider.adapter):
            continue
        if not provider.configured(settings):
            out[provider.id] = False  # configured off (e.g. COMFYUI_URL empty)
            continue
        out[provider.id] = await get_adapter(provider.adapter).reachable()
    return out


async def local_blockers(reg: Registry, reach: dict[str, bool]) -> dict[tuple[str, str], str]:
    """(route id, mode) -> why an engine of yours can't run it: a running local one with too little GPU memory or missing
    model files, or a cloud endpoint whose volume doesn't have the model (the provider's `models_setting`)."""
    from studio.providers.factory import get_adapter

    settings = get_settings()
    out: dict[tuple[str, str], str] = {}
    for spec in reg.models.values():
        for route in spec.routes:
            provider = reg.providers.get(route.provider)
            if provider is None or not route.enabled:
                continue
            if not provider.holds(spec.id, settings):
                why = f"{provider.name} doesn't have this model's files ({(provider.models_setting or '').upper()})"
                out.update({(route.id, mode): why for mode in route.modes})
            if provider.kind != "local" or not reach.get(provider.id):
                continue
            adapter = get_adapter(provider.adapter)
            for mode in route.modes:
                if why := await adapter.unavailable(route, mode):
                    out[(route.id, mode)] = why
    return out


async def local_state(reg: Registry) -> tuple[dict[str, bool], dict[tuple[str, str], str]]:
    """Which engines of yours are up, and which of their routes they can't run: what routing needs about them."""
    reach = await local_reachability(reg)
    return reach, await local_blockers(reg, reach)
