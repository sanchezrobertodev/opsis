"""Faceless Studio pieces that need no database: catalog, writer helpers, recipe choices, timeline and captions."""

from __future__ import annotations

import uuid

import pytest

from studio.config import get_settings
from studio.faceless.catalog import CaptionLook, get_catalog
from studio.faceless.writer import (
    DESCRIPTION,
    PLAN_SYSTEM,
    _mock_plan,
    _mock_script,
    sentences,
    split_narration,
    tidy_narration,
    with_sources,
)
from studio.llm import pricing
from studio.llm.client import input_ceiling
from studio.media.assemble import TAIL_S, frame_size, ken_burns, timeline
from studio.media.captions import ass_color, cues, fit_words, place_words, to_ass, to_srt
from studio.media.speech import estimate_words
from studio.pipelines.recipes.common import (
    clip_params,
    film_at,
    fit_duration,
    mode_with_op,
    shown,
    start_frame_mode,
    timed_by,
)
from studio.pipelines.recipes.faceless import (
    FacelessInput,
    FacelessRecipe,
    clip_key,
    still_key,
    visual_prompt,
)
from studio.pipelines.recipes.music_video import MusicVideoRecipe
from studio.pipelines.recipes.vlog import VlogRecipe
from studio.registry.loader import load_registry
from studio.registry.validate import MediaRef, normalize
from studio.registry.virtual import resolve

REG = load_registry(get_settings().resolve_registry_dir())


def test_catalog_themes_styles_and_real_voices():
    cat = get_catalog()
    assert [t.id for t in cat.themes] == ["education", "history", "kids", "storytelling", "creature-documentary"]
    assert len(cat.styles) == 13 and cat.style("wildlife-documentary") is not None
    assert cat.theme("creature-documentary").voice_id == "BNgbHR0DNeZixGQVzloa"  # David, deep British narrator
    voices = set(REG.model("eleven-v4").param("voice_id").options)
    assert all(t.voice_id in voices for t in cat.themes)


def test_writer_helpers():
    assert tidy_narration("# Title\n- **Once** upon a time [music swells]\n\n\n\nThe end.") == \
        "Title\nOnce upon a time\n\nThe end."
    assert sentences("One. Two!  Three?") == ["One.", "Two!", "Three?"]
    text = " ".join(f"Sentence number {i} is here." for i in range(20))
    blocks = split_narration(text, 6.0)
    assert " ".join(blocks) == text and all(len(b) < 6 * 14.5 * 1.5 for b in blocks)
    script = _mock_script("A topic", 150)
    assert 140 <= len(script.narration.split()) <= 150  # close to its words, never over
    plan = _mock_plan(script.narration, "motion")
    assert " ".join(b.narration for b in plan.blocks) == " ".join(script.narration.split())
    assert all(b.motion for b in plan.blocks)


def test_fit_duration_picks_the_shortest_covering_value():
    veo = REG.model("veo-3.1")
    assert fit_duration(veo, "i2v", 5.1) == 6 and fit_duration(veo, "i2v", 30) == 8
    music = REG.model("eleven-music")
    assert fit_duration(music, "music", 42.3) == 45 and fit_duration(music, "music", 3) == 10
    assert fit_duration(REG.model("nano-banana-3"), "t2i", 5) is None
    assert mode_with_op(REG.model("eleven-v4"), "tts").id == "tts"


