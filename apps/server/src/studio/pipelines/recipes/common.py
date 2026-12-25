"""Choosing a model's mode by what it needs, so recipes work with any model in the registry."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Annotated, Any

from pydantic import Field

from studio.db.models import StepKind
from studio.director.elements import IMAGES_PER_KIND, style_slug
from studio.pipelines.recipe import Settled, StepSpec, ok
from studio.registry.pricing import dims_for
from studio.registry.schema import EnumParam, Mode, ModelSpec, Param, PathsParam
from studio.registry.validate import applies
from studio.registry.virtual import fit_duration

LOOPED = 1.1  # a score this much shorter than its cut still serves: it starts over under the closing fade

# a run's input: whether it stops at the pictures (`look_first`). Off unless asked, so a run made before it isn't stopped
LookFirst = Annotated[bool, Field(description="Stop once the pictures are drawn, to look at them before any clip made "
                                  "from them is paid for")]
# a run's input: how big its clips are filmed (`film_at`)
Footage = Annotated[str | None, Field(pattern=r"^\d+[pkPK]$", description="The size the clips are filmed at (720p, 1080p), "
                                      "fitted to what the model makes; without it, the model's own. Smaller clips are "
                                      "scaled up to `resolution`.")]
# a run's input: words kept small in a corner of its finished video (`burn_in`)
AiLabel = Annotated[str, Field(max_length=60, description="Small words kept in a corner of the finished video from start "
                               "to end, e.g. \"AI-generated\"; none if empty. The clean version stays without them")]
# a run's input: whether Claude writes what its video is posted with (`post_step`)
PostingKit = Annotated[bool, Field(description="Claude also writes what to post the video with: titles, a description, "
                                   "a short caption and hashtags")]


def text_mode(spec: ModelSpec) -> Mode | None:
    """A mode that needs nothing but a prompt (text to video / image)."""
    return next((m for m in spec.modes if m.prompt != "none" and not any(s.required for s in m.medias)), None)


def start_frame_mode(spec: ModelSpec) -> Mode | None:
    """A mode driven by a start frame and a prompt, with nothing else it needs (a clip to copy, paths to draw)."""
    for m in spec.modes:
        slot = m.slot("start_image")
        if (slot and m.prompt != "none" and all(s.role == "start_image" or not s.required for s in m.medias)
                and not any(isinstance(p, PathsParam) and p.min_paths for p in spec.params_for(m.id))):
            return m
    return None


def mode_for(spec: ModelSpec, roles: set[str]) -> Mode | None:
    """The mode to use given the media roles on hand: a start frame picks image-to-video."""
    if "start_image" in roles and (m := start_frame_mode(spec)):
        return m
    return text_mode(spec)


def clip_params(spec: ModelSpec, aspect: str, seconds: float, base: dict | None = None, size: str | None = None) -> dict:
    """A clip from a start frame: the frame's shape, as close to `seconds` as the model's durations allow, at `size`."""
    mode = start_frame_mode(spec).id  # type: ignore[union-attr]
    params = with_param(spec, mode, dict(base or {}), "aspect_ratio", aspect)
    params = with_param(spec, mode, params, "duration", fit_duration(spec, mode, seconds))
    return film_at(spec, mode, params, size, seconds)


def _short_sides(p: Param) -> dict[str | int, int]:
    """Option -> the short side of what it films, for the param that sets a take's size; nothing for any other."""
    if not isinstance(p, EnumParam):
        return {}
    sizes = {o: p.sizes.get(str(o), str(o)) for o in p.options}
    if not all(re.fullmatch(r"\d+[pk]", s, re.IGNORECASE) for s in sizes.values()):
        return {}
    return {o: min(dims_for(s, "16:9")) for o, s in sizes.items()}


