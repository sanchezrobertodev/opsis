"""A film's subtitles, from the word timings its speech was made with: the Cut tab's preview asks for the same ones the
export writes, so neither listens to the film."""

from __future__ import annotations

import itertools
import math
import uuid

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.db.models import Asset, AssetLineage
from studio.director.compiler import MAX_LINES
from studio.media.captions import Cue, cues, film_look, fit_words, place_words
from studio.media.speech import LINE_GAP_S, Word


class Spoken(BaseModel):
    """What's said in the film for a while: a speech file, or the `lines` a take speaks itself. Nobody timed those, so
    their words are spread over it at a reading pace."""

    asset_id: uuid.UUID | None = None
    lines: list[str] = Field(default_factory=list, max_length=MAX_LINES)
    take_length: float | None = Field(None, gt=0, description="Seconds the take that speaks `lines` lasts in full; "
                                                              "`length` when empty")
    start: float = Field(0.0, ge=0, le=3600, description="Seconds into the film")
    trim_in: float = Field(0.0, ge=0)
    length: float | None = Field(None, gt=0, description="Seconds heard from trim_in; to its end when empty")


async def film_cues(session: AsyncSession, user_id: uuid.UUID, speech: list[Spoken], *,
                    tall: bool) -> tuple[list[Cue], int]:
    """The film's subtitles in order, and how many of its speech files came without their words (your own recordings)."""
    out: list[Cue] = []
    untimed = 0
    for s in speech:
        if s.asset_id is None:
            words = fit_words(" ".join(s.lines), s.take_length or s.length or 0)
        else:
            words = await _words(session, user_id, s.asset_id)
            untimed += not words
        end = s.trim_in + s.length if s.length else math.inf
        heard = [w for w in words if s.trim_in <= (w["start"] + w["end"]) / 2 < end]
        told = cues(place_words([heard], [s.start - s.trim_in]), max_chars=film_look(tall).max_chars)
        for c in told:  # a word cut through, or a caption held past its last one, doesn't show over the shots around it
            c.start, c.end = max(c.start, s.start), min(c.end, s.start + (s.length or math.inf))
        out += told
    out.sort(key=lambda c: c.start)
    for a, b in itertools.pairwise(out):  # held only until the next one, whoever says it
        a.end = min(a.end, max(b.start, a.words[-1]["end"]))
    return out, untimed


async def _words(session: AsyncSession, user_id: uuid.UUID, asset_id: uuid.UUID) -> list[Word]:
    """A speech file's words with their times: its own, or those of the lines it was joined from (`join_audio`)."""
    asset = await session.get(Asset, asset_id)
    if asset is None or asset.user_id != user_id:
        return []
    if own := _timed(asset):
        return own
    lines = (await session.execute(
        select(Asset).join(AssetLineage, AssetLineage.parent_asset_id == Asset.id)
        .where(AssetLineage.child_asset_id == asset.id, AssetLineage.relation.like("line_%"))
        .order_by(AssetLineage.relation))).scalars().all()
    starts, at = [], 0.0
    for line in lines:
        starts.append(at)
        at += (line.duration_ms or 0) / 1000 + LINE_GAP_S
    return place_words([_timed(line) for line in lines], starts)


def _timed(asset: Asset) -> list[Word]:
    return ((asset.metadata_ or {}).get("alignment") or {}).get("words") or []
