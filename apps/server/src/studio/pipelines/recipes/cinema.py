"""Cinema Studio runs. The project document is never written here: runs make hero frames and takes (generations
tagged with the project and shot) and the editor picks them into the document.

- cinema_frames: a grid of opening frames per shot, on an image model (an @mentioned character's pictures attach
  when the model takes references).
- cinema_takes: several takes per shot. A shot starts from its picked hero frame, or continues from the last frame
  of the previous shot (its picked take, or the first take this run makes of it). Editing a shot and revising the
  run redoes that shot and the shots chained after it, nothing else. A shot's dialogue goes into the prompt of
  models that voice it themselves; on other models each line is voiced (TTS), the lines are joined into one track,
  and every take is lip-synced to it as a new take. With `dialogue_voices: characters` (the default) a model that
  speaks gets the lines only when it can take the speakers' voice samples as reference audio (MiniMax H3's reference
  mode); otherwise its takes are filmed without them and voiced and lip-synced like a model that doesn't speak, so
  each character keeps its own voice.
- cinema_finish: drafts of shots made in full by the model that made them, each a new take of its shot.
- cinema_export: the cut. Picked takes and title cards in order, trimmed and graded, joined with cuts or transitions,
  with words over the picture, dialogue, music and SFX tracks mixed under them, and subtitles on a copy or in a file.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.cinema.document import FilmText, Transition
from studio.cinema.subtitles import Spoken
from studio.db.models import Asset, Generation, StepKind
from studio.director.compiler import DialogueLine, ShotDirection, handle_of
from studio.director.elements import mentions, seconds_cap, voice_samples
from studio.domain.generations import finish_of
from studio.media.speech import CHARS_PER_SECOND, LINE_GAP_S
from studio.pipelines.recipe import PlannedJob, Recipe, Settled, StepSpec, ok
from studio.pipelines.recipes.common import (
    bridge_mode,
    burn_in,
    edit_mode,
    finished_video,
    fit_duration,
    fit_size,
    look_first,
    mention_refs,
    mode_for,
    mode_with_op,
    multi_shot_mode,
    shown,
    start_frame_mode,
    text_mode,
    with_param,
)
from studio.pipelines.recipes.face_swap import keep_shape
from studio.pipelines.recipes.keyframe import ref_image, ref_mode
from studio.pipelines.recipes.talking import lipsync_mode
from studio.registry.loader import Registry, get_registry
from studio.registry.schema import Mode, ModelSpec
from studio.registry.validate import RequestError
from studio.registry.virtual import resolve as resolve_virtual

KEY = r"^[a-z][a-z0-9]{2,15}$"


def checked_direction(value: dict[str, Any] | None) -> dict[str, Any] | None:
    """A shot's direction as sent, checked like a generation would check it (a bad one is a 422 for the run, not a
    failed take), with dialogue lines still being written (no speaker or words) left out."""
    if not value:
        return value
    d = dict(value)
    lines = d.get("dialogue")
    if lines is not None:
        if not isinstance(lines, list) or not all(isinstance(x, dict) for x in lines):
            raise ValueError("dialogue must be a list of lines, each {who, text}")
        d["dialogue"] = [x for x in lines if str(x.get("text") or "").strip() and str(x.get("who") or "").strip()]
    try:
        ShotDirection.model_validate(d)
    except ValidationError as exc:
        e = exc.errors()[0]
        raise ValueError(f"{e['msg']} at {'.'.join(map(str, e['loc']))}") from None
    return d


Direction = Annotated[dict[str, Any] | None, AfterValidator(checked_direction)]


def take_key(shot: str, n: int) -> str:
    return f"take[{shot}:{n}]"


def chain_key(shot: str) -> str:
    return f"chain[{shot}]"


def called(prompt: str) -> str:
    """A shot by its first words, for an estimate that can't price it."""
    words = " ".join(prompt.split())
    return f"“{words[:50].rstrip()}…”" if len(words) > 50 else f"“{words}”"


def line_key(shot: str, k: int) -> str:
    return f"line[{shot}:{k}]"


def face_key(shot: str, n: int) -> str:
    return f"face[{shot}:{n}]"


def track_key(shot: str) -> str:
    return f"track[{shot}]"


def lip_key(shot: str, n: int) -> str:
    return f"lip[{shot}:{n}]"


MAX_RUN_SHOTS = 200  # as many as the cut holds (cinema/document.py:Cut.items)


# ---------------------------------------------------------------- hero frames


class FrameShot(BaseModel):
    key: str = Field(pattern=KEY)
    prompt: str = Field(min_length=1, max_length=2000)
    direction: Direction = None
    # what a closing frame is drawn from, on a model that takes reference pictures, so both show one place and people
    start_asset_id: uuid.UUID | None = Field(None, description="The shot's picked opening frame")
    continue_from_asset_id: uuid.UUID | None = Field(None, description="The picked take it continues from")


class CinemaFramesInput(BaseModel):
    project_id: uuid.UUID
    shots: list[FrameShot] = Field(min_length=1, max_length=MAX_RUN_SHOTS)
    image_model_id: str = "nano-banana-3"
    aspect_ratio: str = "16:9"
    count: int = Field(4, ge=1, le=9, description="Frames per shot: 4 makes a 2 x 2 grid, 9 a 3 x 3 one")
    which: Literal["start", "end"] = Field("start", description="Opening frames, or closing frames a take ends on")


FRAME_WORDS = {"start": "opening", "end": "closing"}
FROM_OPENING = (" The first picture is the shot's opening frame: keep its people, clothes, place, light and style, and "
                "show the moment the shot ends on.")


def frame_prompt(action: str, which: str = "start", from_opening: bool = False) -> str:
    return (f"A film still, the {FRAME_WORDS[which]} frame of the shot: {action.strip().rstrip('.')}. "
            f"Cinematic composition.{FROM_OPENING if from_opening else ''}")


def frame_kind(prompt: str) -> Literal["start", "end"] | None:
    """Whether a hero frame was made as an opening or a closing frame (its prompt says so: `frame_prompt`)."""
    for which, word in FRAME_WORDS.items():
        if prompt.startswith(f"A film still, the {word} frame of the shot:"):
            return which  # type: ignore[return-value]
    return None


