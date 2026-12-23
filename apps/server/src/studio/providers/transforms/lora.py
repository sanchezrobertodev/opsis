"""LoRA payloads: a mentioned character's trained weights arrive as staged links in the `lora` role; fal wants them as
one `loras` list of {path, scale}."""

from __future__ import annotations

from typing import Any

from studio.registry.schema import ModelSpec, Route
from studio.registry.validate import NormalizedRequest

PARKED = "_lora"  # where the route's media map parks the staged links for this transform


def lora_list(*, spec: ModelSpec, route: Route, req: NormalizedRequest, payload: dict[str, Any]) -> dict[str, Any]:
    links = payload.pop(PARKED, None) or []
    scale = float(req.params.get("lora_scale", 1.0))
    if links:
        payload["loras"] = [{"path": path, "scale": scale} for path in links]
    return payload