def test_clips_are_filmed_at_the_size_asked_for():
    def shot(model: str, size: str | None, seconds: float = 6, **base) -> tuple:
        spec = REG.models[model]
        p = clip_params(spec, "9:16", seconds, base, size)
        run = resolve(REG, spec, start_frame_mode(spec).id, p, None)
        normalize(run.spec, run.mode, "A cat", run.params, [MediaRef("start_image", "a", "image")])
        return p.get("resolution") or p.get("quality"), p["duration"]

    assert shot("kling-4.0", None) == (None, 6) and shot("kling-4.0", "1080p") == ("1080p", 6)
    # the smallest that's as big, or the model's biggest; when that's its own size, the take it makes unasked
    assert shot("minimax-h3", "1080p") == ("2k", 6) and shot("seedance-2.6-flash", "4k") == ("1080p", 6)
    assert shot("kling-4.0", "2160p") == shot("kling-4.0", "8K") == ("4k", 6)
    assert shot("kling-4.0", "720p") == shot("kling-4-flash", "1080p") == shot("wan-2.2-14b-fast", "1080p") == (None, 6)
    # Veo films 1080p at 8 s only, also in Cinema Studio; LTX for up to 10 s, so a longer take keeps its own size
    assert shot("veo-3.1", "1080p", 5) == ("1080p", 8) and shot("veo-3.1", "720p", 5) == (None, 6)
    assert shot("cinema-studio", "1080p", 5, engine="veo") == ("1080p", 8)
    assert shot("cinema-studio", "1080p", 9.2, engine="veo") == (None, 10)
    assert shot("ltx-2.5", "1080p", 9.2) == ("1080p", 10) and shot("ltx-2.5", "1080p", 12) == (None, 12)
    assert shot("happy-wan", "4k") == ("1080p", 6)  # its 4K takes another tier: the next size down
    # a talking model whose quality sets the size
    assert film_at(REG.models["kling-avatar-2"], "avatar", {}, "1080p") == {"tier": "pro"}


def test_a_run_is_priced_and_filmed_at_the_size_it_asks_for():
    voice, still = {"asset_id": "v", "duration_ms": 5000}, {"asset_id": "s"}
    shots = [{"line": "Hi.", "visual": "v", "on_camera": True}, {"line": "Bye.", "visual": "v", "on_camera": False}]
    runs = [
        (FacelessRecipe(), {"script": "Bees dance.", "format": "motion", "video_model": "kling-4.0", "review_script": False},
         {"plan": {"blocks": [{"narration": "Bees dance.", "visual": "v"}]}, "still[b01]": still, "voice[b01]": voice}),
        (VlogRecipe(), {"character_image": uuid.uuid4(), "idea": "x", "review_script": False},
         {"script": {"title": "t", "shots": shots}, **{f"frame[s0{i}]": still for i in (1, 2)},
          **{f"voice[s0{i}]": voice for i in (1, 2)}}),
        (MusicVideoRecipe(), {"song": uuid.uuid4()},
         {"transcribe": {"asset_id": "t"}, "shots": {"shots": [{"start": 0, "end": 6, "text": ""}], "seconds": [6.0]},
          "plan": {"world": "w", "shots": [{"visual": "v", "motion": "m"}]}, "frame[s01]": still}),
    ]
    for recipe, asked, settled in runs:
        for size, tier in (("720p", "standard"), ("1080P", "pro")):  # a model of yours may write it in capitals
            inp = recipe.Input(**asked, footage=size)
            priced = [j.params for j in recipe.jobs(inp, REG) if REG.models[j.model_id].output_type == "video"]
            filmed = [s.input["params"] for s in recipe.plan(inp, settled, REG) if s.key.startswith(("clip[", "lip["))]
            assert priced and len(filmed) == (2 if recipe.id == "vlog" else 1)
            assert all(p.get("resolution", "720p") == size.lower() or p.get("tier") == tier for p in (*priced, *filmed)), (recipe.id, size)


