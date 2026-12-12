"""Songs with lyrics: a `sections` param ([{name, lines, duration}]) parked by the route's map as `_song`, sent as
ElevenLabs' composition plan for music_v2_5: one chunk per section ("[Name]" then its lines, held to its duration),
each carrying the prompt's styles. A plan can't go with a prompt or a length, so those leave the payload."""

from __future__ import annotations

import re
from typing import Any

from studio.registry.schema import ModelSpec, Route
from studio.registry.validate import NormalizedRequest

SONG = "_song"


def song_plan(*, spec: ModelSpec, route: Route, req: NormalizedRequest, payload: dict[str, Any]) -> dict[str, Any]:
    sections = payload.pop(SONG, None)
    if not sections:
        return payload
    styles = [s.strip() for s in re.split(r"[,;]\s*", str(payload.pop("prompt", "") or "")) if s.strip()]
    payload.pop("music_length_ms", None)
    payload.pop("force_instrumental", None)
    # v2 models keep each chunk's duration, so the captions can follow the sections' timing; the first chunk's styles
    # set the song's genre, and repeating them on every chunk keeps it from drifting
    payload["composition_plan"] = {"chunks": [
        {"text": "\n".join(([f"[{name}]"] if (name := s["name"].strip("[] ")) else []) + s["lines"]),
         "duration_ms": round(s["duration"] * 1000), "positive_styles": styles[:12]}
        for s in sections
    ]}
    return payload
