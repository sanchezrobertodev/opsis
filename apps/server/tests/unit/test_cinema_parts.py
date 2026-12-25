"""Cinema Studio pieces without a database: the shot plan's clean-up, the document, the cut's filter graph, and one
moment of a take changed."""

from __future__ import annotations

import subprocess
import uuid

import pytest
from pydantic import ValidationError

from studio.cinema.document import CinemaDocument
from studio.cinema.planner import PlannedScene, PlannedShot, ShotPlan, mock_plan, to_scenes
from studio.director.library import get_library
from studio.media.ffmpeg import FFMPEG, ffmpeg, probe
from studio.media.swap import cut_moment, put_back
from studio.media.timeline import join_graph
from studio.pipelines.recipes.cinema import CinemaEditInput, CinemaEditRecipe
from studio.pipelines.recipes.common import fit_size
from studio.registry.loader import get_registry


def test_plan_drops_unknown_ids_clamps_and_caps():
    plan = ShotPlan(scenes=[
        PlannedScene(heading="INT. ROOM", summary="s", shots=[
            PlannedShot(action="A", shot_size="enormous", angle="low", camera_moves=["dolly_in", "warp_drive"],
                        duration=40, continuity="continue"),
            PlannedShot(action="B", shot_size="close_up", duration=1, continuity="continue",
                        emotions=[{"who": "Maya", "emotion": "grief"}, {"who": "@maya", "emotion": "joy"},
                                  {"who": "@kai", "emotion": "smugness"}]),
        ]),
        PlannedScene(heading="EXT. ROAD", summary="t", shots=[PlannedShot(action="C"), PlannedShot(action="D")]),
    ])
    scenes, warnings = to_scenes(plan, get_library(), max_shots=3)
    a, b = scenes[0].shots
    assert a.direction.shot_size is None and a.direction.angle == "low"
    assert [m.id for m in a.direction.camera_moves] == ["dolly_in"] and a.duration == 10
    assert a.continuity == "cut" and b.continuity == "continue" and b.duration == 3  # a scene opens on a cut
    # one feeling per cast member, as an @handle; unknown emotions are dropped
    assert [(c.who, c.emotion) for c in b.direction.cast_emotions] == [("@maya", "grief")]
    assert [s.action for s in scenes[1].shots] == ["C"]
    assert warnings == ["the plan had more than 3 shots; the rest were left out", "unknown camera moves dropped: warp_drive"]
    # a limit reached exactly at the end of a scene leaves the next scenes out: said too
    scenes, warnings = to_scenes(plan, get_library(), max_shots=2)
    assert len(scenes) == 1 and "the plan had more than 2 shots; the rest were left out" in warnings
    assert to_scenes(plan, get_library(), max_shots=4)[1] == ["unknown camera moves dropped: warp_drive"]


def test_mock_plan_uses_the_cast():
    plan = mock_plan("One. Two.\n\nThree.", ["maya"], 12)
    assert [[s.action for s in sc.shots] for sc in plan.scenes] == [["@maya One.", "Two."], ["@maya Three."]]


def test_document_rules():
    with pytest.raises(ValidationError, match="unique"):
        CinemaDocument.model_validate({"scenes": [{"id": "caaa", "shots": [{"id": "caaa"}]}]})
    with pytest.raises(ValidationError):
        CinemaDocument.model_validate({"scenes": [{"shots": [{"id": "Bad Id"}]}]})


def test_join_graph_mixes_cuts_and_fades():
    graph, total = join_graph([4.0, 3.0, 2.0], ["cut", "fade", "cut"], 0.5)
    assert "xfade=transition=fade:duration=0.500:offset=3.500" in graph
    # each part's sound is exactly its frames long (48 kHz, 2,000 samples a frame)
    assert "[1:a]asetpts=PTS-STARTPTS,apad=whole_len=144000,atrim=end_sample=144000[p1a]" in graph
    assert "[v1][a1][p2v][p2a]concat=n=2:v=1:a=1" in graph
    assert total == pytest.approx(4.0 + 3.0 - 0.5 + 2.0)
    # a fade never takes more than half of either clip (0.6 s is 14 frames, so 7 at most)
    graph, total = join_graph([0.6, 0.6], ["cut", "fade"], 2.0)
    assert "duration=0.292" in graph and total == pytest.approx(21 / 24)