def test_every_recipe_that_films_its_pictures_stops_at_them_when_asked():
    """Each picture (and line) done: it asks about those very pictures, and films, voices over or scores nothing until
    it's answered. A run made before the setting isn't stopped."""
    voice, still = {"asset_id": "v", "duration_ms": 5000}, {"asset_id": "s"}
    shots = [{"line": "Hi.", "visual": "v", "on_camera": True}, {"line": "Bye.", "visual": "v", "on_camera": False}]
    runs = [
        (FacelessRecipe(), {"script": "Bees dance.", "format": "motion", "review_script": False, "open_seconds": 3},
         {"plan": {"blocks": [{"narration": "Bees dance.", "visual": "v"}], "opening": {"narration": "", "visual": "o"}},
          "still[b00]": still, "still[b01]": still, "voice[b01]": voice}, {"clip[b00]", "clip[b01]"}),
        (VlogRecipe(), {"character_image": uuid.uuid4(), "idea": "x", "review_script": False},
         {"script": {"title": "t", "shots": shots}, **{f"frame[s0{i}]": still for i in (1, 2)},
          **{f"voice[s0{i}]": voice for i in (1, 2)}}, {"lip[s01]", "clip[s02]"}),
        (MusicVideoRecipe(), {"song": uuid.uuid4()},
         {"transcribe": {"asset_id": "t"}, "shots": {"shots": [{"start": 0, "end": 6, "text": ""}], "seconds": [6.0]},
          "plan": {"world": "w", "shots": [{"visual": "v", "motion": "m"}]}, "frame[s01]": still}, {"clip[s01]"}),
    ]
    for recipe, asked, settled, filmed in runs:
        def plan(settled, recipe=recipe, asked=asked, **more):
            return {s.key: s for s in recipe.plan(recipe.Input(**asked, **more), settled, REG)}

        paid = filmed | ({"music"} if recipe.id != "music_video" else set())
        before = plan(settled)
        assert paid <= set(before) and "pictures" not in before
        stopped = plan(settled, review_pictures=True)
        assert not paid & set(stopped) and stopped["pictures"].input["pictures"] == ["s"] * len(filmed)
        last = next(k for k in reversed(settled) if settled[k] is still)
        assert "pictures" not in plan({k: v for k, v in settled.items() if k != last}, review_pictures=True)
        redrawn = plan({**settled, last: {"asset_id": "again"}}, review_pictures=True)["pictures"]
        assert redrawn.digest() != stopped["pictures"].digest()  # a picture drawn again is asked about again
        going = plan({**settled, "pictures": {"choice": "approve"}}, review_pictures=True)
        assert paid <= set(going) and all("pictures" in going[k].depends_on for k in filmed)
        assert [going[k].input for k in filmed] == [before[k].input for k in filmed]
        assert all("pictures" in going[k].soft for k in filmed)  # asked again about one, the other clips stay
        said = plan({**settled, last: {**still, "prompt": "Two bees dance"}})[f"clip{last[last.index('['):]}"]
        assert said.input["prompt"].startswith("Two bees dance.")  # a picture made again with other words


def test_what_a_picture_shows_and_when_a_longer_line_needs_another_clip():
    planned = visual_prompt("A bee dances.", [], "A sunny hive", "Bright 3D")
    assert shown({}, planned, "A bee dances.") == "A bee dances."
    assert shown({"prompt": planned.replace("A bee dances", "Two bees dance")}, planned, "A bee dances.") == "Two bees dance"
    assert shown({"prompt": "Something else"}, planned, "A bee dances.") == "Something else"
    clip = {"duration_ms": 4000}
    assert timed_by(clip, 6, 1.5, "voice[b01]") == ("voice[b01]",)  # slowed to the line, it still covers it
    assert timed_by(clip, 6.1, 1.5, "voice[b01]") == timed_by(None, 6, 1.5, "voice[b01]") == ()


def test_failed_clip_falls_back_to_its_still():
    r = FacelessRecipe()
    inp = FacelessInput(topic="x", format="motion")
    still = {"asset_id": "s1", "asset_ids": ["s1"]}
    assert r._visual(inp, {still_key(1): still}, 1) is None  # the clip hasn't settled yet
    assert r._visual(inp, {still_key(1): still, clip_key(1): {"failed": "moderation"}}, 1) == "s1"
    assert r._visual(inp, {still_key(1): still, clip_key(1): {"asset_id": "c1"}}, 1) == "c1"
    assert r._visual(FacelessInput(topic="x"), {still_key(1): still}, 1) == "s1"


def test_visual_prompt_carries_recurring_looks_and_the_style():
    roster = [{"name": "Ada", "look": "a girl in a yellow raincoat"}, {"name": "the mill", "look": "a stone mill"}]
    p = visual_prompt("Wide shot of Ada running.", roster, "A wet northern town", "watercolor illustration")
    assert p == ("Wide shot of Ada running. Ada: a girl in a yellow raincoat. A wet northern town. "
                 "watercolor illustration. no text, letters or logos in the image.")
    assert "raincoat" not in visual_prompt("A canoe crosses a lake in Canada.", roster, "", "")  # not Ada
    assert "raincoat" in visual_prompt("ADA's boots in the mud.", roster, "", "")


