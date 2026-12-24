"""Payload hooks for image models."""

from __future__ import annotations

from math import isqrt
from typing import Any

from studio.registry.schema import ModelSpec, Route
from studio.registry.validate import NormalizedRequest

PIXELS = {"1.5k": 1536 * 1536, "2k": 2048 * 2048, "4k": 3840 * 2160}


def pixel_size(*, spec: ModelSpec, route: Route, req: NormalizedRequest, payload: dict[str, Any]) -> dict[str, Any]:
    """`image_size` in pixels for the picture's resolution and aspect: about as many as PIXELS says, never more (a
    route's price tiers and limits count them), in multiples of 16."""
    area = PIXELS[payload.pop("_resolution")]
    w, h = (int(x) for x in payload.pop("_aspect_ratio").split(":"))
    payload["image_size"] = {"width": isqrt(area * w // h) // 16 * 16, "height": isqrt(area * h // w) // 16 * 16}
    return payload
