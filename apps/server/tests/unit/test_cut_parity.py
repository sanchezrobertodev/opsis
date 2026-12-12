"""The Cinema cut's preview (apps/web/src/lib/cut.ts, Remotion in the browser) and its export (media/timeline.py,
ffmpeg) must lay a film out the same way. apps/web/src/lib/cut.parity.json holds films with the preview's plan of
each, which cut.parity.test.mts keeps in step with cut.ts; this checks the export, fed what the Cut tab sends, plans
them alike: the same items in the same frames, and each sound at the same place, length and fades to within the
rounding a frame allows. Lengths come from the fixture (the export probes the files; ingest stored those values)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from studio.media.timeline import FPS, Sound, _placed, clip_seconds, plan
from studio.pipelines.recipes.cinema import CinemaExportInput

FIXTURE = Path(__file__).resolve().parents[4] / "apps" / "web" / "src" / "lib" / "cut.parity.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))


def fade(line: str, kind: str) -> float:
    m = re.search(rf"afade=t={kind}:(?:st=[\d.]+:)?d=([\d.]+)", line)
    return float(m.group(1)) if m else 0.0


@pytest.mark.parametrize("case", CASES, ids=lambda c: str(c["id"]))
def test_the_export_plans_a_film_as_the_preview_does(case):
    preview = case["preview"]
    if preview["export"] is None:
        assert preview["frames"] == 0  # nothing to cut: the Cut tab shows no Export button
        return
    inp = CinemaExportInput.model_validate(preview["export"])  # the export takes what the preview plays

    # ops.timeline_cut, with the takes' lengths from the fixture
    lengths, transitions, trims = [], [], []
    for item in inp.items:
        if item.take:
            full = (case["takes"].get(str(item.take.asset_id)) or 0) / 1000
            start, length = clip_seconds(full, item.take.trim_in, item.take.trim_out)
            lengths.append(length)
            trims.append(start)
            transitions.append(item.take.transition)
        else:
            lengths.append(item.card.duration)
            trims.append(0.0)
            transitions.append(item.card.transition)
    transitions[0] = "cut"
    p = plan(lengths, transitions, inp.fade_seconds)

    assert p.frames == preview["frames"]
    assert [(s.frames, s.overlap, s.start) for s in p.segments] == \
        [(i["frames"], i["overlap"], i["start"]) for i in preview["items"]]
    assert [str(i.take.asset_id) if i.take else None for i in inp.items] == [i["asset"] for i in preview["items"]]
    assert trims == pytest.approx([i["trimFrom"] for i in preview["items"]])

    # timeline.mix_tracks: each sound as _placed lays it under the film
    played = {s["id"]: s for s in preview["sounds"]}
    assert len(preview["placed"]) == len(inp.audio)
    for sound_id, clip in zip(preview["placed"], inp.audio, strict=True):
        full = case["sounds"][str(clip.asset_id)] / 1000  # what sound_seconds probes
        available = max(0.0, full - clip.trim_in)
        seconds = min(clip.length, available) if clip.length else available
        sound = Sound(Path("x"), clip.track, clip.start, clip.trim_in, clip.length, clip.volume, clip.fade_in,
                      clip.fade_out)
        line = _placed(0, sound, seconds, p.seconds, "s")
        pv = played.get(sound_id)
        if pv is None:  # the preview can't play under half a frame of sound
            assert line is None or min(seconds, p.seconds - clip.start) * FPS < 0.5, sound_id
            continue
        assert line is not None, sound_id  # the export drops a sound the preview plays
        start = int(re.search(r"adelay=(\d+)", line).group(1)) / 1000
        assert abs(start * FPS - pv["from"]) <= 0.5 + 0.024, sound_id
        assert abs(min(seconds, p.seconds - clip.start) * FPS - pv["frames"]) <= 1, sound_id
        assert abs(fade(line, "in") * FPS - pv["fadeIn"]) <= 1, sound_id
        assert abs(fade(line, "out") * FPS - pv["fadeOut"]) <= 1, sound_id
