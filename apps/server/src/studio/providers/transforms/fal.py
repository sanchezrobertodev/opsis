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


def edit_length(*, spec: ModelSpec, route: Route, req: NormalizedRequest, payload: dict[str, Any]) -> dict[str, Any]:
    """Muse Video 2 makes an edit as many whole seconds long as `duration` says: as long as the clip."""
    if req.mode == "video_edit":
        clip = next(m for m in req.media if m.role == "input_video")
        if clip.duration_ms:
            payload["duration"] = round(clip.duration_ms / 1000)
    return payload


def named_references(*, spec: ModelSpec, route: Route, req: NormalizedRequest,
                     payload: dict[str, Any]) -> dict[str, Any]:
    """PixVerse V7 takes each reference with the name the prompt calls it by (@Image1, @Video1, @Audio1)."""
    for kind in ("image", "video", "audio"):
        if links := payload.get(f"{kind}_references"):
            payload[f"{kind}_references"] = [{f"{kind}_url": link, "ref_name": f"{kind.capitalize()}{n}"}
                                             for n, link in enumerate(links, 1)]
    return payload