def test_validation_names_what_is_wrong():
    r = FacelessRecipe()
    errors = r.validate(FacelessInput(topic="", theme="sci-fi", image_model="eleven-v4", format="motion",
                                      video_model="nano-banana-3"), REG)
    assert "unknown theme 'sci-fi'" in errors and "give a topic or a link, or paste a script" in errors
    assert "Eleven v4 can't make images from text" in errors and "Nano Banana 3 can't animate a still" in errors


def test_timeline_frame_sizes_and_ken_burns():
    tl = timeline([2.0, 3.0])
    assert tl.starts == [0.0, 2.35] and tl.total == pytest.approx(2.35 + 3.0 + TAIL_S)
    assert frame_size("9:16", "720p") == (720, 1280) and frame_size("16:9") == (1920, 1080)
    assert "zoompan=z='1+0.12*on/47'" in ken_burns("in", 48, 1280, 720, 24)


def test_captions_srt_and_ass():
    words = place_words([estimate_words("Hello there, old friend."), fit_words("Goodbye now.", 2.0)], [0.0, 3.0])
    assert words[-1]["end"] == pytest.approx(5.0, abs=0.01)
    items = cues(words, max_chars=20)
    assert [c.text for c in items] == ["Hello there, old\nfriend.", "Goodbye now."]
    srt = to_srt(items)
    assert srt.startswith("1\n00:00:00,000 --> ") and "\n2\n00:00:03,000 --> " in srt
    look = CaptionLook(highlight="#FF0000", uppercase=True)
    ass = to_ass(items, look, 1280, 720)
    assert "PlayResX: 1280" in ass and ass_color("#FF0000") == "&H000000FF"
    assert ass.count("Dialogue:") == len(words)  # one event per spoken word, that word highlighted
    assert r"{\1c&H000000FF}HELLO{\r} THERE," in ass
    # the sides and foot of a tall video lie under the phone apps' own title and buttons
    def margins(look, *size) -> list[str]:
        return next(x for x in to_ass(items, look, *size).splitlines() if x.startswith("Style: ")).split(",")[-4:-1]

    assert margins(look, 1920, 1080) == ["80", "80", "140"] and margins(look, 1080, 1920) == ["108", "108", "672"]
    assert margins(look.model_copy(update={"position": "top"}), 1080, 1920) == ["108", "108", "269"]
    assert "WrapStyle: 0" in to_ass(items, look, 1080, 1920) and "WrapStyle: 2" in ass  # only a tall one breaks lines

    # the label stays up from start to end, clear of the captions and of the phone apps' own parts
    def label(look) -> list[str]:
        made = to_ass([], look, 1080, 1920, "Imagined {b1}· AI-generated").splitlines()
        assert made[-1].startswith("Dialogue: 0,0:00:00.00,9:59:59.00,Label,") and made[-1].endswith(",,Imagined b1· AI-generated")
        return next(x for x in made if x.startswith("Style: Label")).split(",")[-5:-1]

    assert label(look) == ["7", "108", "108", "269"]  # top left
    assert label(look.model_copy(update={"position": "top"})) == ["1", "108", "108", "672"]  # bottom left
    assert "Label,,0,0,0,," not in ass


def test_posting_texts_are_held_to_what_the_sites_take():
    from studio.faceless.writer import Post, fit_post

    post = fit_post(Post(titles=["  ", "The <last> lamp " + "burns " * 30, "b", "c", "d"], description="x" * 6000,
                         caption="She lit it.", hashtags=["#folk lore", "folklore", "##Lamp!", "#", "a", "b", "c", "d"]))
    assert len(post.titles) == 3 and post.titles[0].startswith("The last lamp") and len(post.titles[0]) <= 100
    assert len(post.description) == 4800 and post.caption == "She lit it."
    assert post.hashtags == ["#folklore", "#Lamp", "#a", "#b", "#c"]
    assert fit_post(Post(titles=[], description="", caption="", hashtags=[]), "The last lamp").titles == ["The last lamp"]