def test_the_cut_is_planned_in_whole_frames():
    from studio.media.timeline import FPS, plan, to_frames

    assert [to_frames(s) for s in (0.5, 1 / 48, 3 / 48, 2.99)] == [12, 1, 2, 72]  # halves round up, as in JS
    p = plan([4.0, 3.0, 0.1, 2.0], ["cut", "fade", "cut", "fade"], 0.5)
    assert [(s.start, s.frames, s.overlap) for s in p.segments] == [(0, 96, 0), (84, 72, 12), (156, 5, 0),
                                                                     (159, 48, 2)]
    assert p.frames == 207 and p.seconds == pytest.approx(207 / FPS)


def test_title_card_text_wraps_inside_the_card():
    from studio.media.timeline import CARD_TEXT_WIDTH, _font, wrap

    font, width = _font(65), 1280 * CARD_TEXT_WIDTH
    text = wrap("The keeper climbed the stairs one last time, and the lamp went dark over the harbour", font, width)
    lines = text.split("\n")
    assert len(lines) > 1 and all(font.getlength(line) <= width for line in lines)
    assert wrap("Short\nTwo lines", font, width) == "Short\nTwo lines"  # typed line breaks stay
    split = wrap("A" * 80, font, 300).split("\n")  # one word wider than the card is split between letters
    assert len(split) > 1 and all(font.getlength(line) <= 300 for line in split)


def test_a_chain_whose_first_shot_made_nothing_ends():
    """Shot 1's takes were all refused: shot 2 can't continue from it, nor shot 3 from shot 2, so the run ends with
    nothing to show rather than waiting forever for takes nobody will make."""
    import uuid

    from studio.pipelines.recipes.cinema import CinemaTakesInput, CinemaTakesRecipe, take_key

    inp = CinemaTakesInput(project_id=uuid.uuid4(), model_id="kling-4.0", takes=2, shots=[
        {"key": "sone", "prompt": "a lighthouse"}, {"key": "stwo", "prompt": "the lamp", "continue_from": "sone"},
        {"key": "sthree", "prompt": "the sea", "continue_from": "stwo"}])
    refused = {take_key("sone", n): {"failed": "moderation"} for n in (1, 2)}
    recipe = CinemaTakesRecipe()
    assert recipe.result(inp, refused) == {"takes": {"sone": [], "stwo": [], "sthree": []}}
    assert recipe.failure(inp, refused) == "No take came out. Check each take's error and try again."
    assert recipe.result(inp, {take_key("sone", 1): {"failed": "moderation"}}) is None  # take 2 still rendering