def film_at(spec: ModelSpec, mode_id: str, params: dict, size: str | None, seconds: float = 0) -> dict:
    """These params, filmed at `size` ("1080p"): the smallest the model makes that's as big, else its biggest. Where a
    rule ties that size to some lengths (Veo: 8 s), the take gets the shortest of them that covers `seconds`; when
    none does, or something else rules it out, the next size down. A take that would be filmed at that size anyway
    isn't changed, so asking for it doesn't film it again."""
    specs = spec.params_for(mode_id)
    param, sides = next(((p, s) for p in specs if (s := _short_sides(p))), (None, {}))
    if size is None or param is None:
        return params
    want = min(dims_for(size, "16:9"))
    own = params.get(param.name, param.default)
    top = min((s for s in sides.values() if s >= want), default=max(sides.values()))
    floor = min(top, sides.get(own, 0))
    for option in sorted((o for o in sides if floor <= sides[o] <= top), key=sides.__getitem__, reverse=True):
        if option == own:
            break
        out = {**params, param.name: option}
        values = {p.name: p.default for p in specs} | out | {"mode": mode_id}
        for rule in spec.rules:
            broken = [k for k, allowed in rule.require.items() if values.get(k) not in allowed] if applies(rule, values) else []
            if broken:
                lengths = [d for d in rule.require["duration"] if float(d) >= seconds] if broken == ["duration"] else []
                if not lengths:
                    break
                out["duration"] = min(lengths, key=float)
        else:
            return out
    return params


def fit_size(spec: ModelSpec, mode_id: str, params: dict) -> dict:
    """A size picked for another model, on one that doesn't make it: filmed at the one of its own `film_at` picks."""
    param = next((p for p in spec.params_for(mode_id) if p.name == "resolution" and isinstance(p, EnumParam)), None)
    size = params.get("resolution")
    if param is None or size is None or size in param.options:
        return params
    rest = {k: v for k, v in params.items() if k != "resolution"}
    return film_at(spec, mode_id, rest, str(size), float(params.get("duration") or 0))


def music_params(spec: ModelSpec, seconds: float) -> dict:
    """A score as close to `seconds` long as the music model allows."""
    mode = mode_with_op(spec, "music").id  # type: ignore[union-attr]
    return with_param(spec, mode, {}, "duration", fit_duration(spec, mode, seconds))


def with_param(spec: ModelSpec, mode_id: str, params: dict, name: str, value: object) -> dict:
    """Set a param only if the model takes it in this mode."""
    if value is None or not any(p.name == name for p in spec.params_for(mode_id)):
        return params
    return {**params, name: value}


def mention_refs(spec: ModelSpec, mode_id: str, *, characters: int = 0, style: object = None,
                 have: Sequence[str] = ()) -> tuple[str, ...]:
    """The reference pictures a take's @mentions attach, as roles to estimate it with: up to two for each character
    it mentions and two for a saved style (`@slug`), in what's left of the mode's reference slot after the roles it
    `have`s, so a model that charges per input picture isn't quoted short. None on a mode that takes no references."""
    elements = spec.elements or {}
    ref = elements.get("ref_role", "image_references")
    mode = spec.mode(mode_id)
    slot = mode.slot(ref) if mode and elements.get("strategy") == "refs_native" else None
    if slot is None:
        return ()
    want = IMAGES_PER_KIND["character"] * characters + (IMAGES_PER_KIND["style"] if style_slug(style) else 0)
    return (ref,) * max(0, min(want, slot.max - list(have).count(ref)))


def look_first(settled: Settled, pictures: tuple[str, ...], after: tuple[str, ...] = (), *,
               label: str = "Look at the pictures before the clips are made",
               go: str = "Make the clips") -> tuple[list[StepSpec], bool]:
    """A stop at the pictures before the clips made from them are paid for: its step, once every one is drawn (and
    `after` is done), and whether the clips still wait. It asks about those very pictures, so one drawn again is shown
    again; the clips depend on it too, so none starts from a picture nobody saw."""
    drawn = [ok(settled, k) for k in pictures]
    if not all(drawn) or not all(ok(settled, k) for k in after):
        return [], True
    return [StepSpec("pictures", StepKind.checkpoint, label, {
        "type": "approve", "options": [{"value": "approve", "label": go}],
        "pictures": [d["asset_id"] for d in drawn if d]}, (*pictures, *after))], ok(settled, "pictures") is None


