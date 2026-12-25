"""Claude steps, keyed by the step input's `op`. They run in the `pipeline.step` task like local steps, and
their ledger charges commit with the step."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.budget.guard import BudgetBlocked
from studio.characters.profile import profile_block
from studio.db.models import Asset, Element, ElementAsset, ElementKind, Generation, PipelineRun, PipelineStep
from studio.director.elements import UNATTACHED_VIEWS, worn
from studio.domain.enums import AssetStatus
from studio.faceless import series
from studio.faceless.catalog import Theme, get_catalog
from studio.faceless.writer import (
    WORDS_PER_MINUTE,
    OpenedPlan,
    block_seconds,
    plan_blocks,
    research,
    song_text,
    write_post,
    write_script,
    write_song,
)
from studio.llm.client import LLMError, model_for, structured
from studio.media.assemble import GAP_S, TAIL_S
from studio.pipelines.ops import StepFailed
from studio.pipelines.recipes.faceless import FacelessInput, FacelessRecipe
from studio.pipelines.recipes.music_video import plan_shots, write_lyrics
from studio.pipelines.recipes.vlog import write_vlog
from studio.providers.mock import strip_tags
from studio.registry.loader import get_registry

LLMOp = Callable[[AsyncSession, PipelineRun, PipelineStep], Awaitable[dict[str, Any]]]
PACE_SAMPLES = 30  # a voice's latest narrations that measure its pace
MIN_PACE_WORDS = 60  # fewer words heard than this, and the usual pace is used


def _guarded(fn: LLMOp) -> LLMOp:
    async def run(session: AsyncSession, run: PipelineRun, step: PipelineStep) -> dict[str, Any]:
        try:
            return await fn(session, run, step)
        except LLMError as exc:
            raise StepFailed(exc.message) from exc
        except BudgetBlocked as exc:
            raise StepFailed(f"Claude wasn't called: {exc}") from exc

    return run


def _theme(theme_id: str) -> Theme:
    theme = get_catalog().theme(theme_id)
    if theme is None:
        raise StepFailed(f"unknown theme {theme_id!r}")
    return theme


async def faceless_research(session: AsyncSession, run: PipelineRun, step: PipelineStep) -> dict[str, Any]:
    inp = step.input
    res = await research(session, run.user_id, topic=inp["topic"], theme=_theme(inp["theme"]), language=inp["language"],
                         notes=inp["notes"], search=inp["search"], links=inp["links"])
    found = res.output.model_dump()
    return {"facts": found["text"], "sources": found["sources"], "unread": found["unread"], "model": res.model,
            "cost_usd": float(res.cost_usd)}


async def faceless_script(session: AsyncSession, run: PipelineRun, step: PipelineStep) -> dict[str, Any]:
    inp = step.input
    theme = _theme(inp["theme"])
    # a starring character is checked before the paid script, so a bad handle fails early
    element = await _star(session, run, inp["character"]) if inp.get("character") else None
    asked = FacelessInput.model_validate(run.input)
    voice = FacelessRecipe().voice_params(asked, get_registry(), theme)
    wpm = await voice_pace(session, run.user_id, asked.voice_model, voice.get("voice_id", ""))
    fmt, open_s = inp.get("format", "motion"), inp.get("open_seconds", 0)
    told = series.stories(await _earlier(session, run))
    res = await write_script(session, run.user_id, topic=inp["topic"], theme=theme, minutes=inp["minutes"],
                             language=inp.get("language", "English"), notes=inp.get("notes", ""),
                             star=element.name if element else "", fmt=fmt, wpm=wpm, open_s=open_s, earlier=told,
                             star_profile=profile_block(element.profile) if element else "", facts=inp.get("facts", ""))
    return {"title": res.output.title, "script": res.output.narration, "model": res.model,
            "cost_usd": float(res.cost_usd), "pace": pace(wpm, fmt, open_s)}


async def _earlier(session: AsyncSession, run: PipelineRun) -> list[series.Episode]:
    """The channel's episodes before this one. Read when the step runs, not planned into it: an episode made meanwhile
    redoes nothing."""
    channel = run.input.get("channel_id")
    return await series.earlier(session, run.user_id, channel, run) if channel else []


def pace(wpm: float, fmt: str, open_s: float) -> dict[str, float]:
    """What the script review needs to tell how long a script runs: the voice's pace, the cut's pauses and the opening
    before the first word."""
    return {"wpm": round(wpm, 1), "block_s": block_seconds(fmt), "gap_s": GAP_S, "tail_s": TAIL_S, "open_s": open_s}  # type: ignore[arg-type]


async def voice_pace(session: AsyncSession, user_id: uuid.UUID, model_id: str, voice_id: str) -> float:
    """Words a minute this voice really reads at, from its latest narrations (silences included, as the cut plays
    them); the usual pace until there are a few."""
    if not (model_id and voice_id):
        return WORDS_PER_MINUTE
    rows = (await session.execute(
        select(Asset.duration_ms, Asset.metadata_).join(Generation, Generation.id == Asset.generation_id).where(
            Generation.user_id == user_id, Generation.model_id == model_id,
            Generation.request["params"]["voice_id"].astext == voice_id, Asset.kind == "audio",
            Asset.status == AssetStatus.ready, Asset.duration_ms > 2000)
        .order_by(Asset.created_at.desc()).limit(PACE_SAMPLES))).all()
    words = sum(len((meta or {}).get("alignment", {}).get("words") or []) for _, meta in rows)
    seconds = sum(ms for ms, meta in rows if (meta or {}).get("alignment", {}).get("words")) / 1000
    return round(words / seconds * 60, 1) if words >= MIN_PACE_WORDS and seconds else WORDS_PER_MINUTE


async def faceless_plan(session: AsyncSession, run: PipelineRun, step: PipelineStep) -> dict[str, Any]:
    inp = step.input
    style = get_catalog().style(inp["style"])
    if style is None:
        raise StepFailed(f"unknown style {inp['style']!r}")
    element = await _star(session, run, inp["character"]) if inp.get("character") else None
    star, look = (element.name, (element.description or "").strip()) if element else ("", "")
    res = await plan_blocks(session, run.user_id, script=inp["script"], title=inp["title"], style=style,
                            fmt=inp["format"], star=star, star_look=look, open_s=inp.get("open_seconds", 0),
                            earlier=series.looks(await _earlier(session, run)))
    plan = res.output
    return {"summary": plan.summary, "world": plan.world, "roster": [r.model_dump() for r in plan.roster],
            **({"star": star, "star_look": look} if star else {}),
            **({"opening": plan.opening.model_dump()} if isinstance(plan, OpenedPlan) else {}),
            "blocks": [b.model_dump() for b in plan.blocks], "model": res.model, "cost_usd": float(res.cost_usd)}


async def faceless_song(session: AsyncSession, run: PipelineRun, step: PipelineStep) -> dict[str, Any]:
    inp = step.input
    res = await write_song(session, run.user_id, topic=inp["topic"], theme=_theme(inp["theme"]), minutes=inp["minutes"],
                           language=inp.get("language", "English"), notes=inp.get("notes", ""),
                           earlier=series.stories(await _earlier(session, run)), facts=inp.get("facts", ""))
    song = res.output
    return {"title": song.title, "script": song_text(song), "song": song.model_dump(), "model": res.model,
            "cost_usd": float(res.cost_usd)}


async def video_post(session: AsyncSession, run: PipelineRun, step: PipelineStep) -> dict[str, Any]:
    """What to post the finished video with (`recipes/common.py:post_step`)."""
    res = await write_post(session, run.user_id, title=step.input["title"], script=step.input["script"],
                           sources=step.input.get("sources", ()))
    return {**res.output.model_dump(), "model": res.model, "cost_usd": float(res.cost_usd)}


async def find_star(session: AsyncSession, user_id: uuid.UUID, slug: str) -> tuple[Element | None, str | None]:
    """The saved character a run stars, and what's wrong with it if it can't star: it must exist and have a
    picture."""
    element = (await session.execute(select(Element).where(
        Element.user_id == user_id, Element.slug == slug, Element.kind == ElementKind.character,
        Element.deleted_at.is_(None)))).scalar_one_or_none()
    if element is None:
        return None, f"there's no saved character called @{slug}"
    pictures = (await session.execute(select(func.count()).select_from(ElementAsset).join(
        Asset, Asset.id == ElementAsset.asset_id).where(
        ElementAsset.element_id == element.id, Asset.kind == "image", Asset.status == AssetStatus.ready,
        Asset.deleted_at.is_(None), ElementAsset.look.is_(None), ElementAsset.view.not_in(UNATTACHED_VIEWS),
    ))).scalar_one()  # only what a plain mention attaches: ready main pictures (no look's, no grid sheet)
    if not pictures:
        return None, f"@{slug} has no pictures yet; add one on the Characters page so their face carries through"
    return element, None


async def _star(session: AsyncSession, run: PipelineRun, slug: str) -> Element:
    """The saved character a run stars, checked before anything is drawn."""
    element, problem = await find_star(session, run.user_id, slug)
    if element is None:
        raise StepFailed(problem or f"@{slug} can't star")
    return element


async def vlog_script(session: AsyncSession, run: PipelineRun, step: PipelineStep) -> dict[str, Any]:
    inp = step.input
    name, profile = inp.get("name", ""), ""
    if inp.get("character"):
        star = await _star(session, run, inp["character"])
        name, profile = name or star.name, profile_block(star.profile)
    res = await write_vlog(session, run.user_id, idea=inp["idea"], shots=inp["shots"], name=name,
                           language=inp.get("language", "English"), notes=inp.get("notes", ""), profile=profile)
    return {"title": res.output.title, "shots": [s.model_dump() for s in res.output.shots], "model": res.model,
            "cost_usd": float(res.cost_usd)}


async def music_video_plan(session: AsyncSession, run: PipelineRun, step: PipelineStep) -> dict[str, Any]:
    inp = step.input
    if inp.get("character"):
        await _star(session, run, inp["character"])
    res = await plan_shots(session, run.user_id, sections=inp["sections"], idea=inp.get("idea", ""),
                           star=bool(inp.get("star")), brief=inp.get("brief", ""))
    return {"world": res.output.world, "shots": [s.model_dump() for s in res.output.shots], "model": res.model,
            "cost_usd": float(res.cost_usd)}


async def music_video_lyrics(session: AsyncSession, run: PipelineRun, step: PipelineStep) -> dict[str, Any]:
    inp = step.input
    res = await write_lyrics(session, run.user_id, brief=inp["brief"], style=inp.get("style", ""),
                             minutes=inp["minutes"], language=inp.get("language", "English"))
    return {"title": res.output.title, "song": res.output.model_dump(), "model": res.model,
            "cost_usd": float(res.cost_usd)}


class Reworded(BaseModel):
    prompts: list[str] = Field(description="Each prompt reworded, in the same order and number; one that shouldn't "
                                           "be made at all stays exactly as given")
    changed: str = Field(description="One short sentence on what you changed and why")


REWORD_SYSTEM = """A video or image model refused a request with a content-policy error. Most such refusals in this
studio are false positives: ordinary film scenes whose wording reads as more graphic than they are.