class CinemaFramesRecipe(Recipe):
    id = "cinema_frames"
    name = "Hero frames"
    summary = "Opening frames for each shot, to pick from before filming."
    Input = CinemaFramesInput

    def title(self, inp: CinemaFramesInput) -> str:
        return f"Hero frames: {len(inp.shots)} shot{'s' if len(inp.shots) > 1 else ''}"

    def validate(self, inp: CinemaFramesInput, reg: Registry) -> list[str]:
        spec = reg.model(inp.image_model_id)
        if spec is None or spec.output_type != "image" or text_mode(spec) is None:
            return [f"{inp.image_model_id!r} can't make images from text"]
        return []

    def _from_opening(self, inp: CinemaFramesInput, spec: ModelSpec, shot: FrameShot) -> bool:
        """Whether a closing frame is drawn from the shot's opening one."""
        return (inp.which == "end" and bool(shot.start_asset_id or shot.continue_from_asset_id)
                and (spec.elements or {}).get("strategy") == "refs_native" and ref_mode(spec) is not None)

    def _mode(self, inp: CinemaFramesInput, spec: ModelSpec, shot: FrameShot) -> Mode:
        """References for @mentioned characters, or a closing frame's opening one, when the model takes them; plain
        text to image otherwise."""
        if ((mentions(shot.prompt) or self._from_opening(inp, spec, shot))
                and (spec.elements or {}).get("strategy") == "refs_native" and (m := ref_mode(spec))):
            return m
        m = text_mode(spec)
        assert m is not None
        return m

    def _batches(self, inp: CinemaFramesInput, spec: ModelSpec, mode: Mode) -> list[int]:
        """How many frames each call makes: as many as the model makes at once (`num_images`), else one each."""
        most = next((getattr(p, "max", 1) for p in spec.params_for(mode.id) if p.name == "num_images"), 1)
        full, rest = divmod(inp.count, max(1, int(most)))
        return [int(most)] * full + ([rest] if rest else [])

    def _params(self, inp: CinemaFramesInput, spec: ModelSpec, mode: Mode, n: int) -> dict[str, Any]:
        params = with_param(spec, mode.id, {}, "aspect_ratio", inp.aspect_ratio)
        return with_param(spec, mode.id, params, "num_images", n) if n > 1 else params

    def _keys(self, inp: CinemaFramesInput, shot: FrameShot, batches: list[int]) -> list[str]:
        """Step keys: one call per shot keeps the single key earlier runs used; closing frames are their own steps."""
        prefix = "frames" if inp.which == "start" else "ends"
        if len(batches) == 1:
            return [f"{prefix}[{shot.key}]"]
        return [f"{prefix}[{shot.key}:{n}]" for n in range(1, len(batches) + 1)]

    def jobs(self, inp: CinemaFramesInput, reg: Registry) -> list[PlannedJob]:
        spec = reg.models[inp.image_model_id]
        out = []
        for shot in inp.shots:
            mode = self._mode(inp, spec, shot)
            roles = (ref_image(spec)[1],) if self._from_opening(inp, spec, shot) else ()
            # the @mentioned characters' pictures fill the reference slot when the frame is made
            roles += mention_refs(spec, mode.id, characters=len(mentions(shot.prompt)), have=roles)
            out += [PlannedJob(spec.id, mode.id, self._params(inp, spec, mode, n), roles, key=shot.key,
                               label=called(shot.prompt)) for n in self._batches(inp, spec, mode)]
        return out

    def plan(self, inp: CinemaFramesInput, settled: Settled, reg: Registry) -> list[StepSpec]:
        spec = reg.models[inp.image_model_id]
        specs = []
        word = FRAME_WORDS[inp.which]
        for shot in inp.shots:
            mode = self._mode(inp, spec, shot)
            media: list[dict[str, str]] = []
            deps: tuple[str, ...] = ()
            if self._from_opening(inp, spec, shot):
                opening = str(shot.start_asset_id) if shot.start_asset_id else None
                if opening is None:  # it continues a take: that take's last frame is where it opens
                    specs.append(StepSpec(chain_key(shot.key), StepKind.local, f"Last frame before {shot.key}",
                                          {"op": "last_frame", "asset_id": str(shot.continue_from_asset_id)}))
                    frame = ok(settled, chain_key(shot.key))
                    if frame is None:
                        continue
                    opening, deps = frame["asset_id"], (chain_key(shot.key),)
                media = [{"role": ref_image(spec)[1], "asset_id": opening}]
            batches = self._batches(inp, spec, mode)
            for key, n in zip(self._keys(inp, shot, batches), batches, strict=True):
                specs.append(StepSpec(key, StepKind.generate, f"{word.capitalize()} frames: {shot.prompt[:60]}", {
                    "model_id": spec.id, "mode": mode.id, "prompt": frame_prompt(shot.prompt, inp.which, bool(media)),
                    "media": media, "params": self._params(inp, spec, mode, n), "direction": shot.direction,
                    "project_id": str(inp.project_id), "shot_key": shot.key}, deps, optional=True))
        return specs

    def result(self, inp: CinemaFramesInput, settled: Settled) -> dict[str, Any] | None:
        spec = get_registry().models[inp.image_model_id]
        out: dict[str, list[str]] = {}
        for shot in inp.shots:
            keys = self._keys(inp, shot, self._batches(inp, spec, self._mode(inp, spec, shot)))
            if not all(k in settled for k in keys):
                return None
            out[shot.key] = [a for k in keys for a in (settled[k].get("asset_ids") or [])]
        return {"frames": out, "which": inp.which}


# ---------------------------------------------------------------- takes


def _lines(shot: TakeShot | SceneShot) -> list[DialogueLine]:
    """The shot's dialogue, which travels in its direction (checked and without blank lines: `checked_direction`)."""
    return [DialogueLine.model_validate(x) for x in (shot.direction or {}).get("dialogue") or []]


def take_lipsync(lip: ModelSpec) -> tuple[Mode, bool] | None:
    """How `lip` lip-syncs a take: a clip-driven mode moves its mouths (False); a picture-driven one remakes the take
    from its first frame (True), as long as the shot, with the speakers' lines over it."""
    if (mode := lipsync_mode(lip, "video")) is not None:
        return mode, False
    return (mode, True) if (mode := lipsync_mode(lip, "image")) is not None else None


def clone_mode(voice: ModelSpec) -> Mode | None:
    """A speech mode that speaks in the voice of a recording (Qwen3-TTS's clone)."""
    return next((m for m in voice.modes if "tts" in m.ops and (s := m.slot("audio_references")) and s.required), None)


def _speech(voice: ModelSpec, line: DialogueLine) -> tuple[Mode, dict[str, Any], list[dict[str, str]]]:
    """How `voice` speaks a line: in the speaker's voice id for it, else from their recording when it can clone one,
    else in its default voice. Returns the mode, its params and its media."""
    clone = clone_mode(voice)
    if line.voice_id or not (line.voice_sample_id and clone):
        tts = mode_with_op(voice, "tts")
        assert tts is not None
        return tts, ({"voice_id": line.voice_id} if line.voice_id else {}), []
    return clone, {}, [{"role": "audio_references", "asset_id": line.voice_sample_id}]


def _voiced_lines(shot: TakeShot | SceneShot) -> list[DialogueLine]:
    """Lines whose speaker has a voice of their own (an ElevenLabs voice, or a recording of it)."""
    return [x for x in _lines(shot) if x.voice_id or x.voice_sample_id]


def voice_mode(spec: ModelSpec, roles: set[str]) -> Mode | None:
    """A mode that takes reference audio for voices (`elements.voice_role`) and the given frames, needing nothing
    else the studio can't fill (the mentions fill the model's reference images)."""
    elements = spec.elements or {}
    voice, refs = elements.get("voice_role"), elements.get("ref_role", "image_references")
    for m in spec.modes:
        fillable = roles | {voice, refs}
        if (voice and m.slot(voice) and m.prompt != "none" and all(m.slot(r) for r in roles)
                and all(s.role in fillable for s in m.medias if s.required or s.min)):
            return m
    return None


def takes_voices(spec: ModelSpec, mode: Mode, shot: TakeShot | SceneShot) -> bool:
    """Whether every voiced speaker's recording fits the mode's reference audio (how many, how long each, how long
    in all), so the model speaks with them."""
    slot = mode.slot((spec.elements or {}).get("voice_role") or "")
    lines = _voiced_lines(shot)
    if slot is None or not all(x.voice_sample_id for x in lines):
        return False
    seconds = {x.voice_sample_id: x.voice_sample_seconds or 0.0 for x in lines}
    lo, hi = slot.min_duration_s or 0, slot.max_duration_s or float("inf")
    return (len(seconds) <= slot.max and all(lo <= s <= hi for s in seconds.values())
            and sum(seconds.values()) <= seconds_cap(spec, mode.id, slot.role))


async def fill_voices(session: AsyncSession, user_id: uuid.UUID, shots: list[Any], voice_model: str) -> list[Any]:
    """Each line's @speaker as saved: their voice id (when it's for `voice_model` and the line names none) and
    their voice sample, so the plan knows which models can speak with it. Samples sent by the caller are dropped."""
    from studio.db.models import Element  # local import: models import nothing from recipes

    def slug(line: dict[str, Any]) -> str | None:
        return handle_of(str(line.get("who") or ""))

    wanted = {x for s in shots for line in (s.direction or {}).get("dialogue") or [] if (x := slug(line))}
    rows = (await session.execute(select(Element).where(
        Element.user_id == user_id, Element.slug.in_(wanted), Element.deleted_at.is_(None)))).scalars().all() if wanted else []
    by_slug, samples = {e.slug: e for e in rows}, await voice_samples(session, user_id, rows)

    def filled(line: dict[str, Any]) -> dict[str, Any]:
        line = {**line, "voice_sample_id": None, "voice_sample_seconds": None}
        e = by_slug.get(slug(line) or "")
        if e is None:
            return line
        voice = e.voice or {}
        saved = (voice.get("params") or {}).get("voice_id") if voice.get("model_id") == voice_model else None
        sample = samples.get(e.id)
        return {**line, "voice_id": line.get("voice_id") or saved,
                "voice_sample_id": sample[0] if sample else None, "voice_sample_seconds": sample[1] if sample else None}

    return [s.model_copy(update={"direction": {**s.direction, "dialogue": [
        filled(x) if isinstance(x, dict) else x for x in s.direction["dialogue"]]}})
        if isinstance((s.direction or {}).get("dialogue"), list) else s for s in shots]