def test_a_description_lists_as_many_sources_as_fit():
    sources = [{"title": f"<b>{n}</b>", "url": f"https://example.com/{'x' * 230}/{n}"} for n in range(40)]
    said = with_sources("What happens.", sources)
    assert said.startswith("What happens.\n\nSources:\nb0/b: https://example.com/") and len(said) <= DESCRIPTION
    assert said.endswith(f"/{said.count('https://') - 1}")
    assert with_sources("What happens.", []) == "What happens." and with_sources("x" * 4795, sources) == "x" * 4795


def test_sam_points_become_pixels_and_need_a_size():
    from studio.providers.transforms.segment import sam_points
    from studio.registry.validate import MediaRef, normalize

    spec = REG.model("sam-3-image")
    image = MediaRef("input_image", "i", "image", width=1001, height=501)
    req = normalize(spec, "segment", "", {"points": [[0.5, 0.5, 1], [1.0, 0.0, 0]]}, [image])
    out = sam_points(spec=spec, route=spec.routes[0], req=req, payload={"point_prompts": req.params["points"]})
    assert out == {"point_prompts": [{"x": 500, "y": 250, "label": 1}, {"x": 1000, "y": 0, "label": 0}], "prompt": ""}
    req.media[0].width = None
    with pytest.raises(ValueError, match="size is unknown"):
        sam_points(spec=spec, route=spec.routes[0], req=req, payload={"point_prompts": [[0.5, 0.5, 1]]})


def test_planned_narration_is_cut_from_the_approved_script():
    from studio.faceless.writer import narration_from_script

    script = "The keeper climbed the stairs. She lit the lamp—one last time! Then she went home."
    # case and punctuation drift is fine: the script's own text is used
    assert narration_from_script(script, ["the keeper climbed the stairs", "She lit the lamp, one last time.",
                                          "then she went home"]) == [
        "The keeper climbed the stairs.", "She lit the lamp—one last time!", "Then she went home."]
    # reworded, reordered, duplicated or dropped words are not
    assert narration_from_script(script, ["The keeper walked up the stairs.", "She lit the lamp one last time!",
                                          "Then she went home."]) is None
    assert narration_from_script(script, ["She lit the lamp one last time!", "The keeper climbed the stairs.",
                                          "Then she went home."]) is None
    assert narration_from_script(script, [script, "Then she went home."]) is None
    assert narration_from_script(script, ["The keeper climbed the stairs."]) is None
    assert narration_from_script(script, [script, "..."]) is None


def test_tracking_starts_from_the_clicks_on_the_clip_frame():
    # fal's SAM 3 tracker refuses a mask on its own: it needs a prompt too, so the clicks that made it go along
    from studio.providers.transforms.segment import sam_points
    from studio.registry.mapping import build_payload
    from studio.registry.validate import MediaRef, normalize

    spec = REG.model("sam-3-video")
    clip = MediaRef("input_video", "v", "video", width=855, height=481)
    mask = MediaRef("mask", "m", "mask", width=855, height=481)
    req = normalize(spec, "track", "", {"points": [[0.5, 0.5, 1]], "frame_index": 12}, [clip, mask])
    route = spec.routes[0]
    _, payload, _ = build_payload(spec, route, req, {"input_video": "https://x.test/v.mp4", "mask": "https://x.test/m.png"})
    assert payload["point_prompts"] == [{"x": 427, "y": 240, "label": 1, "frame_index": 12}]
    assert payload["frame_index"] == 12
    assert payload["mask_url"] == "https://x.test/m.png" and payload["apply_mask"] is False
    out = sam_points(spec=spec, route=route, req=req, payload={"point_prompts": [[0.0, 1.0, 0]]})
    assert out["point_prompts"] == [{"x": 0, "y": 480, "label": 0, "frame_index": 0}]


def test_a_retry_asks_for_room_for_the_longest_claude_step():
    for model in pricing.RATES:  # a dearer model needs more room than Opus, or the retry fails at the same step
        needs = pricing.ceiling(model, input_tokens=input_ceiling(PLAN_SYSTEM, "x" * 21_000), max_tokens=16_000)
        assert needs <= pricing.longest_cost(model) <= needs * 2