def burn_in(name: str, video: str, words: dict[str, Any] | None, label: str, *, style: str, title: str) -> list[StepSpec]:
    """The last step of a finished video: its captions (`words`, as the `captions` op takes them) and its label, burned
    into the cut, which stays clean. None when it has neither."""
    if words is None and not label:
        return []
    return [StepSpec("captions", StepKind.local, name if words else "Add the label", {
        "op": "captions", "video": video, "style": style, "title": title, **(words or {}),
        **({"label": label} if label else {})}, ("cut",))]


def finished_video(settled: Settled, burned: bool) -> dict[str, Any] | None:
    """The finished video, its clean version and its captions file, once it's made; `burned`: it ends in `burn_in`."""
    cut = ok(settled, "cut")
    final = ok(settled, "captions") if burned else cut
    return {"asset_id": final["asset_id"], "master_asset_id": cut["asset_id"],
            "captions_asset_id": final.get("subtitle_asset_id")} if cut and final else None


def post_step(wanted: bool, title: str, script: str, after: tuple[str, ...],
              sources: Sequence[dict[str, Any]] = ()) -> list[StepSpec]:
    """Claude's texts to post the video with, from its script or lyrics; the `sources` it was written from are listed in the
    description. The video is finished without them if they fail."""
    return [StepSpec("post", StepKind.llm, "Posting texts", {
        "op": "video_post", "title": title, "script": script, **({"sources": sources} if sources else {})},
        after, optional=True)] if wanted else []


def shown(picture: dict[str, Any], planned: str, visual: str) -> str:
    """What a drawn picture shows, for the prompt of the clip made from it: the plan's shot (`visual`), or the words the
    picture was made again with, less what its `planned` prompt adds after the shot (who's in it, the world, the style)."""
    return picture.get("prompt", "").removesuffix(planned.partition(visual.strip().rstrip("."))[2]) or visual


def timed_by(made: dict[str, Any] | None, seconds: float, stretch: float, *deps: str) -> tuple[str, ...]:
    """The steps a take is only timed by (`StepSpec.soft`), while the one there is, stretched this much at most, covers
    the `seconds` it's needed for now; one that can't is made again when a line of it is."""
    return deps if ((made or {}).get("duration_ms") or 0) / 1000 * stretch >= seconds else ()


def mode_with_op(spec: ModelSpec, op: str) -> Mode | None:
    """The first mode that does `op` (e.g. tts, music, t2i)."""
    return next((m for m in spec.modes if op in m.ops), None)


def multi_shot_mode(spec: ModelSpec, *, frame: bool) -> Mode | None:
    """A mode that renders several shots in one take, opening on a given first frame or not."""
    for m in spec.modes:
        slot = m.slot("start_image")
        others_optional = all(s.role == "start_image" or not s.required for s in m.medias)
        if "multi_shot" in m.ops and bool(slot and slot.required) == frame and others_optional:
            return m
    return None


def bridge_mode(spec: ModelSpec) -> Mode | None:
    """A mode that animates from a start frame to a chosen end frame (to lead into an existing clip)."""
    for m in spec.modes:
        others_optional = all(s.role in ("start_image", "end_image") or not s.required for s in m.medias)
        if m.slot("start_image") and m.slot("end_image") and m.prompt != "none" and others_optional:
            return m
    return None


def edit_mode(spec: ModelSpec) -> Mode | None:
    """A mode that changes a whole clip by instruction."""
    for m in spec.modes:
        slot = m.slot("input_video")
        if "instruction_edit" in m.ops and slot and slot.required and m.prompt != "none":
            return m
    return None


__all__ = ["bridge_mode", "edit_mode", "fit_duration", "look_first", "mention_refs", "mode_for", "mode_with_op", "multi_shot_mode",
           "shown", "start_frame_mode", "text_mode", "timed_by", "with_param"]