class TakeShot(BaseModel):
    key: str = Field(pattern=KEY)
    prompt: str = Field(min_length=1, max_length=2000)
    direction: Direction = None
    duration: int | None = Field(None, ge=1, le=45)
    start_asset_id: uuid.UUID | None = Field(None, description="The picked hero frame")
    continue_from: str | None = Field(None, pattern=KEY, description="An earlier shot in this run to continue from")
    continue_from_asset_id: uuid.UUID | None = Field(None, description="A picked take to continue from")
    end_asset_id: uuid.UUID | None = Field(None, description="The picked closing frame: the take ends on it")
    take_asset_id: uuid.UUID | None = Field(None, description="A take to say the dialogue over instead of filming: its "
                                            "picture stays, its mouths follow the words and its sound is replaced")
    take_seconds: float | None = Field(None, description="Filled in when the run starts: that take's length")

    def starts_on_a_frame(self) -> bool:
        return bool(self.start_asset_id or self.continue_from or self.continue_from_asset_id)

    def roles(self) -> set[str]:
        """The frames the take is given: where it starts, and where it ends when a closing frame is picked."""
        return ({"start_image"} if self.starts_on_a_frame() else set()) | ({"end_image"} if self.end_asset_id else set())


def take_mode(spec: ModelSpec, shot: TakeShot) -> Mode | None:
    """Start and end frames pick the model's mode that takes both; a start frame alone, image to video."""
    return bridge_mode(spec) if shot.end_asset_id else mode_for(spec, shot.roles())


class CinemaTakesInput(BaseModel):
    project_id: uuid.UUID
    model_id: str
    params: dict[str, Any] = {}
    takes: int = Field(2, ge=1, le=4)
    shots: list[TakeShot] = Field(min_length=1, max_length=MAX_RUN_SHOTS)
    voice_model: str = Field("eleven-v4", description="Voices dialogue on models that don't speak it themselves")
    lipsync_model_id: str = Field("sync-lipsync-3", description="Lip-syncs those takes to their dialogue")
    dialogue_voices: Literal["characters", "model"] = Field(
        "characters", description="characters: each speaker keeps their own voice (a model that can't take it is "
                                  "voiced and lip-synced afterwards); model: models that speak use their own voices")

    @model_validator(mode="after")
    def _chains_point_back(self) -> CinemaTakesInput:
        seen: set[str] = set()
        for shot in self.shots:
            if shot.continue_from and shot.continue_from not in seen:
                raise ValueError(f"shot {shot.key} continues from {shot.continue_from}, which must come before it")
            seen.add(shot.key)
        return self


