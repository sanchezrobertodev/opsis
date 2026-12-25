"""fal payload shapes that a flat field map can't express."""

from __future__ import annotations

from typing import Any

from studio.registry.schema import ModelSpec, Route
from studio.registry.validate import NormalizedRequest


def whole_clip(*, spec: ModelSpec, route: Route, req: NormalizedRequest, payload: dict[str, Any]) -> dict[str, Any]:
    """Mirelo makes as many seconds of sound as `duration` says: as long as the clip."""
    clip = next(m for m in req.media if m.role == "input_video")
    if clip.duration_ms:
        payload["duration"] = clip.duration_ms / 1000
    return payload


def shot_edit(*, spec: ModelSpec, route: Route, req: NormalizedRequest, payload: dict[str, Any]) -> dict[str, Any]:
    """LTX-2.5 Shot Edit takes a changed frame as a keyframe: the picture and its time in the clip."""
    payload["keyframes"] = [{"image_url": payload.pop("_frame"), "time": payload.pop("_frame_at")}]
    return payload
