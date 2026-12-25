"""Runway payload shapes that a flat field map can't express."""

from __future__ import annotations

from typing import Any

from studio.registry.schema import ModelSpec, Route
from studio.registry.validate import NormalizedRequest


def act_two(*, spec: ModelSpec, route: Route, req: NormalizedRequest, payload: dict[str, Any]) -> dict[str, Any]:
    """Act-Two takes `{type, uri}` objects: the character may be an image or a video, the reference a video."""
    kinds = {m.role: m.kind for m in req.media}
    if isinstance(payload.get("character"), str):
        payload["character"] = {"type": kinds.get("character_image") or "image", "uri": payload["character"]}
    if isinstance(payload.get("reference"), str):
        payload["reference"] = {"type": "video", "uri": payload["reference"]}
    return payload


def keyframe(*, spec: ModelSpec, route: Route, req: NormalizedRequest, payload: dict[str, Any]) -> dict[str, Any]:
    """Aleph 2 takes a changed frame as a keyframe: the picture and its time in the clip."""
    if frame := payload.pop("_frame", None):
        payload["keyframes"] = [{"uri": frame, "seconds": payload.pop("_frame_at")}]
    return payload


def references(*, spec: ModelSpec, route: Route, req: NormalizedRequest, payload: dict[str, Any]) -> dict[str, Any]:
    """The Muse models and PixVerse V7 take references as objects; a picture's tag is what the prompt calls it."""
    for name in ("references", "referenceImages"):
        if name in payload:
            payload[name] = [{"uri": uri, "tag": f"Image{n}"} for n, uri in enumerate(payload[name], 1)]
    for name, kind in (("referenceVideos", "video"), ("referenceAudio", "audio")):
        if name in payload:
            payload[name] = [{"type": kind, "uri": uri} for uri in payload[name]]
    return payload


# Output sizes by resolution and aspect (Kling 4.0, Veo 3.1); "auto" and frame-led takes follow the model or the frame
_RATIOS = {
    "720p": {"16:9": "1280:720", "9:16": "720:1280", "1:1": "940:940", "21:9": "1460:624"},
    "1080p": {"16:9": "1920:1080", "9:16": "1080:1920", "1:1": "1440:1440", "21:9": "2200:940"},
}


def ratio_and_frames(*, spec: ModelSpec, route: Route, req: NormalizedRequest,
                     payload: dict[str, Any]) -> dict[str, Any]:
    """Kling 4.0 and Veo 3.1: `ratio` names the size (aspect and resolution in one), and frames past the first go in
    one `promptImage` list of `{uri, position}` (the first, up to 8 middle ones, the last)."""
    return _sized(_RATIOS, req, payload)


# Kling 4.5's sizes
_RATIOS_4_5 = {
    "480p": {"16:9": "854:480", "9:16": "480:854", "1:1": "640:640", "4:3": "752:560", "3:4": "560:752",
             "21:9": "992:432"},
    "1080p": {"16:9": "1920:1080", "9:16": "1080:1920", "1:1": "1440:1440", "4:3": "1664:1248", "3:4": "1248:1664",
              "21:9": "2206:946"},
}


def drafts_and_frames(*, spec: ModelSpec, route: Route, req: NormalizedRequest,
                      payload: dict[str, Any]) -> dict[str, Any]:
    """Kling 4.5: a 480p take is a draft. Finishing one sends its task id and nothing else about the take."""
    if "draftTaskId" in payload:
        return payload
    draft = {"draft": True} if req.params["resolution"] == "480p" else {}
    return {**_sized(_RATIOS_4_5, req, payload), **draft}


def _sized(ratios: dict[str, dict[str, str]], req: NormalizedRequest, payload: dict[str, Any]) -> dict[str, Any]:
    res = str(req.params.get("resolution") or "720p")
    payload["ratio"] = ratios.get(res, {}).get(str(req.params.get("aspect_ratio")), f"auto_{res}")
    middle, last = payload.pop("_middle", None) or [], payload.pop("_last", None)
    if "promptImage" in payload and (middle or last):
        middle = middle if isinstance(middle, list) else [middle]
        payload["promptImage"] = [{"uri": payload["promptImage"], "position": "first"},
                                  *({"uri": u, "position": "middle"} for u in middle),
                                  *([{"uri": last, "position": "last"}] if last else [])]
    return payload