class CinemaTakesRecipe(Recipe):
    id = "cinema_takes"
    name = "Film the shots"
    summary = "Several takes of each shot, chained where a shot continues the one before."
    Input = CinemaTakesInput

    def title(self, inp: CinemaTakesInput) -> str:
        if all(s.take_asset_id for s in inp.shots):
            return "New lines over a take"
        return f"Takes: {len(inp.shots)} shot{'s' if len(inp.shots) > 1 else ''} x {inp.takes}"

    async def resolve(self, session: AsyncSession, user_id: uuid.UUID, inp: CinemaTakesInput,
                      reg: Registry) -> CinemaTakesInput:
        from studio.domain.generations import resolve_media_kinds

        shots = await fill_voices(session, user_id, inp.shots, inp.voice_model)
        # a take there already is can be longer than its shot says (uploaded, extended): measured, so it's priced as it is
        takes = {t.asset_id: (t.duration_ms or 0) / 1000 for t in await resolve_media_kinds(session, user_id, [
            {"role": "input_video", "asset_id": str(s.take_asset_id)} for s in shots if s.take_asset_id])}
        return inp.model_copy(update={"shots": [
            s.model_copy(update={"take_seconds": takes.get(str(s.take_asset_id))}) for s in shots]})

    def validate(self, inp: CinemaTakesInput, reg: Registry) -> list[str]:
        spec = reg.model(inp.model_id)
        if spec is None or spec.output_type != "video":
            return [f"{inp.model_id!r} is not a video model"]
        if any(s.take_asset_id and not _lines(s) for s in inp.shots):
            return ["write the line to say over the take first"]
        filmed = [s for s in inp.shots if not s.take_asset_id]
        needs_frame = any(s.starts_on_a_frame() for s in filmed)
        if needs_frame and start_frame_mode(spec) is None:
            return [f"{spec.name} can't start from an image, so hero frames and continuity can't be used"]
        if not all(s.starts_on_a_frame() for s in filmed) and text_mode(spec) is None:
            return [f"{spec.name} needs a hero frame for every shot"]
        ending = [s for s in filmed if s.end_asset_id]
        if any(not s.starts_on_a_frame() for s in ending):
            return ["a shot with a closing frame needs an opening frame too (pick one, or continue the shot before)"]
        if ending and bridge_mode(spec) is None:
            return [f"{spec.name} can't end on a picked frame; pick a model with a start-and-end-frame mode"]
        if any(self._voiced_after(inp, spec, s, reg) for s in inp.shots):
            voice, lip = reg.model(inp.voice_model), reg.model(inp.lipsync_model_id)
            if voice is None or mode_with_op(voice, "tts") is None:
                return [f"{spec.name} doesn't voice dialogue, and {inp.voice_model!r} can't speak the lines"]
            if lip is None or take_lipsync(lip) is None:
                return [f"{spec.name} doesn't voice dialogue, and {inp.lipsync_model_id!r} can't lip-sync a take"]
            if inp.dialogue_voices == "characters" and clone_mode(voice) is None:
                lost = sorted({x.who for s in inp.shots if self._voiced_after(inp, spec, s, reg)
                               for x in _voiced_lines(s) if not x.voice_id})
                if lost:
                    return [f"{', '.join(lost)} {'has' if len(lost) == 1 else 'have'} only a voice sample, which "
                            f"{spec.name} can't take and {voice.name} can't speak from. Pick a {voice.name} voice "
                            "on their page, film on a model that takes voice samples, or let the model use its own "
                            "voices (Film settings)."]
        return []

    def _mode(self, inp: CinemaTakesInput, spec: ModelSpec, shot: TakeShot) -> Mode | None:
        """The take's mode (`take_mode`), or one that takes the speakers' voices when it would keep them and the
        usual one can't (MiniMax H3: reference mode instead of text to video)."""
        mode = take_mode(spec, shot)
        if (inp.dialogue_voices != "characters" or not _voiced_lines(shot) or shot.end_asset_id
                or (mode is not None and takes_voices(spec, mode, shot))):
            return mode
        other = voice_mode(spec, shot.roles())
        return other if other is not None and takes_voices(spec, other, shot) else mode

    def _params(self, inp: CinemaTakesInput, spec: ModelSpec, mode: Mode, shot: TakeShot,
                reg: Registry | None = None) -> dict[str, Any]:
        # a length or size picked for another model is filmed at the nearest this one makes that covers it
        length = fit_duration(spec, mode.id, shot.duration) if shot.duration else None
        params = fit_size(spec, mode.id, with_param(spec, mode.id, dict(inp.params), "duration", length))
        if (reg is not None and _lines(shot) and self._speaks(spec, mode, params, reg)
                and not self._voiced_after(inp, spec, shot, reg)):
            params = with_param(spec, mode.id, params, "generate_audio", True)  # dialogue needs the sound on
        return params

    @staticmethod
    def _speaks(spec: ModelSpec, mode: Mode, params: dict[str, Any], reg: Registry) -> bool:
        """Whether the model voices dialogue written in its prompt (a virtual model: its engine)."""
        try:
            return resolve_virtual(reg, spec, mode.id, params, None).spec.prompt.dialogue
        except RequestError:
            return False

    def _voiced_after(self, inp: CinemaTakesInput, spec: ModelSpec, shot: TakeShot, reg: Registry) -> bool:
        """Lines this model can't speak, or can't speak in the speakers' own voices: voiced and lip-synced onto each
        take afterwards. So are the ones said over a take there already is."""
        if not _lines(shot):
            return False
        if shot.take_asset_id:
            return True
        mode = self._mode(inp, spec, shot)
        if mode is None:
            return False
        if not self._speaks(spec, mode, dict(inp.params), reg):
            return True
        return inp.dialogue_voices == "characters" and bool(_voiced_lines(shot)) and not takes_voices(spec, mode, shot)

    def jobs(self, inp: CinemaTakesInput, reg: Registry) -> list[PlannedJob]:
        spec = reg.models[inp.model_id]
        out = []
        for shot in inp.shots:
            seconds = shot.take_seconds or float(shot.duration or 5)
            if not shot.take_asset_id:
                mode = self._mode(inp, spec, shot)
                assert mode is not None
                seconds = float(fit_duration(spec, mode.id, seconds) or seconds)
                # a mode picked for the voices also needs what the mentions fill (H3 reference: their pictures)
                roles = shot.roles() | {s.role for s in mode.medias if s.required or s.min}
                out += [PlannedJob(spec.id, mode.id, self._params(inp, spec, mode, shot, reg), tuple(sorted(roles)),
                                   key=shot.key, label=called(shot.prompt))] * inp.takes
            if self._voiced_after(inp, spec, shot, reg):
                lines = _lines(shot)
                voice = reg.models[inp.voice_model]
                lip = reg.models[inp.lipsync_model_id]
                found = take_lipsync(lip)
                assert found is not None
                lip_mode, remake = found
                for line in lines:
                    mode, params, media = _speech(voice, line)
                    out.append(PlannedJob(voice.id, mode.id, params, tuple(m["role"] for m in media),
                                          prompt_chars=len(line.text), key=shot.key,
                                          media=tuple((m["role"], m["asset_id"]) for m in media)))
                speech = sum(len(x.text) for x in lines) / CHARS_PER_SECOND + LINE_GAP_S * (len(lines) - 1)
                take = (("input_video", str(shot.take_asset_id)),) if shot.take_asset_id else ()
                out += [PlannedJob(lip.id, lip_mode.id, {}, ("character_image", "input_audio"), planned_seconds=(
                    ("input_audio", max(seconds, speech)),), key=shot.key) if remake else
                    PlannedJob(lip.id, lip_mode.id, {}, ("input_video", "input_audio"), media=take, planned_seconds=(
                        *(() if take else (("input_video", seconds),)), ("input_audio", max(1.0, speech))), key=shot.key)] * (
                            1 if shot.take_asset_id else inp.takes)
        return out

    def plan(self, inp: CinemaTakesInput, settled: Settled, reg: Registry) -> list[StepSpec]:
        spec = reg.models[inp.model_id]
        specs: list[StepSpec] = []
        for shot in inp.shots:
            if shot.take_asset_id:
                specs += self._dialogue_steps(inp, shot, settled, reg)
                continue
            start: str | None = str(shot.start_asset_id) if shot.start_asset_id else None
            deps: tuple[str, ...] = ()
            source = str(shot.continue_from_asset_id) if shot.continue_from_asset_id else None
            if shot.continue_from and not source:
                # wait for every take of the shot it continues, then use the first good one (by take number), so
                # the choice never changes as late takes come in
                keys = tuple(take_key(shot.continue_from, n) for n in range(1, inp.takes + 1))
                if not all(k in settled for k in keys):
                    continue
                first = next((ok(settled, k) for k in keys if ok(settled, k)), None)
                if first is None:
                    continue  # nothing to continue from; reported in the result
                source, deps = first["asset_id"], keys
            if source:
                specs.append(StepSpec(chain_key(shot.key), StepKind.local, f"Last frame before {shot.key}",
                                      {"op": "last_frame", "asset_id": source}, deps))
                frame = ok(settled, chain_key(shot.key))
                if frame is None:
                    continue
                start, deps = frame["asset_id"], (chain_key(shot.key),)
            media = [{"role": "start_image", "asset_id": start}] if start else []
            if shot.end_asset_id:
                media.append({"role": "end_image", "asset_id": str(shot.end_asset_id)})
            mode = self._mode(inp, spec, shot)
            assert mode is not None
            # voiced afterwards on a model that speaks: filmed without the lines, so it says nothing of its own
            silent = self._voiced_after(inp, spec, shot, reg) and self._speaks(spec, mode, dict(inp.params), reg)
            direction = shot.direction
            if silent and direction:
                direction = {k: v for k, v in direction.items() if k != "dialogue"}
            for n in range(1, inp.takes + 1):
                specs.append(StepSpec(take_key(shot.key, n), StepKind.generate, f"{shot.key} take {n}", {
                    "model_id": spec.id, "mode": mode.id, "prompt": shot.prompt, "media": media,
                    "params": self._params(inp, spec, mode, shot, reg), "direction": direction,
                    "project_id": str(inp.project_id), "shot_key": shot.key, "take": n,
                }, deps, optional=True))
            if self._voiced_after(inp, spec, shot, reg):
                specs += self._dialogue_steps(inp, shot, settled, reg)
        return specs

    def _dialogue_steps(self, inp: CinemaTakesInput, shot: TakeShot, settled: Settled,
                        reg: Registry) -> list[StepSpec]:
        """Each line voiced, the lines joined into one track, and each take (or the one they're said over) lip-synced
        to it, as a new take."""
        lines = _lines(shot)
        voice = reg.models[inp.voice_model]
        pid = str(inp.project_id)
        keys = [line_key(shot.key, k) for k in range(1, len(lines) + 1)]
        specs = []
        for k, (key, line) in enumerate(zip(keys, lines, strict=True), 1):
            mode, params, media = _speech(voice, line)
            specs.append(StepSpec(key, StepKind.generate, f"{shot.key} line {k}: {line.text[:40]}", {
                "model_id": voice.id, "mode": mode.id, "prompt": line.text, "params": params,
                **({"media": media} if media else {}), "project_id": pid}, optional=True))  # earlier plans unchanged
        voiced = [ok(settled, k) for k in keys]
        if not all(voiced):
            return specs
        lip = reg.models[inp.lipsync_model_id]
        found = take_lipsync(lip)
        assert found is not None
        lip_mode, remake = found
        # a remake is as long as the speech it's given: silence after the lines keeps it as long as the shot
        pad = {"pad_to": shot.take_seconds or float(shot.duration or 5)} if remake else {}
        specs.append(StepSpec(track_key(shot.key), StepKind.local, f"{shot.key} dialogue", {
            "op": "join_audio", "asset_ids": [v["asset_id"] for v in voiced if v], "gap": LINE_GAP_S,
            "shot_key": shot.key, "title": f"Dialogue: {lines[0].text[:60]}", **pad}, tuple(keys)))
        track = ok(settled, track_key(shot.key))
        if track is None:
            return specs
        over = {"asset_id": str(shot.take_asset_id)} if shot.take_asset_id else None
        for n in range(1, (1 if over else inp.takes) + 1):
            take = over or ok(settled, take_key(shot.key, n))
            if take is None:
                continue
            source = {"role": "input_video", "asset_id": take["asset_id"]}
            deps: tuple[str, ...] = () if over else (take_key(shot.key, n),)
            if remake:
                specs.append(StepSpec(face_key(shot.key, n), StepKind.local, f"{shot.key} take {n}: first frame",
                                      {"op": "first_frame", "asset_id": take["asset_id"]}, deps))
                frame = ok(settled, face_key(shot.key, n))
                if frame is None:
                    continue
                source, deps = {"role": "character_image", "asset_id": frame["asset_id"]}, (face_key(shot.key, n),)
            specs.append(StepSpec(lip_key(shot.key, n), StepKind.generate, f"{shot.key} take {n}: lip sync", {
                "model_id": lip.id, "mode": lip_mode.id, "prompt": "" if lip_mode.prompt == "none" else shot.prompt,
                "params": {}, "media": [source, {"role": "input_audio", "asset_id": track["asset_id"]}],
                "project_id": pid, "shot_key": shot.key}, (*deps, track_key(shot.key)), optional=True))
        return specs

    def result(self, inp: CinemaTakesInput, settled: Settled) -> dict[str, Any] | None:
        out: dict[str, list[str]] = {}
        voiced: dict[str, list[str]] = {}
        for shot in inp.shots:
            if shot.take_asset_id:
                said = ok(settled, lip_key(shot.key, 1))
                out[shot.key] = [said["asset_id"]] if said else []
                continue
            keys = [take_key(shot.key, n) for n in range(1, inp.takes + 1)]
            if not all(k in settled for k in keys):
                # a chained shot whose source made no take can't be filmed, nor anything chained from it: missing
                if shot.continue_from in out and not out[shot.continue_from]:
                    out[shot.key] = []
                    continue
                return None
            out[shot.key] = [settled[k]["asset_id"] for k in keys if ok(settled, k)]
            # the engine finishes a run only once every planned step is done, dialogue steps included
            lips = [ok(settled, lip_key(shot.key, n)) for n in range(1, inp.takes + 1)]
            if any(lips):
                voiced[shot.key] = [x["asset_id"] for x in lips if x]
        return {"takes": out, **({"lip_synced": voiced} if voiced else {})}

    def failure(self, inp: CinemaTakesInput, settled: Settled) -> str | None:
        result = self.result(inp, settled)
        if result is not None and not any(result["takes"].values()):
            return "No take came out. Check each take's error and try again."
        return None