@pytest.mark.parametrize("pace", [1.0, 1.1, 2.5], ids=["as long", "a bit long", "far too long"])
async def test_a_changed_moment_goes_back_on_the_frames_it_came_from(tmp_path, pace):
    """Each frame of the clip is a little brighter than the one before, so a frame out of place shows."""
    def levels(path) -> list[int]:
        return list(subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-vf", "scale=1:1:flags=area,format=gray",
                                    "-f", "rawvideo", "-"], capture_output=True, check=True).stdout)

    take, part, changed, new = (tmp_path / f"{n}.mp4" for n in ("take", "part", "changed", "new"))
    x264 = ("-c:v", "libx264", "-crf", "4", "-pix_fmt", "yuv420p")
    await ffmpeg("-f", "lavfi", "-i", "color=black:s=320x180:r=30000/1001:d=2.5,geq=lum='16+2.5*N':cb=128:cr=128",
                 "-f", "lavfi", "-i", "sine=440:d=2.5", *x264, "-c:a", "aac", str(take))
    assert await cut_moment(take, part, 1.0, 2.0) == pytest.approx(30 * 1001 / 30000, abs=0.001)
    before, cut = levels(take), await probe(part)
    assert levels(part) == pytest.approx(before[30:60], abs=2) and not cut.has_audio
    # as long as its 30 frames, the last one's time counted: it's what the model is asked for, and paid for
    assert cut.duration_ms == pytest.approx(1001, abs=2) and cut.fps == pytest.approx(29.97, abs=0.01)

    await ffmpeg("-i", str(part), "-vf", f"geq=lum=235:cb=128:cr=128,setpts=PTS*{pace}", *x264, str(changed))
    await put_back(take, changed, new, 1.0, 2.0)
    after, info = levels(new), await probe(new)
    assert len(after) == len(before) and info.has_audio and abs(info.duration_ms - 2500) < 60
    assert [i for i, (a, b) in enumerate(zip(before, after, strict=True)) if abs(a - b) > 4] == [*range(31, 60)]
    assert min(after[33:57]) > 250 > max(after[31], after[59])  # it blends in and out over three frames
    with pytest.raises(ValueError, match=r"isn't in this clip, which is 2\.5 s long"):
        await cut_moment(take, tmp_path / "x.mp4", 3, 4)


def test_what_an_edit_of_a_take_may_ask_for():
    reg, recipe = get_registry(), CinemaEditRecipe()

    def refused(**asked) -> list[str]:
        return recipe.validate(CinemaEditInput(project_id=uuid.uuid4(), shot_key="sone", take_asset_id=uuid.uuid4(),
                                               **{"model_id": "kling-4.0", "prompt": "Make it snow", **asked}), reg)

    assert refused() == refused(start_s=1, end_s=3) == refused(model_id="mirelo-sfx-2.1", prompt="") == []
    assert refused(model_id="runway-aleph-2", frame_at=1.5) == refused(model_id="ltx-2.5-shot-edit", frame_at=0) == []
    assert refused(prompt=" ") == refused(model_id="runway-aleph-2", frame_at=1, prompt="") == ["say what to change"]
    assert refused(start_s=1) == ["a moment needs both the second it starts at and the one it ends at"]
    assert refused(start_s=1, end_s=1.5) == ["a moment is at least 1 s long"]
    assert refused(model_id="mirelo-sfx-2.1", start_s=1, end_s=3) == ["sound is added to a whole take, not to one moment of it"]
    assert refused(frame_at=1) == ["'kling-4.0' can't make a clip follow a changed frame"]
    assert refused(model_id="ltx-2.5-shot-edit") == ["'ltx-2.5-shot-edit' can't edit a clip by instruction, nor add sound to one"]
    assert refused(model_id="runway-aleph-2", frame_at=4, start_s=1, end_s=3) == ["the frame has to be in the moment that changes"]
    assert refused(model_id="runway-aleph-2", frame_at=1, image_model_id="kling-4.0") == [
        "'kling-4.0' can't draw a frame from a reference picture"]


def test_a_films_size_fits_the_model_its_filmed_on():
    reg = get_registry()

    def filmed(model: str, mode: str, **params) -> dict:
        return fit_size(reg.models[model], mode, params)

    # one it makes, or none asked for, stays as it is
    assert filmed("kling-4.5", "t2v", resolution="480p", duration=5) == {"resolution": "480p", "duration": 5}
    assert filmed("kling-4.5", "t2v", duration=5) == {"duration": 5}
    # else the smallest that's as big: 1080p for 720p (its own size anyway, so nothing's sent), or its biggest
    assert filmed("kling-4.5", "t2v", resolution="720p", duration=5) == {"duration": 5}
    assert filmed("kling-4-flash", "t2v", resolution="4k") == {}
    assert filmed("kling-4.0", "t2v", resolution="480p") == {}
    assert filmed("minimax-h3", "t2v", resolution="1080p") != {}
