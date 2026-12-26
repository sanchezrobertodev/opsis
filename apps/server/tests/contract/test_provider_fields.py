"""Provider payload contracts, verified 2026-10-06 against each provider's published schema.

Sources: fal per-endpoint OpenAPI (https://fal.ai/api/openapi/queue/openapi.json?endpoint_id=...),
Replicate model schema (bytedance/seedance-2.6), Runway OpenAPI (version 2024-11-06).
If a provider changes a field, update the registry YAML and the expectation here together.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from studio.config import get_settings
from studio.registry.loader import load_registry
from studio.registry.mapping import build_payload
from studio.registry.validate import MediaRef, normalize

REG = load_registry(get_settings().resolve_registry_dir())
IMG = "https://example.test/a.png"


def payload(model_id: str, route_id: str, mode: str, params: dict | None = None, media: dict | None = None,
            prompt: str = "a test shot", negative: str | None = None):
    spec = REG.model(model_id)
    refs = [MediaRef(role=r, asset_id=f"{r}-{i}", width=1280, height=720,
                     kind="video" if "video" in r or r == "draft" else "audio" if "audio" in r else "image")
            for r, n in (media or {}).items() for i in range(n)]
    req = normalize(spec, mode, prompt, params or {}, refs, negative)
    staged = {}
    for m in req.media:
        staged.setdefault(m.role, []).append(IMG)
    return build_payload(spec, spec.route(route_id), req, staged)


def test_veo_fal_first_last_frame_uses_frame_url_fields():
    endpoint, p, _ = payload("veo-3.1", "veo-3.1@fal", "flf2v", {"duration": 8},
                             {"start_image": 1, "end_image": 1})
    assert endpoint == "fal-ai/veo3.1/first-last-frame-to-video"
    assert p["first_frame_url"] == IMG and p["last_frame_url"] == IMG and "image_url" not in p
    assert p["duration"] == "8s"


def test_veo_fal_reference_has_no_seed_or_negative_and_is_8s():
    endpoint, p, _ = payload("veo-3.1", "veo-3.1@fal", "reference", {"duration": 8}, {"image_references": 2},
                             negative="blurry")
    assert endpoint == "fal-ai/veo3.1/reference-to-video"
    assert p["image_urls"] == [IMG, IMG]
    assert p["duration"] == "8s" and "seed" not in p and "negative_prompt" not in p


def test_veo_fal_image_to_video():
    _, p, _ = payload("veo-3.1", "veo-3.1@fal", "i2v", {"duration": 4}, {"start_image": 1})
    assert p["image_url"] == IMG and p["duration"] == "4s" and isinstance(p["seed"], int)


def test_veo_on_runway_names_its_size_and_sends_both_frames():
    endpoint, p, _ = payload("veo-3.1", "veo-3.1@runway", "t2v",
                             {"duration": 8, "resolution": "1080p", "aspect_ratio": "9:16", "generate_audio": False},
                             negative="blur")
    assert endpoint == "text_to_video" and p["model"] == "veo3.1" and p["ratio"] == "1080:1920"
    assert p["promptText"] == "a test shot" and p["negativePrompt"] == "blur" and p["audio"] is False
    assert p["duration"] == 8 and isinstance(p["seed"], int) and not {"resolution", "aspect_ratio"} & p.keys()
    endpoint, p, _ = payload("veo-3.1", "veo-3.1@runway", "flf2v", {"duration": 4},
                             {"start_image": 1, "end_image": 1})
    assert endpoint == "image_to_video" and p["ratio"] == "1280:720"
    assert p["promptImage"] == [{"uri": IMG, "position": "first"}, {"uri": IMG, "position": "last"}]


def test_veo_routes_around_runway_for_4k_and_long_prompts_and_prices_silent_4k():
    from studio.registry.pricing import estimate
    from studio.registry.routing import RoutingEnv, candidates

    spec = REG.model("veo-3.1")
    env = RoutingEnv(provider_mode="live", live_allowlist=set(), has_key=lambda _p: True, has_adapter=lambda _a: True)

    def runway(prompt: str, **params):
        req = normalize(spec, "t2v", prompt, {"duration": 8, **params}, [])
        return next(c for c in candidates(REG, spec, req, env) if c.route.id == "veo-3.1@runway")

    assert runway("x" * 1000).eligible and runway("short", resolution="1080p").eligible
    assert "at most 1000 characters (1001 given)" in runway("x" * 1001).reason
    assert runway("🎬" * 500).eligible and not runway("🎬" * 501).eligible  # an emoji is two UTF-16 units
    assert "resolution=4k not offered" in runway("short", resolution="4k").reason
    fal = spec.route("veo-3.1@fal").pricing
    silent_4k = normalize(spec, "t2v", "x", {"duration": 8, "resolution": "4k", "generate_audio": False}, [])
    assert float(estimate(fal, silent_4k.params, "x").usd) == pytest.approx(3.20)  # $0.40/s, not 4K's $0.60


def test_veo_reference_mode_requires_8_seconds():
    with pytest.raises(Exception, match="8-second"):
        payload("veo-3.1", "veo-3.1@fal", "reference", {"duration": 4}, {"image_references": 1})


def test_kling_fal_uses_start_and_end_image_url():
    endpoint, p, _ = payload("kling-4.0", "kling-4.0@fal", "i2v", {"duration": 5}, {"start_image": 1, "end_image": 1})
    assert endpoint == "kling/v4/image-to-video"
    assert p["start_image_url"] == IMG and p["end_image_url"] == IMG
    assert p["duration"] == 5 and p["resolution"] == "720p" and "seed" not in p


def test_seedance_fal_fields_and_seed_only_on_reference():
    _, p, _ = payload("seedance-2.6", "seedance-2.6@fal", "i2v", {"duration": 4}, {"start_image": 1, "end_image": 1})
    assert p["image_url"] == IMG and p["end_image_url"] == IMG and p["duration"] == "4" and "seed" not in p
    _, p, _ = payload("seedance-2.6", "seedance-2.6@fal", "omni_reference", {"duration": 4},
                      {"image_references": 2, "video_references": 1})
    assert p["image_urls"] == [IMG, IMG] and p["video_urls"] == [IMG] and p["task"] == "reference"
    assert "seed" in p


def test_seedance_replicate_frames_need_adaptive_aspect():
    endpoint, p, _ = payload("seedance-2.6", "seedance-2.6@replicate", "i2v", {"duration": 4},
                             {"start_image": 1, "end_image": 1})
    assert endpoint == "bytedance/seedance-2.6"
    assert p["image"] == IMG and p["last_frame_image"] == IMG and p["aspect_ratio"] == "adaptive"
    assert p["duration"] == 4  # Replicate takes an integer


def test_seedream_sizes_stay_inside_their_price_tier():
    most = {"1.5k": 2_601_123, "2k": 4_624_220, "4k": 8_294_400}
    for resolution, pixels in most.items():
        for aspect in ("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3"):
            _, p, _ = payload("seedream-5.5", "seedream-5.5@fal", "t2i", {"resolution": resolution, "aspect_ratio": aspect})
            w, h = p["image_size"]["width"], p["image_size"]["height"]
            aw, ah = (int(x) for x in aspect.split(":"))
            assert w % 16 == h % 16 == 0 and 0.85 * pixels < w * h <= pixels and abs(w / h - aw / ah) < 0.02
            assert not [k for k in p if k.startswith("_")]
    assert price("seedream-5.5", "seedream-5.5@fal", "edit", {"resolution": "2k", "num_images": 2},
                 [MediaRef("image_references", "a", "image")] * 2) == pytest.approx(2 * 0.0525 + 4 * 0.012)


def test_nano_banana_fal_resolution_is_uppercase():
    _, p, _ = payload("nano-banana-3", "nano-banana-3@fal", "t2i", {"resolution": "2k"})
    assert p["resolution"] == "2K"


def test_a_changed_frame_is_sent_with_its_time():
    given = {"input_video": 1, "edit_frame": 1}
    _, p, _ = payload("ltx-2.5-shot-edit", "ltx-2.5-shot-edit@fal", "from_frame", {"frame_at": 1.5}, given)
    assert p["keyframes"] == [{"image_url": IMG, "time": 1.5}] and not {"_frame", "_frame_at"} & p.keys()
    _, p, _ = payload("runway-aleph-2", "runway-aleph-2@runway", "from_frame", {"frame_at": 1.5}, given, prompt="")
    assert p["keyframes"] == [{"uri": IMG, "seconds": 1.5}] and not {"_frame", "_frame_at"} & p.keys()
    _, p, _ = payload("runway-aleph-2", "runway-aleph-2@runway", "edit", {}, {"input_video": 1})
    assert not {"keyframes", "_frame_at"} & p.keys()


def test_sound_is_made_for_the_whole_clip():
    spec = REG.model("mirelo-sfx-2.1")
    clip = MediaRef(role="input_video", asset_id="v", kind="video", width=1280, height=720, duration_ms=7400)
    req = normalize(spec, "add_sound", "", {}, [clip], None)
    _, p, _ = build_payload(spec, spec.route("mirelo-sfx-2.1@fal"), req, {"input_video": [IMG]})
    assert p["duration"] == 7.4 and p["preserve_speech"] is True and p["num_samples"] == 1
    assert price("mirelo-sfx-2.1", "mirelo-sfx-2.1@fal", "add_sound", {}, [clip]) == pytest.approx(8 * 0.02)


def test_runway_gen45_payload():
    endpoint, p, _ = payload("runway-gen-4.5", "runway-gen-4.5@runway", "i2v", {"duration": 6, "aspect_ratio": "9:16"},
                             {"start_image": 1})
    assert endpoint == "image_to_video"
    assert p == {"promptText": "a test shot", "promptImage": IMG, "model": "gen4.5", "duration": 6,
                 "ratio": "720:1280", "seed": p["seed"]}


def test_runway_aleph2_payload_and_input_length_pricing():
    from studio.registry.pricing import estimate

    endpoint, p, _ = payload("runway-aleph-2", "runway-aleph-2@runway", "edit", {}, {"input_video": 1})
    assert endpoint == "video_to_video" and p["model"] == "aleph2" and p["videoUri"] == IMG
    route = REG.model("runway-aleph-2").route("runway-aleph-2@runway")
    clip = [MediaRef("input_video", "v", "video", duration_ms=10_000)]
    assert float(estimate(route.pricing, {}, "x", clip).usd) == pytest.approx(2.80)
    assert float(estimate(route.pricing, {}, "x", [MediaRef("input_video", "v", "video", duration_ms=500)]).usd) == pytest.approx(0.56)


# ---------------------------------------------------------------- P3: edit, finishing, motion transfer


def price(model_id: str, route_id: str, mode: str, params: dict, media: list) -> float:
    from studio.registry.pricing import estimate

    spec = REG.model(model_id)
    req = normalize(spec, mode, "x", params, media)
    return float(estimate(spec.route(route_id).pricing, req.params, "x", req.media, mode).usd)


def clip(role="input_video", seconds=10.0, fps=None):
    return MediaRef(role, f"{role}-0", "video", width=1280, height=720, duration_ms=int(seconds * 1000), fps=fps)


def test_a_layout_render_takes_its_look_from_a_picture_and_is_priced_by_the_clips_short_side():
    ltx = ("ltx-2.5-layout-to-render", "ltx-2.5-layout-to-render@fal", "render_to_real")
    endpoint, p, _ = payload(*ltx, {}, {"input_video": 1, "start_image": 1})
    assert endpoint == "lightricks/ltx-2.5/layout-to-render"
    assert p == {"prompt": "a test shot", "video_url": IMG, "reference_image_url": IMG}
    look = MediaRef("start_image", "look", "image", width=1280, height=720)
    square = MediaRef("input_video", "square", "video", width=1024, height=1024, duration_ms=10_000)
    assert price(*ltx, {}, [clip(), look]) == pytest.approx(10 * 0.15)
    assert price(*ltx, {}, [square, look]) == pytest.approx(10 * 0.20)


def test_meshy_remeshes_so_a_character_can_be_rigged():
    endpoint, p, _ = payload("meshy-7.5", "meshy-7.5@fal", "image_to_3d", {"enable_rigging": True}, {"input_image": 1})
    assert endpoint == "meshy/v7.5/image-to-3d"
    assert p["should_remesh"] is True and p["enable_rigging"] is True and p["texture_resolution"] == "2k"


def test_kling_4_edits_and_references_bill_the_clip_as_well():
    endpoint, p, _ = payload("kling-4.0", "kling-4.0@fal", "edit", {}, {"input_video": 1, "image_references": 2})
    assert endpoint == "kling/v4/video-to-video/edit"
    assert p == {"prompt": "a test shot", "video_url": IMG, "image_urls": [IMG, IMG], "keep_audio": True,
                 "resolution": "720p"}
    args, flash = ("kling-4.0", "kling-4.0@fal"), ("kling-4-flash", "kling-4-flash@fal")
    assert price(*args, "edit", {}, [clip()]) == pytest.approx(20 * 0.094)  # the clip and as much output
    assert price(*flash, "edit", {}, [clip()]) == pytest.approx(20 * 0.063)
    # a reference clip counts as at least as long as the output; pictures alone don't change the price
    assert price(*args, "reference", {"duration": 5}, [clip("video_references", 3)]) == pytest.approx(10 * 0.094)
    assert price(*args, "reference", {"duration": 5}, [clip("video_references", 8)]) == pytest.approx(13 * 0.094)
    assert price(*args, "reference", {"duration": 5, "resolution": "4k"},
                 [MediaRef("image_references", "a", "image")]) == pytest.approx(5 * 0.549)


def test_happy_wan_tier_picks_the_route_and_4k_needs_prime():
    from studio.registry.routing import RoutingEnv, candidates

    spec = REG.model("happy-wan")
    env = RoutingEnv(provider_mode="live", live_allowlist=set(), has_key=lambda _p: True, has_adapter=lambda _a: True)
    for tier, route in (("standard", "happy-wan@fal"), ("prime", "happy-wan-prime@fal")):
        found = candidates(REG, spec, normalize(spec, "t2v", "x", {"tier": tier}, []), env)
        assert [c.route.id for c in found if c.eligible] == [route]
    with pytest.raises(Exception, match="4K on Prime only"):
        normalize(spec, "t2v", "x", {"resolution": "4k"}, [])
    endpoint, p, _ = payload("happy-wan", "happy-wan-prime@fal", "extend", {"tier": "prime", "duration": 5}, {"input_video": 1})
    assert endpoint == "alibaba/happy-wan/prime/extend-video"
    assert p == {"prompt": "a test shot", "video_url": IMG, "duration": 5, "resolution": "720p", "audio": True}
    # clips given bill too: at the output's rate on standard, at their own on Prime
    assert price("happy-wan", "happy-wan@fal", "video_edit", {}, [clip()]) == pytest.approx(20 * 0.10)
    assert price("happy-wan", "happy-wan-prime@fal", "extend", {"tier": "prime", "duration": 5, "resolution": "4k"},
                 [clip()]) == pytest.approx(5 * 0.51 + 10 * 0.31)  # fal's own example: $5.65


def test_kling_motion_control_caps_billing_by_orientation():
    endpoint, p, _ = payload("kling-3.0-motion-control", "kling-3.0-motion-control@fal", "transfer",
                             {"character_orientation": "image"}, {"character_image": 1, "driving_video": 1})
    assert endpoint == "fal-ai/kling-video/v3/standard/motion-control"
    assert p["image_url"] == IMG and p["video_url"] == IMG and p["character_orientation"] == "image" and "tier" not in p
    long_clip = [MediaRef("character_image", "c", "image"), clip("driving_video", 20)]
    args = ("kling-3.0-motion-control", "kling-3.0-motion-control@fal", "transfer")
    assert price(*args, {"character_orientation": "image"}, long_clip) == pytest.approx(10 * 0.126)
    assert price(*args, {"character_orientation": "video"}, long_clip) == pytest.approx(20 * 0.126)
    # Kling 2.6 on RunPod bills per started 3 s of the driving clip only
    old = [MediaRef("character_image", "c", "image"), clip("driving_video", 7)]
    assert price("kling-2.6-motion-control", "kling-2.6-motion-control@runpod", "transfer", {}, old) == pytest.approx(0.63)


def test_luma_modify_and_reframe():
    _, p, _ = payload("luma-ray-3.2", "luma-ray-3.2@fal", "modify", {"duration": 10, "edit_strength": "reimagine_2"},
                      {"input_video": 1})
    assert p["duration"] == "10s" and p["edit_strength"] == "reimagine_2" and p["video_url"] == IMG
    endpoint, p, _ = payload("luma-ray-3.2", "luma-ray-3.2@fal", "reframe", {"aspect_ratio": "9:16"}, {"input_video": 1})
    assert endpoint == "luma/agent/ray/v3.2/reframe" and p["aspect_ratio"] == "9:16" and "duration" not in p
    args = ("luma-ray-3.2", "luma-ray-3.2@fal")
    assert price(*args, "modify", {"resolution": "720p", "duration": 10}, [clip()]) == pytest.approx(2.16)
    assert price(*args, "reframe", {"resolution": "540p"}, [clip(seconds=7.2)]) == pytest.approx(8 * 0.06)


def test_seedance_edit_and_extend_are_tasks_with_a_video_list():
    _, p, _ = payload("seedance-2.6", "seedance-2.6@fal", "video_edit", {}, {"input_video": 1, "image_references": 1})
    assert p["task"] == "editing" and p["video_urls"] == [IMG] and p["image_urls"] == [IMG]
    assert p["duration"] == "auto" and p["aspect_ratio"] == "auto"
    _, p, _ = payload("seedance-2.6", "seedance-2.6@fal", "extend", {"duration": 6}, {"input_video": 1})
    assert p["task"] == "extension" and p["video_urls"] == [IMG] and p["duration"] == "6"
    args = ("seedance-2.6", "seedance-2.6@fal")
    assert price(*args, "video_edit", {"resolution": "720p"}, [clip()]) == pytest.approx(20 * 0.3024)
    assert price(*args, "extend", {"resolution": "720p", "duration": 5}, [clip()]) == pytest.approx(15 * 0.3024)
    assert price(*args, "t2v", {"resolution": "720p", "duration": 5}, []) == pytest.approx(5 * 0.50544)
    assert price(*args, "t2v", {"resolution": "4k", "duration": 5}, []) == pytest.approx(5 * 2.02176)


def test_flux_3_edit_and_extend():
    endpoint, p, _ = payload("flux-3-video", "flux-3-video@fal", "extend", {"duration": 8}, {"input_video": 1})
    assert endpoint == "blackforestlabs/flux-3/extend-video" and p["duration"] == "8" and p["aspect_ratio"] == "auto"
    for seconds, usd in ((12, 0.36), (3, 0.09), (2, 0.09)):  # an edit bills at least 3 s
        assert price("flux-3-video", "flux-3-video@fal", "edit", {}, [clip(seconds=seconds)]) == pytest.approx(usd)


def test_kling_avatar_bills_whole_seconds():
    speech = [MediaRef("character_image", "c", "image"), MediaRef("input_audio", "a", "audio", duration_ms=7200)]
    assert price("kling-avatar-2", "kling-avatar-2@fal", "avatar", {"tier": "standard"}, speech) == pytest.approx(
        8 * 0.0562)


def test_iris360_counts_each_photo():
    endpoint, p, _ = payload("iris360-pro", "iris360-pro@fal", "photos_to_panorama", {"size": 8192}, {"image_references": 2})
    assert endpoint == "speridlabs/iris360-pro" and p["image_urls"] == [IMG, IMG] and p["width"] == 8192
    photos = [MediaRef("image_references", str(n), "image") for n in range(10)]
    # what fal lists for 1 and for 10 photos
    for size, one, ten in (2048, 0.108, 0.534), (3200, 0.252, 0.816), (4096, 0.402, 1.116), (8192, 0.426, 1.14):
        for refs, usd in (photos[:1], one), (photos, ten):
            assert price("iris360-pro", "iris360-pro@fal", "photos_to_panorama", {"size": size}, refs) == pytest.approx(
                usd, abs=0.004)


def test_finishing_models():
    _, p, _ = payload("topaz-video", "topaz-video@fal", "interpolate", {"interp_model": "Aion"}, {"input_video": 1})
    assert p == {"video_url": IMG, "target_fps": 60, "slowdown_factor": 1, "model": "Aion", "H264_output": True}
    _, p, _ = payload("topaz-video", "topaz-video@fal", "upscale_generative", {}, {"input_video": 1})
    assert p["model"] == "Starlight 2.7" and p["upscale_factor"] == 2 and p["H264_output"] is True
    # 10 s at 30 fps -> 60 fps adds 300 frames
    assert price("topaz-video", "topaz-video@fal", "interpolate", {}, [clip(fps=30)]) == pytest.approx(0.20, abs=0.01)
    # a 60 fps clip has twice the frames to upscale
    assert price("topaz-video", "topaz-video@fal", "upscale_generative", {}, [clip(fps=60)]) == pytest.approx(2.4)
    assert price("bytedance-upscaler", "bytedance-upscaler@fal", "upscale", {"target_resolution": "4k", "target_fps": 60},
                 [clip()]) == pytest.approx(10 * 2 * 0.0288)
    _, p, _ = payload("bria-video-background", "bria-video-background@fal", "remove", {}, {"input_video": 1})
    assert p == {"video_url": IMG, "background_color": "Transparent", "preserve_audio": True,
                 "output_container_and_codec": "webm_vp9"}
    _, p, _ = payload("kling-video-to-audio", "kling-video-to-audio@fal", "add_sound", {}, {"input_video": 1},
                      prompt="rain on a tin roof")
    assert p["sound_effect_prompt"] == "rain on a tin roof" and p["background_music_prompt"].startswith("no music")


def test_runway_act_two_wraps_inputs_as_typed_objects():
    endpoint, p, _ = payload("runway-act-two", "runway-act-two@runway", "perform", {},
                             {"character_image": 1, "driving_video": 1})
    assert endpoint == "character_performance" and p["model"] == "act_two"
    assert p["character"] == {"type": "image", "uri": IMG} and p["reference"] == {"type": "video", "uri": IMG}
    assert p["bodyControl"] is True and p["expressionIntensity"] == 3 and p["ratio"] == "1280:720"


def test_kling_4_runway_folds_size_into_ratio_and_lists_frames():
    endpoint, p, _ = payload("kling-4.0", "kling-4.0@runway", "t2v", {"resolution": "1080p", "aspect_ratio": "9:16"})
    assert endpoint == "text_to_video" and p["model"] == "kling_4" and p["ratio"] == "1080:1920"
    assert payload("kling-4.0", "kling-4.0@runway", "t2v", {"aspect_ratio": "auto"})[1]["ratio"] == "auto_720p"
    endpoint, p, _ = payload("kling-4.0", "kling-4.0@runway", "i2v", {"resolution": "1080p"}, {"start_image": 1})
    assert endpoint == "image_to_video" and p["promptImage"] == IMG and p["ratio"] == "auto_1080p"
    _, p, _ = payload("kling-4.0", "kling-4.0@runway", "i2v", {},
                      {"start_image": 1, "middle_images": 2, "end_image": 1})
    assert [f["position"] for f in p["promptImage"]] == ["first", "middle", "middle", "last"]
    assert all(f["uri"] == IMG for f in p["promptImage"]) and not any(k.startswith("_") for k in p)


def test_kling_4_fal_sends_frames_and_shots():
    _, p, _ = payload("kling-4.0", "kling-4.0@fal", "i2v", {"resolution": "1080p"},
                      {"start_image": 1, "middle_images": 1, "end_image": 1})
    assert p["start_image_url"] == IMG and p["middle_image_urls"] == [IMG] and p["end_image_url"] == IMG
    assert p["resolution"] == "1080p" and p["duration"] == 5 and "aspect_ratio" not in p
    shots = [{"prompt": "wide", "duration": 4}, {"prompt": "close", "duration": 3}]
    endpoint, p, _ = payload("kling-4.0", "kling-4.0@fal", "multi_shot", {"shots": shots}, prompt="")
    assert endpoint == "kling/v4/text-to-video"
    assert p["multi_prompt"] == shots and "prompt" not in p
    with pytest.raises(Exception, match="at most 512 characters"):
        payload("kling-4.0", "kling-4.0@fal", "multi_shot", {"shots": [{"prompt": "x" * 513, "duration": 4}, *shots]},
                prompt="")


def test_kling_4_5_makes_drafts_and_finishes_them():
    fal, runway = ("kling-4.5", "kling-4.5@fal"), ("kling-4.5", "kling-4.5@runway")
    draft = {"resolution": "480p", "aspect_ratio": "9:16", "duration": 3}
    assert payload(*runway, "t2v", draft)[:2] == ("text_to_video", {
        "model": "kling_4_5", "promptText": "a test shot", "ratio": "480:854", "duration": 3, "draft": True})
    assert payload(*fal, "t2v", draft)[:2] == ("kling/v4.5-preview/text-to-video", {
        "prompt": "a test shot", "resolution": "480p", "aspect_ratio": "9:16", "duration": 3})
    # in full by default, and frames set the shape
    both = {"start_image": 1, "end_image": 1}
    assert payload(*runway, "i2v", {}, both)[:2] == ("image_to_video", {
        "model": "kling_4_5", "promptText": "a test shot", "ratio": "auto_1080p", "duration": 5,
        "promptImage": [{"uri": IMG, "position": "first"}, {"uri": IMG, "position": "last"}]})
    assert payload(*fal, "i2v", {}, both)[:2] == ("kling/v4.5-preview/image-to-video", {
        "prompt": "a test shot", "resolution": "1080p", "duration": 5, "start_image_url": IMG, "end_image_url": IMG})
    _, p, _ = payload(*fal, "reference", {}, {"image_references": 1})
    assert p["image_urls"] == [IMG] and p["aspect_ratio"] == "16:9"
    # finishing one names the draft and nothing else about the take
    assert payload(*runway, "finish", {}, {"draft": 1})[:2] == ("text_to_video", {"model": "kling_4_5", "draftTaskId": IMG})
    assert payload(*fal, "finish", {}, {"draft": 1})[:2] == ("kling/v4.5-preview/draft-to-video", {"draft_id": IMG})
    for route in (runway, fal):  # Runway bills whole credits: 19.8 for this draft are 20
        assert price(*route, "t2v", {"duration": 5}, []) == pytest.approx(1.23)
        assert price(*route, "t2v", {"duration": 3, "resolution": "480p"}, []) == pytest.approx(0.2, abs=0.003)
        assert price(*route, "finish", {}, [clip("draft", 5.04)]) == pytest.approx(1.23)


def test_only_the_route_that_made_a_draft_finishes_it():
    from datetime import UTC, datetime, timedelta

    from studio.registry.routing import RoutingEnv, candidates
    from studio.registry.validate import RequestError

    spec = REG.model("kling-4.5")
    soon = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    made = {"id": "d-1", "until": soon, "model_id": "kling-4.5", "route_id": "kling-4.5@fal"}

    def finish(draft: dict | None):
        return normalize(spec, "finish", "", {}, [MediaRef("draft", "a", "video", duration_ms=5000, draft=draft)])

    env = RoutingEnv(provider_mode="live", live_allowlist=set(), has_key=lambda _p: True, has_adapter=lambda _a: True)
    found = {c.route.id: c for c in candidates(REG, spec, finish(made), env)}
    assert found["kling-4.5@fal"].eligible and not found["kling-4.5@runway"].eligible
    assert "made on kling-4.5@fal, which alone can finish it" in str(found["kling-4.5@runway"].reason)
    assert all(c.eligible for c in candidates(REG, spec, finish(None), env) if c.route.provider != "mock")  # a stand-in
    for draft, problem in (({}, "only a draft made by Kling 4.5 Preview"),
                           ({**made, "model_id": "other"}, "only a draft made by Kling 4.5 Preview"),
                           ({**made, "until": "2026-12-01T10:00:00+00:00"}, "could be finished until 1 December 2026")):
        with pytest.raises(RequestError, match=problem):
            finish(draft)
    # given to anything else, a draft is a clip like the rest
    edit = normalize(REG.model("kling-4.0"), "edit", "snow", {}, [replace(clip(), draft=made)])
    assert edit.media[0].draft is None and "draft" not in edit.as_dict()["media"][0]
    assert finish(made).as_dict()["media"][0]["draft"] == made
    # a draft is made where it's kept longest, a cent dearer or not; a take in full goes by its price
    for resolution, first in (("480p", "kling-4.5@runway"), ("1080p", "kling-4.5@fal")):
        take = normalize(spec, "t2v", "an otter", {"duration": 4, "resolution": resolution}, [])
        assert candidates(REG, spec, take, env)[0].route.id == first, resolution


def test_muse_video_2_edits_a_whole_clip_and_follows_clips_only_on_runway():
    from studio.registry.routing import RoutingEnv, candidates

    fal, runway = ("muse-video-2", "muse-video-2@fal"), ("muse-video-2", "muse-video-2@runway")
    assert payload(*fal, "i2v", {"duration": 4}, {"start_image": 1})[:2] == ("meta/muse-video-2/image-to-video", {
        "prompt": "a test shot", "duration": 4, "resolution": "720p", "image_url": IMG})
    given = {"image_references": 2, "audio_references": 1}
    assert payload(*fal, "reference", {}, given)[:2] == ("meta/muse-video-2/reference-to-video", {
        "prompt": "a test shot", "duration": 5, "resolution": "720p", "aspect_ratio": "16:9",
        "reference_image_urls": [IMG, IMG], "reference_audio_urls": [IMG]})
    assert payload(*runway, "reference", {"aspect_ratio": "9:16"}, {**given, "video_references": 1})[:2] == (
        "text_to_video", {
            "model": "muse_video_2", "promptText": "a test shot", "duration": 5, "ratio": "720:1280",
            "references": [{"uri": IMG, "tag": "Image1"}, {"uri": IMG, "tag": "Image2"}],
            "referenceVideos": [{"type": "video", "uri": IMG}], "referenceAudio": [{"type": "audio", "uri": IMG}]})
    # an edit says how long its clip is, or fal would make 5 s of it; a continuation picks its own length
    spec = REG.model("muse-video-2")
    edit = normalize(spec, "video_edit", "snow", {}, [clip(seconds=12.4)])
    assert build_payload(spec, spec.route(fal[1]), edit, {"input_video": [IMG]})[:2] == (
        "meta/muse-video-2/video-to-video", {"prompt": "snow", "resolution": "720p", "video_urls": [IMG], "duration": 12})
    assert payload(*fal, "extend", {"duration": 6}, {"input_video": 1})[:2] == ("meta/muse-video-2/continue-video", {
        "prompt": "a test shot", "duration": 6, "resolution": "720p", "video_url": IMG})
    # both bill the clip too, a continuation at most its last 30 s
    assert price(*fal, "video_edit", {}, [clip(seconds=12.4)]) == pytest.approx((12.4 + 12) * 0.08)
    assert price(*fal, "extend", {"duration": 6}, [clip(seconds=50)]) == pytest.approx((30 + 6) * 0.08)
    for route in (fal, runway):
        assert price(*route, "t2v", {"duration": 4}, []) == pytest.approx(0.32)

    env = RoutingEnv(provider_mode="live", live_allowlist=set(), has_key=lambda _p: True, has_adapter=lambda _a: True)

    def able(*media: MediaRef) -> list[str]:
        req = normalize(spec, "reference", "x", {}, list(media))
        return [c.route.id for c in candidates(REG, spec, req, env) if c.eligible]

    assert able(MediaRef("image_references", "i", "image")) == [fal[1], runway[1]]
    assert able(clip("video_references")) == [runway[1]]


def test_pixverse_v7_names_its_references_and_bills_reference_clips():
    fal, runway = ("pixverse-v7", "pixverse-v7@fal"), ("pixverse-v7", "pixverse-v7@runway")
    given = {"image_references": 1, "video_references": 2, "audio_references": 1}
    assert payload(*fal, "reference", {"seed": 7}, given)[:2] == ("pixverse/v7/reference-to-video", {
        "prompt": "a test shot", "duration": 5, "resolution": "720p", "aspect_ratio": "16:9", "seed": 7,
        "generate_audio_switch": True, "image_references": [{"image_url": IMG, "ref_name": "Image1"}],
        "video_references": [{"video_url": IMG, "ref_name": "Video1"}, {"video_url": IMG, "ref_name": "Video2"}],
        "audio_references": [{"audio_url": IMG, "ref_name": "Audio1"}]})
    assert payload(*runway, "reference", {"seed": 7, "generate_audio": False}, given)[:2] == ("text_to_video", {
        "model": "pixverse_v7", "promptText": "a test shot", "duration": 5, "resolution": "720p", "ratio": "16:9",
        "seed": 7, "audio": False, "references": [{"uri": IMG, "tag": "Image1"}],
        "referenceVideos": [{"type": "video", "uri": IMG}] * 2, "referenceAudio": [{"type": "audio", "uri": IMG}]})
    endpoint, p, _ = payload(*runway, "i2v", {}, {"start_image": 1}, prompt="")
    assert endpoint == "image_to_video" and p["promptImage"] == IMG and not {"promptText", "ratio"} & p.keys()
    # reference clips bill in whole seconds, and Runway rounds each take up to a whole credit
    refs = [clip("video_references", 4.2)]
    for route, plain, followed in ((fal, 0.3552, 0.7104), (runway, 0.36, 0.72)):
        assert price(*route, "t2v", {}, []) == pytest.approx(plain)
        assert price(*route, "reference", {}, refs) == pytest.approx(followed)
        assert price(*route, "t2v", {"resolution": "2k", "duration": 10}, []) == pytest.approx(2.664, abs=0.007)


def test_muse_image_2_can_choose_the_shape_itself():
    fal, runway = ("muse-image-2", "muse-image-2@fal"), ("muse-image-2", "muse-image-2@runway")
    auto, given = {"aspect_ratio": "auto", "num_images": 2}, {"image_references": 2}
    assert payload(*fal, "edit", auto, given)[:2] == ("meta/muse-image-2/edit", {
        "prompt": "a test shot", "aspect_ratio": None, "num_images": 2, "output_format": "png", "image_urls": [IMG, IMG]})
    assert payload(*runway, "edit", auto, given)[:2] == ("text_to_image", {
        "model": "muse_image_2", "promptText": "a test shot", "ratio": "auto", "outputCount": 2,
        "referenceImages": [{"uri": IMG, "tag": "Image1"}, {"uri": IMG, "tag": "Image2"}]})
    assert payload(*fal, "t2i", {"aspect_ratio": "4:5"})[1]["aspect_ratio"] == "4:5"
    assert payload(*runway, "t2i", {"aspect_ratio": "4:5"})[1]["ratio"] == "1408:1760"
    for route in (fal, runway):
        assert price(*route, "t2i", {"num_images": 2}, []) == pytest.approx(0.02)


def test_runpod_public_endpoints():
    endpoint, p, _ = payload("pruna-p-video-edit", "pruna-p-video-edit@runpod", "edit", {"draft": True},
                             {"input_video": 1, "image_references": 2})
    assert endpoint == "p-video-edit" and p["video"] == IMG and p["images"] == [IMG, IMG] and p["draft"] is True
    endpoint, p, _ = payload("wan-2.2-14b", "wan-2.2-14b@runpod", "i2v", {"aspect_ratio": "9:16"}, {"start_image": 1})
    assert endpoint == "wan-2-2-i2v-720" and p["size"] == "720*1280" and p["image"] == IMG
    assert price("pruna-p-video-edit", "pruna-p-video-edit@runpod", "edit", {"draft": False}, [clip()]) == pytest.approx(0.45)


def test_endpoint_templates_need_their_params():
    from studio.registry.mapping import endpoint_for

    assert endpoint_for("a/{tier}/b", {"tier": "pro"}) == "a/pro/b"
    with pytest.raises(ValueError, match="tier"):
        endpoint_for("a/{tier}/b", {})