# ---------------------------------------------------------------- finish


FILLED = "Filled in when the run starts"


class DraftTake(BaseModel):
    shot_key: str = Field(pattern=KEY)
    take_asset_id: uuid.UUID = Field(description="A draft of the shot, or one its lines were lip-synced onto")
    draft_asset_id: uuid.UUID | None = Field(None, description=f"{FILLED}: the draft itself")
    finished_asset_id: uuid.UUID | None = Field(None, description=f"{FILLED}: the clip in full, when there is one already")
    model_id: str | None = Field(None, description=f"{FILLED}: the model that made it")
    prompt: str = Field("", description=f"{FILLED}: its words")
    seconds: float | None = Field(None, description=f"{FILLED}: its length")
    lipsync: dict[str, Any] | None = Field(None, description=f"{FILLED}: the lip sync it had, made again over the "
                                                             "finished clip (model_id, mode, params, audio)")


class CinemaFinishInput(BaseModel):
    project_id: uuid.UUID
    takes: list[DraftTake] = Field(min_length=1, max_length=MAX_RUN_SHOTS)

    @model_validator(mode="after")
    def _one_a_shot(self) -> CinemaFinishInput:
        if min(len({t.shot_key for t in self.takes}), len({t.take_asset_id for t in self.takes})) < len(self.takes):
            raise ValueError("finish one take of a shot at a time, and each take once")
        return self


def finish_key(shot: str) -> str:
    return f"finish[{shot}]"


class CinemaFinishRecipe(Recipe):
    id = "cinema_finish"
    name = "Finish drafts"
    summary = ("Make drafts of a film's shots in full: the same clips, each as a new take of its shot. Lines lip-synced "
               "onto a draft go over the finished clip again.")
    Input = CinemaFinishInput

    def title(self, inp: CinemaFinishInput) -> str:
        return "Finish a draft" if len(inp.takes) == 1 else f"Finish {len(inp.takes)} drafts"

    async def resolve(self, session: AsyncSession, user_id: uuid.UUID, inp: CinemaFinishInput,
                      reg: Registry) -> CinemaFinishInput:
        async def filled(t: DraftTake) -> DraftTake:
            clip, lipsync = await session.get(Asset, t.take_asset_id), None
            if clip is not None and clip.generation_id and not (clip.metadata_ or {}).get("draft"):
                made = await session.get(Generation, clip.generation_id)
                given = {m["role"]: m["asset_id"] for m in (made.request.get("media") or [])} if made else {}
                if made and {"input_video", "input_audio"} <= given.keys():
                    lipsync = {"model_id": made.model_id, "mode": made.mode, "params": made.request.get("params") or {},
                               "audio": given["input_audio"]}
                    clip = await session.get(Asset, uuid.UUID(given["input_video"]))
            meta = (clip.metadata_ or {}) if clip is not None and clip.user_id == user_id else {}
            draft = clip if meta.get("draft") else None
            made = await finish_of(session, user_id, str(draft.id)) if draft else None
            return t.model_copy(update={
                "draft_asset_id": draft.id if draft else None, "model_id": meta.get("model_id") if draft else None,
                "finished_asset_id": made[1].id if made and made[1] else None,
                "prompt": meta.get("prompt") or "", "seconds": (draft.duration_ms or 0) / 1000 if draft else None,
                "lipsync": lipsync if draft else None})

        return inp.model_copy(update={"takes": [await filled(t) for t in inp.takes]})

    @staticmethod
    def _mode(t: DraftTake, reg: Registry) -> Mode | None:
        spec = reg.model(t.model_id or "")
        return mode_with_op(spec, "finish") if spec else None

    def validate(self, inp: CinemaFinishInput, reg: Registry) -> list[str]:
        errors = []
        for t in inp.takes:
            name, lip = called(t.prompt) if t.prompt.strip() else "that take", reg.model((t.lipsync or {}).get("model_id", ""))
            if self._mode(t, reg) is None:
                errors.append(f"{name} isn't a draft, so there's nothing to finish")
            elif t.finished_asset_id and not t.lipsync:
                errors.append(f"{name} is finished already: it's among its shot's takes")
            elif t.lipsync and (lip is None or lip.mode(t.lipsync["mode"]) is None):
                errors.append(f"the model that lip-synced {name} is gone: finish the take under it, then say the lines over it")
        return errors

    def jobs(self, inp: CinemaFinishInput, reg: Registry) -> list[PlannedJob]:
        out = []
        for t in inp.takes:
            mode, label = self._mode(t, reg), called(t.prompt)
            assert mode is not None and t.model_id is not None
            if t.finished_asset_id is None and self._finish(inp, t) == finish_key(t.shot_key):
                out.append(PlannedJob(t.model_id, mode.id, {}, ("draft",), media=(("draft", str(t.draft_asset_id)),),
                                      key=t.shot_key, label=label))
            if lip := t.lipsync:
                out.append(PlannedJob(lip["model_id"], lip["mode"], lip["params"], ("input_video", "input_audio"),
                                      media=(("input_audio", lip["audio"]),), planned_seconds=(("input_video", t.seconds or 5),),
                                      key=t.shot_key, label=label))
        return out

    def plan(self, inp: CinemaFinishInput, settled: Settled, reg: Registry) -> list[StepSpec]:
        specs = []
        for t in inp.takes:
            mode, tags = self._mode(t, reg), {"project_id": str(inp.project_id), "shot_key": t.shot_key}
            assert mode is not None
            finish = self._finish(inp, t)
            # sent without words: they're the draft's, so a refused one can't be worded anew and paid for again
            if t.finished_asset_id is None and finish == finish_key(t.shot_key):
                specs.append(StepSpec(finish, StepKind.generate, f"Finish: {t.prompt[:60]}", {
                    "model_id": t.model_id, "mode": mode.id, "prompt": "", "params": {},
                    "media": [{"role": "draft", "asset_id": str(t.draft_asset_id)}], **tags}, optional=True))
            full = self._full(inp, t, settled)
            if (lip := t.lipsync) and full is not None:
                specs.append(StepSpec(lip_key(t.shot_key, 1), StepKind.generate, f"{t.shot_key}: lip sync", {
                    "model_id": lip["model_id"], "mode": lip["mode"], "prompt": "", "params": lip["params"],
                    "media": [{"role": "input_video", "asset_id": full},
                              {"role": "input_audio", "asset_id": lip["audio"]}], **tags},
                    () if t.finished_asset_id else (finish,), optional=True))
        return specs

    @staticmethod
    def _finish(inp: CinemaFinishInput, t: DraftTake) -> str:
        """The step that finishes a take's draft: one for all the shots that say other lines over it. The clip is a take of
        the shot that plays the draft itself, else of the first."""
        same = [o for o in inp.takes if o.draft_asset_id == t.draft_asset_id]
        return finish_key(min(same, key=lambda o: o.lipsync is not None).shot_key)

    def _full(self, inp: CinemaFinishInput, t: DraftTake, settled: Settled) -> str | None:
        """The clip in full: made before this run, or by it."""
        done = ok(settled, self._finish(inp, t))
        return str(t.finished_asset_id) if t.finished_asset_id else done["asset_id"] if done else None

    def result(self, inp: CinemaFinishInput, settled: Settled) -> dict[str, Any] | None:
        out: dict[str, list[str]] = {}
        for t in inp.takes:
            last = lip_key(t.shot_key, 1) if t.lipsync and self._full(inp, t, settled) else self._finish(inp, t)
            if last not in settled:
                return None
            done = ok(settled, last)
            out[t.shot_key] = [done["asset_id"]] if done else []
        return {"takes": out}

    def failure(self, inp: CinemaFinishInput, settled: Settled) -> str | None:
        result = self.result(inp, settled)
        if result is not None and not any(result["takes"].values()):
            return "No draft could be finished. Check each take's error and try again."
        return None


# ---------------------------------------------------------------- export