Reword each prompt so it shows the same scene, action, framing and mood with gentler wording: describe peril, injury,
weapons or conflict without graphic detail, drop real people's and brands' names, and avoid wording that could read
as sexual, as involving minors, or as drug or medical detail. Keep every @handle exactly as written, with the look
after its colon when it has one (@maya:winter), keep the language, stay within each prompt's character limit, and
don't add anything the scene didn't have. Return as many prompts as you were given, in order.

If a prompt asks for something that shouldn't be made at all, return it unchanged and say so."""


async def reword(session: AsyncSession, run: PipelineRun, prompts: list[str], reason: str) -> Reworded:
    """Gentler wordings of the prompts of a take a provider refused (one, or a multi-shot take's shots), each kept
    to its original's length (which the model already accepted) and @mentions. Fails when Claude changes nothing or
    drops a mention, so the step fails the way it would have without the second try."""
    listed = "\n\n".join(f"Prompt {i} (at most {len(p)} characters):\n{p}" for i, p in enumerate(prompts, 1))
    try:
        res = await structured(
            session, run.user_id, purpose="pipeline.reword", model=await model_for(session, run.user_id, "fast"),
            system=REWORD_SYSTEM, prompt=f"The refusal: {reason[:500]}\n\n{listed}", output=Reworded,
            # the mock drops its failure tags, so a test sees the second try succeed
            mock=lambda: Reworded(prompts=[f"{strip_tags(p)} Gently worded." for p in prompts], changed="mock"),
            effort="low", max_tokens=4000)
    except LLMError as exc:
        raise StepFailed(f"Claude couldn't reword it: {exc.message}") from exc
    except BudgetBlocked as exc:
        raise StepFailed(f"Claude wasn't called: {exc}") from exc
    out = res.output
    if len(out.prompts) != len(prompts):
        raise StepFailed(f"Claude returned {len(out.prompts)} prompts for {len(prompts)}")
    new = [_within(n.strip() or old, len(old)) for n, old in zip(out.prompts, prompts, strict=True)]
    if all(n == old.strip() for n, old in zip(new, prompts, strict=True)):
        raise StepFailed(f"Claude kept the prompt as it was: {out.changed}")
    for n, old in zip(new, prompts, strict=True):
        if missing := [m for m in worn(old) if m not in worn(n)]:  # a look dropped is a mention dropped
            raise StepFailed(f"the reworded prompt dropped {', '.join('@' + m for m in missing)}")
    return Reworded(prompts=new, changed=out.changed)


def _within(text: str, limit: int) -> str:
    """Cut a rewording that came back longer than its original at the last whole word that fits."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if text[limit].isspace() or " " not in cut:  # the limit falls between words (or inside the only one)
        return cut.rstrip(" ,;:")
    return cut[:cut.rfind(" ")].rstrip(" ,;:")


LLM_OPS: dict[str, LLMOp] = {
    "faceless_research": _guarded(faceless_research),
    "faceless_script": _guarded(faceless_script),
    "faceless_plan": _guarded(faceless_plan),
    "faceless_song": _guarded(faceless_song),
    "vlog_script": _guarded(vlog_script),
    "music_video_plan": _guarded(music_video_plan),
    "music_video_lyrics": _guarded(music_video_lyrics),
    "video_post": _guarded(video_post),
}
