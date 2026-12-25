"""Virtual models: Cinema Studio resolves to its engine's base model before anything else sees the request."""

from __future__ import annotations

import re

import pytest

from studio.config import get_settings
from studio.registry.lint import _lint_virtual, lint
from studio.registry.loader import Models, Registry, load_registry
from studio.registry.validate import RequestError
from studio.registry.virtual import resolve

REG = load_registry(get_settings().resolve_registry_dir())
CINEMA = REG.models["cinema-studio"]


def test_default_engine_is_seedance_and_director_params_become_direction():
    r = resolve(REG, CINEMA, "t2v", {"duration": 5, "resolution": "720p", "aspect_ratio": "21:9",
                                     "generate_audio": True, "era": "eighties", "lens": "anamorphic"}, None)
    assert (r.spec.id, r.mode) == ("seedance-2.6", "t2v")
    assert r.params == {"duration": 5, "resolution": "720p", "aspect_ratio": "21:9", "generate_audio": True}
    assert r.direction == {"era": "eighties", "lens": "anamorphic"}
    assert r.warnings == []
    assert r.via == {"model_id": "cinema-studio", "name": "Cinema Studio", "mode": "t2v", "engine": "seedance",
                     "engine_label": "Seedance 2.6"}


def test_unset_params_take_the_studios_defaults_not_the_engines():
    veo = resolve(REG, CINEMA, "t2v", {"engine": "veo"}, None)
    assert veo.params == {"duration": 6, "resolution": "720p", "aspect_ratio": "16:9", "generate_audio": True}
    assert veo.warnings == []  # nobody asked for 5 s, so rounding it isn't news
    kling = resolve(REG, CINEMA, "i2v", {"engine": "kling"}, None)
    # Kling always makes sound and has no switch for it, so the studio's own default is dropped quietly
    assert kling.params == {"duration": 5, "resolution": "720p"} and kling.warnings == []


def test_the_direction_wins_over_a_director_param():
    r = resolve(REG, CINEMA, "t2v", {"era": "eighties", "palette": "sepia"}, {"era": "nineties"})
    assert r.direction == {"era": "nineties", "palette": "sepia"}


def test_other_engines_fit_what_they_can_and_say_what_they_dropped():
    r = resolve(REG, CINEMA, "t2v", {"engine": "veo", "duration": 5, "resolution": "480p", "aspect_ratio": "21:9"},
                None)
    assert (r.spec.id, r.mode) == ("veo-3.1", "t2v")
    assert r.params == {"duration": 6, "generate_audio": True}
    assert r.warnings == ["Veo 3.1 makes 6 s clips, not 5 s", "Veo 3.1 has no 480p resolution; using its default",
                          "Veo 3.1 has no 21:9 aspect; using its default"]
    edit = resolve(REG, CINEMA, "video_edit", {"engine": "kling", "resolution": "720p"}, None)
    assert (edit.spec.id, edit.mode, edit.params, edit.warnings) == ("kling-4.0", "edit", {"resolution": "720p"}, [])


def test_a_length_that_isnt_a_number_is_left_for_the_model_to_refuse():
    assert resolve(REG, CINEMA, "t2v", {"duration": "auto"}, None).params["duration"] == "auto"
    assert resolve(REG, CINEMA, "t2v", {"duration": "7"}, None).params["duration"] == 7


def test_an_engine_without_the_mode_points_at_one_that_has_it():
    with pytest.raises(RequestError, match=re.escape("Kling 4.0 can't do extend in Cinema Studio; "
                                                     "Seedance 2.6 or Seedance 2.6 Flash can")):
        resolve(REG, CINEMA, "video_extension", {"engine": "kling"}, None)
    with pytest.raises(RequestError, match="no engine 'sora'"):
        resolve(REG, CINEMA, "t2v", {"engine": "sora"}, None)


def test_ordinary_models_pass_through():
    spec = REG.models["kling-4.0"]
    r = resolve(REG, spec, "t2v", {"duration": 7}, {"era": "eighties"})
    assert (r.spec, r.mode, r.params, r.direction, r.via) == (spec, "t2v", {"duration": 7}, {"era": "eighties"}, None)


def test_director_params_list_the_vocabulary():
    palette = CINEMA.param("palette")
    assert len(palette.options) >= 50 and palette.labels["teal_orange"] == "Teal and orange"  # type: ignore[union-attr]


def test_lint_checks_engines_and_params():
    assert _lint_virtual(REG, CINEMA, "m") == []
    broken = CINEMA.model_copy(deep=True)
    assert broken.virtual is not None
    broken.virtual.engine("kling").modes["t2v"] = "kling-4.0/nope"
    broken.virtual.engine("veo").modes["t2v"] = "runway-gen-4.5/t2v"
    broken.virtual.director.append("subject")
    broken.parameters = [p for p in broken.parameters if p.name != "era"]
    assert _lint_virtual(REG, broken, "m") == [
        "m: engine kling mode t2v -> 'kling-4.0/nope' doesn't exist",
        "m: engine veo uses runway-gen-4.5, which `wraps` doesn't list",
        "m: director param era must be `type: enum, director: eras`",
        "m: director param 'subject' is not a shot direction field",
    ]


def test_a_removed_models_id_runs_the_model_that_replaces_it():
    kling = REG.models["kling-4.0"].model_copy(update={"replaces": ["kling-2.0", "veo-3.1"]})
    reg = Registry(models=Models({"kling-4.0": kling, "veo-3.1": REG.models["veo-3.1"]}), providers={}, hash="x")
    assert reg.model("kling-2.0") is reg.models["kling-2.0"] is kling
    assert reg.model("veo-3.1").id == "veo-3.1"  # still here: runs itself
    assert reg.model("kling-1.0") is None and "kling-2.0" not in reg.models and len(reg.models) == 2

    old = {"duration": 60, "generate_audio": True, "aspect_ratio": "2:1", "sparkle": 3}
    r = resolve(reg, kling, "t2v", old, None, asked="kling-2.0")
    assert (r.spec, r.mode, r.via) == (kling, "t2v", None)
    assert r.params == {"duration": 30}
    assert r.warnings == ["kling-2.0 was replaced by Kling 4.0", "Kling 4.0 makes 30 s clips, not 60 s",
                          "Kling 4.0 doesn't take generate audio; left out",
                          "Kling 4.0 has no 2:1 aspect ratio; using its default", "Kling 4.0 doesn't take sparkle; left out"]
    assert resolve(reg, kling, "t2v", old, None, asked="kling-4.0").params == old  # its own requests aren't touched


def test_a_take_its_models_successor_cant_make_says_which_model_is_gone():
    with pytest.raises(RequestError, match=r"^veo-2 was replaced by Veo 3\.1, which has no 'recast' mode"):
        resolve(REG, REG.models["veo-3.1"], "recast", {}, None, asked="veo-2")


def test_lint_flags_a_replaced_id_that_is_still_here_or_taken_twice():
    a, b = (REG.models[i].model_copy(update={"replaces": ["kling-2.0", *more]})
            for i, more in (("kling-4.0", ["veo-3.1"]), ("veo-3.1", [])))
    errors, warnings = lint(Registry(models=Models({a.id: a, b.id: b}), providers=REG.providers, hash="x"))
    assert errors == []
    assert [w for w in warnings if "replaces" in w] == [
        "model kling-4.0: replaces veo-3.1, which is still here, so veo-3.1 runs itself",
        "model veo-3.1: replaces kling-2.0, which kling-4.0 already does"]
    assert not [w for w in lint(REG)[1] if "replaces" in w]  # the built-in registry has neither