class CutClip(BaseModel):
    asset_id: uuid.UUID
    trim_in: float = Field(0.0, ge=0)
    trim_out: float | None = Field(None, gt=0)
    transition: Transition = "cut"
    volume: float = Field(1.0, ge=0, le=2, description="The take's own sound; 0 when its dialogue is on a track")
    # with every slider at its end on the shot and on the film, a share comes to 87
    grade: list[Annotated[float, Field(ge=-100, le=100)]] | None = Field(
        None, min_length=12, max_length=12, description="Its colours: a row each for red, green and blue, of its share of "
                                                        "the three and an offset")


class CutCard(BaseModel):
    text: str = Field(min_length=1, max_length=200)
    subtext: str = Field("", max_length=200)
    duration: float = Field(3.0, ge=0.5, le=20)
    background: str = Field("#0d0e10", pattern=r"^#[0-9a-fA-F]{6}$")
    color: str = Field("#f2efe8", pattern=r"^#[0-9a-fA-F]{6}$")
    transition: Transition = "fade"


class CutEntry(BaseModel):
    """One item on the picture track: a take or a title card."""

    take: CutClip | None = None
    card: CutCard | None = None

    @model_validator(mode="after")
    def _one(self) -> CutEntry:
        if (self.take is None) == (self.card is None):
            raise ValueError("each item is either a take or a title card")
        return self


class CutSound(BaseModel):
    asset_id: uuid.UUID
    track: Literal["dialogue", "music", "sfx"]
    start: float = Field(0.0, ge=0, le=3600)
    trim_in: float = Field(0.0, ge=0)
    length: float | None = Field(None, gt=0)
    volume: float = Field(1.0, ge=0, le=2)
    fade_in: float = Field(0.0, ge=0, le=10)
    fade_out: float = Field(0.0, ge=0, le=10)


class CinemaExportInput(BaseModel):
    project_id: uuid.UUID
    title: str = Field("Cut", max_length=200)
    items: list[CutEntry] = Field(default_factory=list, max_length=200)
    audio: list[CutSound] = Field(default_factory=list, max_length=100)
    texts: list[FilmText] = Field(default_factory=list, max_length=100)
    subtitles: Literal["burn", "file"] | None = Field(None, description="burn: on the picture too, beside a clean version")
    speech: list[Spoken] = Field(default_factory=list, max_length=300, description="What the subtitles say, and when")
    fade_seconds: float = Field(0.5, ge=0.1, le=2.0)
    duck_music: bool = Field(True, description="Lower the music while dialogue plays")
    aspect_ratio: str | None = Field(None, pattern=r"^[1-9]\d?:[1-9]\d?$", description="The film's shape, as 16:9; its "
                                                                                      "first take's when empty")

    @model_validator(mode="before")
    @classmethod
    def _clips_as_items(cls, data: Any) -> Any:
        """Exports used to send only `clips` (takes)."""
        if isinstance(data, dict) and data.get("clips") and not data.get("items"):
            data = {**data, "items": [{"take": c} for c in data["clips"]]}
            data.pop("clips")
        return data

    @model_validator(mode="after")
    def _something(self) -> CinemaExportInput:
        if not self.items:
            raise ValueError("the cut needs at least one take or title card")
        return self


class CinemaExportRecipe(Recipe):
    id = "cinema_export"
    name = "Export the cut"
    summary = "The picked takes and title cards in order, trimmed and joined, with words, dialogue, music and SFX."
    Input = CinemaExportInput

    def title(self, inp: CinemaExportInput) -> str:
        return f"Cut: {inp.title}"

    def jobs(self, inp: CinemaExportInput, reg: Registry) -> list[PlannedJob]:
        return []

    def plan(self, inp: CinemaExportInput, settled: Settled, reg: Registry) -> list[StepSpec]:
        burn = inp.subtitles == "burn"
        specs = [StepSpec("cut", StepKind.local, "Cut the film", {
            "op": "timeline_cut", "title": inp.title, "fade_seconds": inp.fade_seconds, "duck_music": inp.duck_music,
            "items": [e.model_dump(mode="json", exclude_none=True) for e in inp.items],
            "audio": [a.model_dump(mode="json") for a in inp.audio],
            **({"aspect_ratio": inp.aspect_ratio} if inp.aspect_ratio else {}),  # earlier exports unchanged
            **({"texts": [t.model_dump(mode="json") for t in inp.texts], "subtitled": burn} if inp.texts else {})})]
        cut = ok(settled, "cut")
        if cut and inp.subtitles:
            specs += burn_in("Put the subtitles on" if burn else "Write the captions file", cut["asset_id"], {
                "speech": [s.model_dump(mode="json") for s in inp.speech], "burn": burn}, "", style="", title=inp.title)
        return specs

    def result(self, inp: CinemaExportInput, settled: Settled) -> dict[str, Any] | None:
        cut, film = ok(settled, "cut"), finished_video(settled, True) if inp.subtitles else {}
        return ({"asset_id": cut["asset_id"], "duration_ms": cut.get("duration_ms"), "frames": cut.get("frames"), **film}
                if cut and film is not None else None)


# ---------------------------------------------------------------- a scene in one take (multi-shot)


def scene_take_key(scene: str, n: int) -> str:
    return f"scene[{scene}:{n}]"


def split_key(scene: str, n: int) -> str:
    return f"split[{scene}:{n}]"


class SceneShot(BaseModel):
    key: str = Field(pattern=KEY)
    prompt: str = Field(min_length=1, max_length=2000)
    direction: Direction = None
    duration: float = Field(ge=1, le=30)


class CinemaSceneInput(BaseModel):
    project_id: uuid.UUID
    model_id: str
    params: dict[str, Any] = {}
    takes: int = Field(1, ge=1, le=4)
    scene_key: str = Field(pattern=KEY)
    shots: list[SceneShot] = Field(min_length=2, max_length=8)
    start_asset_id: uuid.UUID | None = Field(None, description="The first shot's picked hero frame")
    dialogue_voices: Literal["characters", "model"] = "characters"  # as for cinema_takes


