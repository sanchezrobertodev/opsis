"""What a channel's episodes so far tell Claude about the next one: what happened in each, so it isn't told again, and how
the people and places in the latest ones look, so they look the same when they come back."""

from __future__ import annotations

import textwrap
import uuid
from typing import Any, NamedTuple

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.db.models import PipelineRun, PipelineStep, RunStatus, StepStatus

TOLD = 20  # the latest episodes whose stories are told
SHOWN = 5  # and those whose people and places are


class Episode(NamedTuple):
    title: str
    summary: str
    world: str
    roster: list[dict[str, Any]]


async def earlier(session: AsyncSession, user_id: uuid.UUID, channel_id: str, run: PipelineRun | None = None) -> list[Episode]:
    """A channel's latest episodes that have their words, oldest first; for `run`, those before it. One that failed or was
    canceled before it had a video doesn't count, nor does an earlier go at the same topic (or links, without one): that's
    this episode, made again."""
    asked = [PipelineRun.user_id == user_id, PipelineRun.recipe == "faceless",
             PipelineRun.input["channel_id"].astext == channel_id,
             or_(PipelineRun.status.not_in([RunStatus.failed, RunStatus.canceled]),
                 PipelineRun.output["asset_id"].astext.is_not(None))]
    if run is not None:
        asked.append(PipelineRun.created_at < run.created_at)
        if topic := run.input.get("topic"):
            asked.append(PipelineRun.input["topic"].astext.is_distinct_from(topic))
        elif links := run.input.get("links"):
            asked.append(PipelineRun.input["links"].is_distinct_from(links))
    runs = (await session.execute(select(PipelineRun).where(*asked).order_by(PipelineRun.created_at.desc())
                                  .limit(TOLD))).scalars().all()
    steps = {(st.run_id, st.key): st.output for st in (await session.execute(select(PipelineStep).where(
        PipelineStep.run_id.in_([r.id for r in runs]), PipelineStep.key.in_(("script", "plan")),
        PipelineStep.status == StepStatus.succeeded))).scalars()}
    out = []
    for r in reversed(runs):
        written, plan = steps.get((r.id, "script"), {}), steps.get((r.id, "plan"), {})
        words = r.input.get("script") or written.get("script")
        if words:  # one planned before plans had a summary, or a song, is known by how its words start
            out.append(Episode(title=r.input.get("title") or written.get("title") or r.input.get("topic") or "Untitled",
                               summary=plan.get("summary") or textwrap.shorten(words, 200, placeholder="…"),
                               world=plan.get("world", ""), roster=plan.get("roster", [])))
    return out


def stories(episodes: list[Episode]) -> str:
    return "\n".join(f"- {e.title}: {e.summary}" for e in episodes)


def looks(episodes: list[Episode]) -> str:
    """The latest episode's world, and everyone and everything recurring as they last looked."""
    latest = [e for e in episodes if e.world][-SHOWN:]
    if not latest:
        return ""
    seen = {r["name"].lower(): r for e in latest for r in e.roster}
    return "\n".join([f"World: {latest[-1].world}", *(f"- {r['name']} ({r['kind']}): {r['look']}" for r in seen.values())])