class CinemaSceneRecipe(Recipe):
    id = "cinema_scene"
    name = "Film a scene in one take"
    summary = "The scene's shots rendered as one multi-shot take, then cut back into a take per shot."
    Input = CinemaSceneInput

    def title(self, inp: CinemaSceneInput) -> str:
        return f"Scene in one take: {len(inp.shots)} shots"

    def _mode(self, inp: CinemaSceneInput, spec: ModelSpec) -> Mode | None:
        return multi_shot_mode(spec, frame=inp.start_asset_id is not None)

    async def resolve(self, session: AsyncSession, user_id: uuid.UUID, inp: CinemaSceneInput,
                      reg: Registry) -> CinemaSceneInput:
        # a speaker with a saved voice has a voice of their own, which the scene's one take may not keep
        return inp.model_copy(update={"shots": await fill_voices(session, user_id, inp.shots, "eleven-v4")})

    def validate(self, inp: CinemaSceneInput, reg: Registry) -> list[str]:
        spec = reg.model(inp.model_id)
        if spec is None or spec.output_type != "video":
            return [f"{inp.model_id!r} is not a video model"]
        if self._mode(inp, spec) is None:
            frame = " from a hero frame" if inp.start_asset_id else ""
            return [f"{spec.name} can't film several shots in one take{frame}"]
        if (inp.dialogue_voices == "characters" and any(_voiced_lines(s) for s in inp.shots)
                and not all(takes_voices(spec, self._mode(inp, spec), s) for s in inp.shots if _voiced_lines(s))):
            return [f"{spec.name} would speak the scene's lines in its own voices. Film the shots one by one to keep "
                    "each character's voice, or let the model use its own voices (Film settings)."]
        return []

    def _params(self, inp: CinemaSceneInput, spec: ModelSpec, mode: Mode, reg: Registry) -> dict[str, Any]:
        params = {k: v for k, v in inp.params.items() if k != "duration"}  # the shots set the length
        if any(_lines(s) for s in inp.shots) and CinemaTakesRecipe._speaks(spec, mode, params, reg):
            params = with_param(spec, mode.id, params, "generate_audio", True)  # spoken lines need the sound on
        name = next((p.name for p in spec.params_for(mode.id) if p.type == "shots"), "shots")
        return {**fit_size(spec, mode.id, params), name: [{"prompt": s.prompt, "duration": s.duration,
                                  **({"direction": s.direction} if s.direction else {})} for s in inp.shots]}

    def jobs(self, inp: CinemaSceneInput, reg: Registry) -> list[PlannedJob]:
        spec = reg.models[inp.model_id]
        mode = self._mode(inp, spec)
        assert mode is not None
        roles = ("start_image",) if inp.start_asset_id else ()
        return [PlannedJob(spec.id, mode.id, self._params(inp, spec, mode, reg), roles)] * inp.takes

    def plan(self, inp: CinemaSceneInput, settled: Settled, reg: Registry) -> list[StepSpec]:
        spec = reg.models[inp.model_id]
        mode = self._mode(inp, spec)
        assert mode is not None
        media = [{"role": "start_image", "asset_id": str(inp.start_asset_id)}] if inp.start_asset_id else []
        specs: list[StepSpec] = []
        for n in range(1, inp.takes + 1):
            key = scene_take_key(inp.scene_key, n)
            # the whole take belongs to the scene, not one shot; its pieces become the shots' takes
            specs.append(StepSpec(key, StepKind.generate, f"Scene take {n}", {
                "model_id": spec.id, "mode": mode.id, "prompt": "", "media": media,
                "params": self._params(inp, spec, mode, reg), "project_id": str(inp.project_id), "take": n,
            }, optional=True))
            take = ok(settled, key)
            if take is not None:
                specs.append(StepSpec(split_key(inp.scene_key, n), StepKind.local, f"Cut scene take {n} into shots", {
                    "op": "split_shots", "asset_id": take["asset_id"], "project_id": str(inp.project_id),
                    "scene_key": inp.scene_key,
                    "shots": [{"key": s.key, "duration": s.duration, "prompt": s.prompt} for s in inp.shots],
                }, (key,)))
        return specs

    def result(self, inp: CinemaSceneInput, settled: Settled) -> dict[str, Any] | None:
        out: dict[str, list[str]] = {s.key: [] for s in inp.shots}
        scenes = []
        for n in range(1, inp.takes + 1):
            key = scene_take_key(inp.scene_key, n)
            if key not in settled:
                return None
            if not ok(settled, key):
                continue
            split = ok(settled, split_key(inp.scene_key, n))
            if split is None:
                return None
            scenes.append(settled[key]["asset_id"])
            for shot_key, asset_id in split["assets"].items():
                out[shot_key].append(asset_id)
        return {"takes": out, "scene_takes": scenes}

    def failure(self, inp: CinemaSceneInput, settled: Settled) -> str | None:
        result = self.result(inp, settled)
        if result is not None and not result["scene_takes"]:
            return "No take of the scene came out. Check each take's error and try again."
        return None


# ---------------------------------------------------------------- extend a take


EDGE = 1 / 24  # the frame two joined clips share, dropped from one of them


class CinemaExtendInput(BaseModel):
    project_id: uuid.UUID
    shot_key: str = Field(pattern=KEY)
    take_asset_id: uuid.UUID
    side: Literal["after", "before"] = Field("after", description="Continue past the end, or lead into the start")
    prompt: str = Field(min_length=1, max_length=2000, description="What happens in the new part")
    direction: dict[str, Any] | None = None
    model_id: str
    params: dict[str, Any] = {}
    duration: int = Field(5, ge=1, le=15)
    image_model_id: str = Field("nano-banana-3", description="Before: draws the frame the new part starts on")


def lead_frame_prompt(prompt: str) -> str:
    return (f"The same scene a few moments earlier: {prompt.strip().rstrip('.')}. Keep the same people, place, "
            "light and style as the reference frame.")


class CinemaExtendRecipe(Recipe):
    id = "cinema_extend"
    name = "Extend a take"
    summary = "More of a shot: continue from its last frame, or lead into its first, joined into a new take."
    Input = CinemaExtendInput

    def title(self, inp: CinemaExtendInput) -> str:
        return f"{'Continue' if inp.side == 'after' else 'Lead into'} a take: {inp.prompt[:60]}"

    def validate(self, inp: CinemaExtendInput, reg: Registry) -> list[str]:
        spec = reg.model(inp.model_id)
        if spec is None or spec.output_type != "video":
            return [f"{inp.model_id!r} is not a video model"]
        if inp.side == "after" and start_frame_mode(spec) is None:
            return [f"{spec.name} can't start from a frame, so it can't continue a take"]
        if inp.side == "before":
            image = reg.model(inp.image_model_id)
            if bridge_mode(spec) is None:
                return [f"{spec.name} can't end on a chosen frame, so it can't lead into a take; "
                        "pick a model with start and end frames"]
            if image is None or image.output_type != "image" or ref_mode(image) is None:
                return [f"{inp.image_model_id!r} can't draw a frame from a reference picture"]
        return []

    def _video(self, inp: CinemaExtendInput, spec: ModelSpec) -> tuple[Mode, dict[str, Any]]:
        mode = start_frame_mode(spec) if inp.side == "after" else bridge_mode(spec)
        assert mode is not None
        length = fit_duration(spec, mode.id, inp.duration)
        return mode, fit_size(spec, mode.id, with_param(spec, mode.id, dict(inp.params), "duration", length))

    def jobs(self, inp: CinemaExtendInput, reg: Registry) -> list[PlannedJob]:
        spec = reg.models[inp.model_id]
        mode, params = self._video(inp, spec)
        if inp.side == "after":
            return [PlannedJob(spec.id, mode.id, params, ("start_image",), prompt_chars=len(inp.prompt))]
        image = reg.models[inp.image_model_id]
        img_mode, role = ref_image(image)
        return [PlannedJob(image.id, img_mode.id, {}, (role,), prompt_chars=len(lead_frame_prompt(inp.prompt))),
                PlannedJob(spec.id, mode.id, params, ("start_image", "end_image"), prompt_chars=len(inp.prompt))]

    def plan(self, inp: CinemaExtendInput, settled: Settled, reg: Registry) -> list[StepSpec]:
        spec = reg.models[inp.model_id]
        mode, params = self._video(inp, spec)
        take, pid = str(inp.take_asset_id), str(inp.project_id)
        common = {"project_id": pid, "shot_key": inp.shot_key, "prompt": inp.prompt}
        op = "last_frame" if inp.side == "after" else "first_frame"
        label = "Last frame of the take" if inp.side == "after" else "First frame of the take"
        specs = [StepSpec("edge", StepKind.local, label, {"op": op, "asset_id": take})]
        edge = ok(settled, "edge")
        if edge is None:
            return specs
        # the new part is made for the project but isn't a take of the shot by itself; the joined clip is
        video_step = {"model_id": spec.id, "mode": mode.id, "prompt": inp.prompt, "params": params,
                      "direction": inp.direction, "project_id": pid}
        if inp.side == "after":
            specs.append(StepSpec("more", StepKind.generate, "What happens next",
                                  {**video_step, "media": [{"role": "start_image", "asset_id": edge["asset_id"]}]},
                                  ("edge",)))
            more = ok(settled, "more")
            if more is not None:
                specs.append(StepSpec("join", StepKind.local, "Join into a longer take", {
                    "op": "join_takes", **common, "made_by": "extend_after", "parent_asset_id": take,
                    "clips": [{"asset_id": take}, {"asset_id": more["asset_id"], "trim_in": EDGE}]}, ("more",)))
            return specs

        image = reg.models[inp.image_model_id]
        img_mode, role = ref_image(image)
        specs.append(StepSpec("lead_frame", StepKind.generate, "The frame it starts on", {
            "model_id": image.id, "mode": img_mode.id, "prompt": lead_frame_prompt(inp.prompt),
            "media": [{"role": role, "asset_id": edge["asset_id"]}],
            "params": with_param(image, img_mode.id, {}, "aspect_ratio", inp.params.get("aspect_ratio")),
            "project_id": pid}, ("edge",)))
        start = ok(settled, "lead_frame")
        if start is None:
            return specs
        first = (start.get("asset_ids") or [start["asset_id"]])[0]
        specs.append(StepSpec("lead", StepKind.generate, "What happens just before", {
            **video_step, "media": [{"role": "start_image", "asset_id": first},
                                    {"role": "end_image", "asset_id": edge["asset_id"]}]}, ("lead_frame",)))
        lead = ok(settled, "lead")
        if lead is not None:
            seconds = (lead.get("duration_ms") or inp.duration * 1000) / 1000
            specs.append(StepSpec("join", StepKind.local, "Join into a longer take", {
                "op": "join_takes", **common, "made_by": "extend_before", "parent_asset_id": take,
                "clips": [{"asset_id": lead["asset_id"], "trim_out": max(EDGE, seconds - EDGE)}, {"asset_id": take}],
            }, ("lead",)))
        return specs

    def result(self, inp: CinemaExtendInput, settled: Settled) -> dict[str, Any] | None:
        join = ok(settled, "join")
        return {"asset_id": join["asset_id"], "duration_ms": join.get("duration_ms")} if join else None


# ---------------------------------------------------------------- edit a take


class CinemaEditInput(BaseModel):
    project_id: uuid.UUID
    shot_key: str = Field(pattern=KEY)
    take_asset_id: uuid.UUID
    model_id: str = Field(description="An Edit Video model, or one that adds sound")
    prompt: str = Field("", max_length=2000, description="What to change, or what it should sound like")
    params: dict[str, Any] = {}
    reference_asset_ids: list[uuid.UUID] = Field(default_factory=list, max_length=4)
    start_s: float | None = Field(None, ge=0, description="Change only one moment of the take: from this second...")
    end_s: float | None = Field(None, gt=0, description="...to this one. The rest of it, and its sound, stay")
    frame_at: float | None = Field(None, ge=0, description="First redraw the frame at this second of the take. The run "
                                                           "stops for you to look at it; then the take follows it")
    image_model_id: str = Field("nano-banana-3", description="Redraws that frame")

    @property
    def moment(self) -> bool:
        return self.start_s is not None and self.end_s is not None


MIN_MOMENT = 1.0  # seconds


def changed_frame_prompt(prompt: str) -> str:
    return (f"{prompt.strip().rstrip('.')}. Change nothing else in this picture: the same people in the same poses, the "
            "same place, light and framing.")


class CinemaEditRecipe(Recipe):
    id = "cinema_edit"
    name = "Edit a take"
    summary = ("Change a take by instruction, all of it or one moment, or change one frame and have the rest follow it; "
               "or add sound to it. The result is a new take of the shot.")
    Input = CinemaEditInput

    def title(self, inp: CinemaEditInput) -> str:
        return f"Change a take: {inp.prompt[:60]}" if inp.prompt.strip() else "Add sound to a take"

    @staticmethod
    def _mode(inp: CinemaEditInput, spec: ModelSpec) -> Mode | None:
        if inp.frame_at is not None:
            return mode_with_op(spec, "frame_edit")
        return edit_mode(spec) or mode_with_op(spec, "add_sound")

    def validate(self, inp: CinemaEditInput, reg: Registry) -> list[str]:
        spec = reg.model(inp.model_id)
        mode = self._mode(inp, spec) if spec else None
        if spec is None or mode is None:
            return [f"{inp.model_id!r} can't make a clip follow a changed frame" if inp.frame_at is not None
                    else f"{inp.model_id!r} can't edit a clip by instruction, nor add sound to one"]
        errors = []
        if not inp.prompt.strip() and (mode.prompt == "required" or inp.frame_at is not None):
            errors.append("say what to change")
        if inp.reference_asset_ids and mode.slot("image_references") is None:
            errors.append(f"{spec.name} doesn't take reference pictures for an edit")
        if (inp.start_s is None) != (inp.end_s is None):
            errors.append("a moment needs both the second it starts at and the one it ends at")
        elif inp.moment and inp.end_s - inp.start_s < MIN_MOMENT:  # type: ignore[operator]
            errors.append(f"a moment is at least {MIN_MOMENT:g} s long")
        elif inp.moment and "add_sound" in mode.ops:
            errors.append("sound is added to a whole take, not to one moment of it")
        if inp.frame_at is not None:
            image = reg.model(inp.image_model_id)
            if image is None or image.output_type != "image" or ref_mode(image) is None:
                errors.append(f"{inp.image_model_id!r} can't draw a frame from a reference picture")
            if inp.moment and not inp.start_s <= inp.frame_at < inp.end_s:  # type: ignore[operator]
                errors.append("the frame has to be in the moment that changes")
        return errors

    def jobs(self, inp: CinemaEditInput, reg: Registry) -> list[PlannedJob]:
        spec = reg.models[inp.model_id]
        mode = self._mode(inp, spec)
        assert mode is not None
        jobs, roles = [], ["input_video", *(["image_references"] if inp.reference_asset_ids else [])]
        if inp.frame_at is not None:
            image = reg.models[inp.image_model_id]
            img_mode, role = ref_image(image)
            jobs.append(PlannedJob(image.id, img_mode.id, {}, (role,), prompt_chars=len(changed_frame_prompt(inp.prompt))))
            roles.append("edit_frame")
        part = (("input_video", inp.end_s - inp.start_s),) if inp.moment else ()  # type: ignore[operator]
        return [*jobs, PlannedJob(spec.id, mode.id, dict(inp.params), tuple(roles), prompt_chars=len(inp.prompt),
                                  media=(("input_video", str(inp.take_asset_id)),), planned_seconds=part)]

    def plan(self, inp: CinemaEditInput, settled: Settled, reg: Registry) -> list[StepSpec]:
        spec = reg.models[inp.model_id]
        mode = self._mode(inp, spec)
        assert mode is not None
        take, tags = str(inp.take_asset_id), {"project_id": str(inp.project_id), "shot_key": inp.shot_key}
        specs: list[StepSpec] = []
        clip, begins, deps = take, 0.0, ()
        if inp.moment:
            specs.append(StepSpec("part", StepKind.local, "The moment on its own", {
                "op": "cut_part", "asset_id": take, "start": inp.start_s, "end": inp.end_s}))
            part = ok(settled, "part")
            if part is None:
                return specs
            clip, begins, deps = part["asset_id"], part["start"], ("part",)

        prompt, params, frame = inp.prompt, dict(inp.params), []
        if inp.frame_at is not None:
            specs.append(StepSpec("frame", StepKind.local, "The frame to change", {
                "op": "frame_at", "asset_id": clip, "at": round(max(0.0, inp.frame_at - begins), 3)}, deps))
            was = ok(settled, "frame")
            if was is None:
                return specs
            image, asked = reg.models[inp.image_model_id], changed_frame_prompt(inp.prompt)
            img_mode, role = ref_image(image)
            specs.append(StepSpec("still", StepKind.generate, "The changed frame", {
                "model_id": image.id, "mode": img_mode.id, "prompt": asked, "params": keep_shape(image, was["aspect"]),
                "media": [{"role": role, "asset_id": was["asset_id"]}], "project_id": tags["project_id"]}, ("frame",)))
            still = ok(settled, "still")
            if still is None:
                return specs
            # before the stop, so what the take will cost is known at it
            specs.append(StepSpec("fitted", StepKind.local, "The changed frame at the take's size", {
                "op": "fit_picture", "asset_id": still["asset_id"], "to": clip}, ("still",)))
            look, held = look_first(settled, ("still",), ("fitted",), go="Change the take",
                                    label="Look at the changed frame before the take follows it")
            specs += look
            if held:
                return specs
            prompt = shown(still, asked, inp.prompt)  # the words it was drawn with, if they were changed at the stop
            params = with_param(spec, mode.id, params, "frame_at", was["at"])
            frame = [{"role": "edit_frame", "asset_id": settled["fitted"]["asset_id"]}]
            deps = ("fitted", "pictures")

        # an ordinary take of the shot, its input video its parent; a changed moment is one once it's back in the take
        specs.append(StepSpec("edit", StepKind.generate, f"Edit: {prompt[:60]}" if prompt.strip() else "Add sound", {
            "model_id": spec.id, "mode": mode.id, "prompt": prompt, "params": params,
            "media": [{"role": "input_video", "asset_id": clip},
                      *({"role": "image_references", "asset_id": str(a)} for a in inp.reference_asset_ids), *frame],
            **({"project_id": tags["project_id"]} if inp.moment else tags)}, deps))
        edit = ok(settled, "edit")
        if inp.moment and edit is not None:
            specs.append(StepSpec("join", StepKind.local, "Back into the take", {
                "op": "join_part", **tags, "prompt": prompt, "made_by": "moment_edit", "parent_asset_id": take,
                "asset_id": edit["asset_id"], "start": inp.start_s, "end": inp.end_s}, ("edit",)))
        return specs

    def result(self, inp: CinemaEditInput, settled: Settled) -> dict[str, Any] | None:
        done = ok(settled, "join" if inp.moment else "edit")
        return {"asset_id": done["asset_id"]} if done else None
