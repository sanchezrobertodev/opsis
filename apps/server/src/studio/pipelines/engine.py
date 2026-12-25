"""Pipeline engine: reconcile a run's stored steps with its recipe's plan, and start whatever is ready.

`advance(run_id)` is the only thing that moves a run forward. It runs as a procrastinate job (one at a time
per run) whenever something may have changed: a run starts, a step's generation finishes, a local step
completes, the user answers a checkpoint. It is idempotent, so extra calls are harmless, and the reaper
calls it for runs that look stuck.

Generate steps create ordinary Generations (same routing, spend guard and ledger as Create), capped by the
run's budget. Local and Claude steps run in the `pipeline.step` task so long ffmpeg work never holds the run
lock. Checkpoints wait for the user.

A take the provider refused on content grounds (moderation) gets one more try: Claude rewords the prompt in the
step task, keeping its meaning and @mentions, and the step starts again with it. If that try is refused too, or
Claude keeps the prompt as it was, the step fails as it would have (an optional one falls back as before).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.budget import guard
from studio.db.models import (
    Asset,
    Generation,
    GenerationAttempt,
    PipelineRun,
    PipelineStep,
    RunStatus,
    SpendLedger,
    StepKind,
    StepStatus,
)
from studio.domain import fsm
from studio.domain.derived import STORED_KEYS
from studio.domain.enums import ACTIVE_STATUSES, SPENT, AttemptStatus, ErrorClass, GenStatus
from studio.domain.generations import (
    ConfirmationRequired,
    CreateRequest,
    GenerationRequestError,
    cancel_generation,
    create_generation,
)
from studio.llm.client import CURRENT_RUN
from studio.pipelines.llm_ops import LLM_OPS, reword
from studio.pipelines.ops import LOCAL_OPS, StepFailed
from studio.pipelines.recipe import Settled, StepSpec, asked_model
from studio.pipelines.recipes import get_recipe
from studio.registry.loader import Registry, get_registry
from studio.storage.local import get_storage

log = logging.getLogger(__name__)

RUN_DONE = {RunStatus.succeeded, RunStatus.failed, RunStatus.canceled}
STEP_DONE = {StepStatus.succeeded, StepStatus.failed, StepStatus.canceled, StepStatus.skipped}


@dataclass
class Effects:
    """Work to hand to the queue once the transaction commits."""

    submit: list[uuid.UUID] = field(default_factory=list)  # generations
    steps: list[uuid.UUID] = field(default_factory=list)  # local/llm steps
    cancel_remote: list[uuid.UUID] = field(default_factory=list)  # attempts
    derive: list[uuid.UUID] = field(default_factory=list)  # new assets needing thumbnails
    advance: bool = False


def _now() -> datetime:
    return datetime.now(UTC)


def _optional(step: PipelineStep) -> bool:
    return bool(step.input.get("_optional"))


def settled_outputs(steps: dict[str, PipelineStep]) -> Settled:
    out: Settled = {}
    for key, st in steps.items():
        if st.status == StepStatus.succeeded:
            out[key] = st.output
        elif st.status == StepStatus.failed and _optional(st):
            out[key] = {"failed": st.error or "failed"}
    return out


async def emit_run(session: AsyncSession, run: PipelineRun) -> None:
    await fsm.emit(session, user_id=run.user_id, topic="pipeline", type=f"pipeline.{run.status.value}",
                   subject_id=run.id, payload={"run_id": str(run.id), "status": run.status.value})


async def run_spent(session: AsyncSession, run: PipelineRun) -> Decimal:
    """What the run's generations have cost so far: every charge the ledger holds for their attempts (a provider can
    bill an attempt that then failed), plus the estimate of each one still going (`unknown` too, since it may yet be
    billed, and one canceled while its outcome was unknown, whose money stays held; either only until its bill is
    booked). A finished generation nobody
    charged for costs nothing, so a rejected request doesn't use up the cap."""
    return (await runs_spent(session, [run.id]))[run.id]


async def runs_spent(session: AsyncSession, run_ids: list[uuid.UUID]) -> dict[uuid.UUID, Decimal]:
    """run_spent for several runs, three queries in all."""
    spent = {rid: Decimal(0) for rid in run_ids}
    for rid, amount in [
        *(await session.execute(
            select(Generation.group_id, func.sum(SpendLedger.amount_usd))
            .join(GenerationAttempt, SpendLedger.generation_attempt_id == GenerationAttempt.id)
            .join(Generation, GenerationAttempt.generation_id == Generation.id)
            .where(Generation.group_id.in_(run_ids), SpendLedger.entry_type.in_(SPENT))
            .group_by(Generation.group_id))).all(),
        *(await session.execute(
            select(Generation.group_id, func.sum(Generation.estimated_cost_usd))
            .where(Generation.group_id.in_(run_ids), or_(
                Generation.status.in_(ACTIVE_STATUSES - {GenStatus.unknown}),
                # unknown or held: its estimate, until the provider's bill is booked on it (counted above)
                Generation.id.in_(select(GenerationAttempt.generation_id).where(
                    GenerationAttempt.status == AttemptStatus.unknown,
                    ~select(SpendLedger.id).where(SpendLedger.generation_attempt_id == GenerationAttempt.id,
                                                  SpendLedger.entry_type.in_(SPENT)).exists()))))
            .group_by(Generation.group_id))).all(),
        *(await session.execute(  # its Claude steps (scripts, plans, rewording)
            select(SpendLedger.pipeline_run_id, func.sum(SpendLedger.amount_usd))
            .where(SpendLedger.pipeline_run_id.in_(run_ids), SpendLedger.generation_attempt_id.is_(None),
                   SpendLedger.entry_type.in_(SPENT))
            .group_by(SpendLedger.pipeline_run_id))).all(),
    ]:
        spent[rid] += Decimal(amount or 0)
    return spent


def _texts(step: PipelineStep) -> list[tuple[str, int | None, str]]:
    """What a take was asked to show, as (where, shot index, text): its prompt, and each shot's prompt of a
    multi-shot take (whose own prompt is empty)."""
    out: list[tuple[str, int | None, str]] = []
    if str(step.input.get("prompt") or "").strip():
        out.append(("prompt", None, step.input["prompt"]))
    spec = get_registry().model(str(step.input.get("model_id") or ""))
    params = step.input.get("params") or {}
    for name in [p.name for p in spec.parameters if p.type == "shots"] if spec else []:
        for i, shot in enumerate(params.get(name) or []):
            if isinstance(shot, dict) and str(shot.get("prompt") or "").strip():
                out.append((name, i, shot["prompt"]))
    return out


def _with_texts(inp: dict, texts: list[tuple[str, int | None, str]], new: list[str]) -> dict:
    out = {**inp, "params": {**(inp.get("params") or {})}}
    for (where, i, _), text in zip(texts, new, strict=True):
        if i is None:
            out["prompt"] = text
        else:
            shots = out["params"][where] = list(out["params"][where])
            shots[i] = {**shots[i], "prompt": text}
    return out


def _rewordable(step: PipelineStep, gen: Generation) -> bool:
    """A take a provider refused on content grounds gets one more try with gentler prompts."""
    return (gen.status == GenStatus.failed and gen.error_code == ErrorClass.moderation and bool(_texts(step))
            and "_reword" not in step.input and "_reworded" not in step.input)


async def _sync_generation(session: AsyncSession, step: PipelineStep, *, may_reword: bool = False,
                           gen: Generation | None = None) -> bool:
    """Fold a finished generation into its step. True when, instead, the step should reword its refused prompt
    (it stays running; the caller runs it like a local step)."""
    gen = gen or await session.get(Generation, step.generation_id)
    if gen is None:
        step.status, step.error = StepStatus.failed, "its generation is missing"
    elif gen.status == GenStatus.succeeded:
        rows = (await session.execute(select(Asset.id, Asset.duration_ms).where(
            Asset.generation_id == gen.id, Asset.deleted_at.is_(None)).order_by(Asset.output_index))).all()
        if not rows:
            step.status, step.error = StepStatus.failed, "the take finished without any media"
        else:
            step.status = StepStatus.succeeded
            # duration lets a recipe size what comes next (a clip as long as its narration)
            step.output = {"generation_id": str(gen.id), "asset_id": str(rows[0].id),
                           "asset_ids": [str(r.id) for r in rows], "duration_ms": rows[0].duration_ms}
            if "_edited" in step.input or "_reworded" in step.input:  # what follows goes by the words it was made with
                step.output["prompt"] = step.input.get("prompt", "")
    elif may_reword and _rewordable(step, gen):
        step.input = {**step.input, "_reword": {"reason": gen.error_message or "the provider refused the prompt"}}
        return True
    elif gen.status in (GenStatus.failed, GenStatus.canceled):
        step.status = StepStatus.failed
        step.error = gen.error_message or f"the take was {gen.status.value}"
    elif gen.status == GenStatus.blocked_budget:
        # over the daily or monthly cap, and nothing moves it on by itself: end the take, so the run says why
        # (and stops counting it) instead of waiting forever; a retry after raising the cap starts a new one
        reason = gen.status_reason or "over the spending cap"
        await fsm.transition(session, gen, GenStatus.canceled, reason=reason)
        step.status, step.error = StepStatus.failed, f"blocked by the budget: {reason}"
    else:
        return False
    step.finished_at = _now()
    return False


async def _start_generate(session: AsyncSession, run: PipelineRun, step: PipelineStep, fx: Effects,
                          room: dict[str, Decimal]) -> None:
    """`room`: the run's cap and what's left of it, read once per pass and drawn down by each take started."""
    if not room:
        policy = await guard.get_policy(session, run.user_id)
        room["cap"] = run.cap_usd if run.cap_usd is not None else policy.default_run_cap_usd
        room["left"] = max(Decimal("0"), room["cap"] - await run_spent(session, run))
    cap, remaining = room["cap"], room["left"]
    body = CreateRequest(
        model_id=asked_model(get_registry(), json.dumps(run.input), step.input["model_id"]),
        mode=step.input["mode"], prompt=step.input.get("prompt", ""),
        params=step.input.get("params") or {}, media=step.input.get("media") or [],
        direction=step.input.get("direction"), group_id=run.id, pipeline_step_id=step.id,
        project_id=uuid.UUID(step.input["project_id"]) if step.input.get("project_id") else None,
        shot_key=step.input.get("shot_key"),
        # the run's cap is the confirmation and the limit: a take starts only if it fits in what's left, however cheap
        confirm_cost_usd=float(remaining), max_cost_usd=float(remaining),
        idempotency_key=f"run:{run.id}:{step.key}:{step.input_hash[:16]}:{step.attempts}",
    )
    try:
        gen, created = await create_generation(session, run.user_id, body)
    except ConfirmationRequired as exc:
        step.status = StepStatus.failed
        step.error = (f"this take is estimated at ${exc.estimate_usd:.2f}, more than the ${remaining:.2f} left "
                      f"in the run's ${cap:.2f} cap")
        step.finished_at = _now()
        return
    except GenerationRequestError as exc:
        step.status, step.error, step.finished_at = StepStatus.failed, "; ".join(exc.errors)[:2000], _now()
        return
    step.status, step.generation_id, step.started_at = StepStatus.running, gen.id, _now()
    if created:  # one that already existed (the same take asked for again) was counted when the pass began
        room["left"] = max(Decimal("0"), remaining - (gen.estimated_cost_usd or Decimal("0")))
        fx.submit.append(gen.id)


def _apply_spec(step: PipelineStep, spec: StepSpec, sort: int, run_digest: str) -> None:
    had = step.input or {}
    step.kind, step.label, step.sort = spec.kind, spec.label, sort
    step.depends_on = list(spec.depends_on)
    # `_run`: the run's input it was planned from, so a finished step is redone only when that changes
    step.input = {**spec.input, **({"_optional": True} if spec.optional else {}), "_run": run_digest,
                  **({"_was": had["_was"]} if "_was" in had else {})}
    edited = had.get("_edited")
    if edited and edited["from"] == spec.input.get("prompt"):  # the plan still says what the user put otherwise
        step.input |= {"prompt": had["prompt"], "_edited": edited}
    step.input_hash = spec.digest()


IDS = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _ids(value: dict[str, Any]) -> set[str]:
    """The ids a step's input or output names (its assets)."""
    return set(IDS.findall(json.dumps({k: v for k, v in value.items() if k != "_was"}, default=str)))


def _set_aside(st: PipelineStep) -> None:
    """Keep a finished step's work on it (`_was`) while it's made again: it stands again, for free, if the new take
    fails, the plan comes back to it, or the user prefers it."""
    if st.status == StepStatus.succeeded:
        st.input = {**st.input, "_was": _work(st)}


def _work(st: PipelineStep) -> dict[str, Any]:
    return {"input": {k: v for k, v in st.input.items() if k != "_was"}, "hash": st.input_hash, "output": st.output,
            "generation_id": str(st.generation_id) if st.generation_id else None,
            "started_at": st.started_at.isoformat() if st.started_at else None,
            "finished_at": st.finished_at.isoformat() if st.finished_at else None}


def _was_made_for(st: PipelineStep, digest: str) -> bool:
    """Whether the work a step had before is what this plan asks for."""
    return st.input.get("_was", {}).get("hash") == digest


def earlier_take(st: PipelineStep) -> dict[str, Any]:
    """What the take before this one made: the one it replaces while it's being made, then the one to go back to."""
    return st.input["_was"]["output"] if st.kind == StepKind.generate and _was_made_for(st, st.input_hash) else {}


def _to_do(st: PipelineStep) -> None:
    st.status, st.output, st.error, st.generation_id = StepStatus.pending, {}, None, None
    st.started_at = st.finished_at = None
    # a rewording that never ran (the run was canceled or failed first) would reword and resubmit the fresh take
    st.input = {k: v for k, v in st.input.items() if k != "_reword"}


async def _deleted(session: AsyncSession, outputs: list[dict[str, Any]]) -> set[str]:
    """Which files these outputs name have been deleted from the library since."""
    ids = [uuid.UUID(i) for out in outputs for i in _ids(out)]
    return {str(i) for i in (await session.execute(
        select(Asset.id).where(Asset.id.in_(ids), Asset.deleted_at.is_not(None)))).scalars()} if ids else set()


async def _bring_back(session: AsyncSession, st: PipelineStep) -> bool:
    """Give a step the finished work it had before (`_was`), unless that was deleted from the library since. Finished
    work it has now is set aside in its place."""
    was, had = st.input["_was"], {"_was": _work(st)} if st.status == StepStatus.succeeded else {}
    if await _deleted(session, [was["output"]]):
        return False
    st.input, st.input_hash = {**was["input"], "_run": st.input.get("_run"), **had}, was["hash"]
    st.output = was["output"]
    st.status, st.error = StepStatus.succeeded, None
    st.generation_id = uuid.UUID(was["generation_id"]) if was["generation_id"] else None
    st.started_at, st.finished_at = (datetime.fromisoformat(was[k]) if was[k] else None
                                     for k in ("started_at", "finished_at"))
    return True


async def _fall_back(session: AsyncSession, st: PipelineStep) -> bool:
    """A take made again that came to nothing (refused, over the cap, stopped) leaves the one it was to replace, so
    trying never makes a finished video worse. Only for the same plan: an old narrator's line isn't put back into a
    new narrator's episode."""
    if st.status not in (StepStatus.failed, StepStatus.canceled) or not _was_made_for(st, st.input_hash):
        return False
    why = st.error or "it was stopped"
    if not await _bring_back(session, st):
        return False
    st.error = f"The new take didn't work out, so the one before it stays: {why}"[:2000]
    return True


def _only_the_catalog_moved(st: PipelineStep, steps: dict[str, PipelineStep], run_digest: str,
                            soft: tuple[str, ...] = ()) -> bool:
    """A finished step whose plan changed although the run's input didn't and nothing it's made from was redone since it
    started: only the registry or a catalog moved under it (a deploy), or something it's just timed by was made again
    (`soft`, a clip's line). It keeps its work; redoing it would pay again.
    A failed optional step counts as finished: the run went on without it (a refused clip shows its picture)."""
    done = st.status == StepStatus.succeeded or (st.status == StepStatus.failed and _optional(st))
    if not done or st.input.get("_run") != run_digest or st.finished_at is None:
        return False
    since = st.started_at or st.finished_at  # a dependency redone while it rendered left it made from the old output
    deps = (steps.get(k) for k in st.depends_on or () if k not in soft)
    return not any(d and d.finished_at and d.finished_at > since for d in deps)


def _adopt(st: PipelineStep, digest: str) -> None:
    """Its work stands under the plan as it reads now, and so does the take before it when that was made for the same."""
    if _was_made_for(st, st.input_hash):
        st.input = {**st.input, "_was": {**st.input["_was"], "hash": digest}}
    st.input_hash = digest


def _adopt_moved_plans(steps: dict[str, PipelineStep], specs: list[StepSpec], run_digest: str) -> bool:
    """Steps whose plan only the code moved keep their work under the new plan, so a later revision of the run
    compares against what the code plans now (with their `_run` no longer matching, it would redo them). A step the plan
    now files under another key is still that step: made anew, its take would be paid for twice. True if one moved."""
    planned = {spec.key for spec in specs}
    unplanned = [st for st in steps.values() if st.key not in planned]
    renamed = False
    for spec in specs:
        st = steps.get(spec.key)
        if st is None and (st := next((old for old in unplanned if old.input_hash == spec.digest()), None)):
            unplanned.remove(st)
            del steps[st.key]
            st.key, renamed = spec.key, True
            steps[spec.key] = st
        elif st and st.input_hash != spec.digest() and _only_the_catalog_moved(st, steps, run_digest, spec.soft):
            _adopt(st, spec.digest())
    return renamed


async def _return_to_earlier(session: AsyncSession, steps: dict[str, PipelineStep], specs: list[StepSpec]) -> bool:
    """Steps whose plan is back to what they were made from before the last change (the user went back to a picture's
    first take) get that work back instead of being made, and paid for, again. True if one did: plan again with it."""
    back = False
    for spec in specs:
        st, digest = steps.get(spec.key), spec.digest()
        if (st is not None and st.status != StepStatus.running and st.input_hash != digest and _was_made_for(st, digest)
                and await _bring_back(session, st)):
            st.started_at = st.finished_at = _now()  # so what was made from the other one is out of date
            back = True
    return back


def dropped_steps(run: PipelineRun, steps: list[PipelineStep]) -> set[str]:
    """Keys of the steps an edit took out of a run: planned from an older input, and not in the plan now."""
    recipe, now = get_recipe(run.recipe), _input_digest(run.input)
    try:
        settled = settled_outputs({st.key: st for st in steps})
        planned = {sp.key for sp in recipe.plan(recipe.Input.model_validate(run.input), settled, get_registry())}  # type: ignore[union-attr]
    except Exception:  # an unknown recipe, or an input that can't be planned any more: its next advance says so
        return set()
    return {st.key for st in steps if st.key not in planned and st.input.get("_run") != now}


ToMake = tuple[str, StepKind, dict[str, Any]]  # a step's key, kind and input


async def still_to_make(session: AsyncSession, run: PipelineRun) -> tuple[list[ToMake], dict[str, float]]:
    """What a run makes from here, as far as its plan can tell: the steps not made yet, those to be made again, and
    whatever is made from them. What a take replaces stands in for it under a new id, so its clip shows as made again
    too; the second part gives those ids, with how long each runs (0 for a picture). What a question or Claude decides
    isn't known yet, so it stops there. Reads the steps as this session has them, so a change can be priced before it's
    committed."""
    steps = {st.key: st for st in (await session.execute(
        select(PipelineStep).where(PipelineStep.run_id == run.id))).scalars()}
    recipe = get_recipe(run.recipe)
    if recipe is None:
        return [], {}
    inp, reg, now = recipe.Input.model_validate(run.input), get_registry(), _input_digest(run.input)
    settled, lengths = settled_outputs(steps), {}
    gone = await _deleted(session, [st.input["_was"]["output"] for st in steps.values() if "_was" in st.input])
    decided: dict[str, str] = {}  # what no longer stands as it is, by the plan it was decided on
    made: dict[str, ToMake] = {}

    def stands(st: PipelineStep, spec: StepSpec) -> bool:
        if st.status in (StepStatus.running, StepStatus.waiting):
            return True
        if st.key not in settled or st.status == StepStatus.pending:
            return False
        return st.input_hash == spec.digest() or (
            not decided.keys() & (set(spec.depends_on) - set(spec.soft))
            and _only_the_catalog_moved(st, steps, now, spec.soft))

    specs: list[StepSpec] = []
    for _ in range(100):  # each pass plans with what the one before it settled
        specs, more = recipe.plan(inp, settled, reg), False
        for sp in specs:
            st, plan = steps.get(sp.key), sp.digest()
            if decided.get(sp.key) == plan or (sp.key not in decided and st is not None and stands(st, sp)):
                continue
            decided[sp.key], more = plan, True
            made.pop(sp.key, None)
            settled.pop(sp.key, None)
            if st is None:
                made[sp.key] = (sp.key, sp.kind, sp.input)
                continue
            same, was = st.input_hash == plan, st.input.get("_was", {})
            if not same and _was_made_for(st, plan) and not gone & _ids(was["output"]):  # it gets its earlier work back
                settled[sp.key] = was["output"]
                continue
            made[sp.key] = (sp.key, sp.kind, st.input if same else sp.input)  # its words can be the user's own
            before = st.output if st.status == StepStatus.succeeded else was.get("output")
            if before and sp.kind in (StepKind.generate, StepKind.local):
                new = {old: str(uuid.uuid4()) for old in _ids(before)}
                out = json.loads(IDS.sub(lambda m, new=new: new[m[0]], json.dumps(before)))
                if same and sp.kind == StepKind.generate:
                    out["duration_ms"] = _reads_for(reg, st.input, was["input"], before)
                settled[sp.key] = out
                lengths |= dict.fromkeys(new.values(), (out.get("duration_ms") or 0) / 1000)
        if not more:
            break
    return [made[sp.key] for sp in specs if sp.key in made], lengths


def _reads_for(reg: Registry, now: dict[str, Any], before: dict[str, Any], made: dict[str, Any]) -> int | None:
    """How long a take made again runs (ms): as long as the one before it, and a line as much longer as its words are."""
    ms, spec = made.get("duration_ms"), reg.model(now["model_id"])
    mode = spec.mode(now["mode"]) if spec else None
    if not ms or mode is None or "tts" not in mode.ops or not before.get("prompt"):
        return ms
    return round(ms * len(now["prompt"]) / len(before["prompt"]))


def _input_digest(value: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]


async def _settle_after_end(session: AsyncSession, run: PipelineRun) -> None:
    """A run that failed while other takes were still rendering: they keep going (they're paid for, and a retry
    reuses them), so fold each one into its step when it finishes instead of leaving the step "running"."""
    rows = (await session.execute(select(PipelineStep).where(
        PipelineStep.run_id == run.id, PipelineStep.kind == StepKind.generate,
        PipelineStep.status == StepStatus.running, PipelineStep.generation_id.is_not(None))
        .with_for_update())).scalars().all()
    changed = False
    for st in rows:
        await _sync_generation(session, st)
        await _fall_back(session, st)
        changed |= st.status != StepStatus.running
    if changed:
        await emit_run(session, run)


async def reconcile(session: AsyncSession, run: PipelineRun, fx: Effects) -> None:
    """Bring a locked run up to date and start ready steps. Caller commits and then applies `fx`."""
    if run.status in RUN_DONE:
        await _settle_after_end(session, run)
        return
    recipe = get_recipe(run.recipe)
    if recipe is None:
        run.status, run.error, run.finished_at = RunStatus.failed, f"unknown recipe {run.recipe!r}", _now()
        await emit_run(session, run)
        return
    reg = get_registry()
    # never wait for a step that's being run (an ffmpeg op holds its row for minutes) while holding the run: that
    # left Cancel, Revise and checkpoint answers waiting too. The step advances its run itself when it's done.
    rows = (await session.execute(select(PipelineStep).where(PipelineStep.run_id == run.id)
                                  .with_for_update(nowait=True))).scalars().all()
    steps = {st.key: st for st in rows}

    takes = [st.generation_id for st in steps.values() if st.status == StepStatus.running and st.generation_id]
    loaded = {g.id: g for g in (await session.execute(  # one query for all of them, not one per step
        select(Generation).where(Generation.id.in_(takes)))).scalars()} if takes else {}
    for st in steps.values():
        if st.kind == StepKind.generate and st.status == StepStatus.running and st.generation_id:
            # a refused take waiting for its rewording is (re)queued: the step task locks it and runs it once
            if "_reword" in st.input or await _sync_generation(session, st, may_reword=True,
                                                               gen=loaded.get(st.generation_id)):
                fx.steps.append(st.id)
        elif st.kind in (StepKind.local, StepKind.llm) and st.status == StepStatus.running:
            # its job was lost (a restart mid-op): queue it again. One still being run holds this row's lock, so
            # it can't be seen here as running; a copy already queued is dropped by the step's queueing lock.
            fx.steps.append(st.id)
    for st in steps.values():
        await _fall_back(session, st)

    try:
        inp = recipe.Input.model_validate(run.input)
        specs = recipe.plan(inp, settled_outputs(steps), reg)
        while await _return_to_earlier(session, steps, specs):
            specs = recipe.plan(inp, settled_outputs(steps), reg)
    except Exception as exc:  # a model renamed in the registry, an input the recipe no longer takes: say so
        log.exception("planning run %s failed", run.id)
        run.status, run.error, run.finished_at = RunStatus.failed, f"couldn't plan the run: {exc}"[:2000], _now()
        await emit_run(session, run)
        return
    run_digest = _input_digest(run.input)
    if _adopt_moved_plans(steps, specs, run_digest):
        fx.advance = True  # planned without that step's output: plan again with it
    wanted: set[str] = set()
    for i, spec in enumerate(specs):
        wanted.add(spec.key)
        st = steps.get(spec.key)
        if st is None:
            st = PipelineStep(run_id=run.id, key=spec.key, status=StepStatus.pending)
            _apply_spec(st, spec, i, run_digest)
            session.add(st)
            steps[spec.key] = st
        elif st.input_hash != spec.digest() and st.status == StepStatus.waiting:
            # a checkpoint still waiting for its answer asks about the latest input (an edited script)
            _apply_spec(st, spec, i, run_digest)
        elif (st.input_hash != spec.digest() or st.status == StepStatus.skipped) and st.status != StepStatus.running:
            # its inputs changed (an edited shot, an upstream redo), or it was skipped and is wanted again: do it
            _set_aside(st)
            _apply_spec(st, spec, i, run_digest)
            _to_do(st)
        else:
            st.sort, st.label = i, spec.label
            if st.input_hash == spec.digest() and st.input.get("_run") != run_digest:
                # unchanged by a revision of the run: it was planned from the new input too
                st.input = {**st.input, "_run": run_digest}
    remade = {key for key, st in steps.items() if st.status in (StepStatus.pending, StepStatus.running)}
    for key, st in steps.items():
        # a question about something being made again stays on screen, and is asked about the new one once it's in
        asked = st.status == StepStatus.waiting and not remade.intersection(st.depends_on or ())
        if key not in wanted and (asked or st.status == StepStatus.pending):
            st.status, st.finished_at = StepStatus.skipped, _now()
    await session.flush()

    live = [st for st in steps.values() if st.key in wanted]
    failed = next((st for st in live if st.status == StepStatus.failed and not _optional(st)), None)
    if failed:
        run.status, run.error, run.finished_at = RunStatus.failed, f"{failed.label}: {failed.error}"[:2000], _now()
        await emit_run(session, run)
        return

    settled = settled_outputs(steps)
    # what's downstream of a step being (re)done is about to be replaced: a step waiting on it would start from the old
    # output (two shots of a chain revised at once) and be paid for again
    stale = {st.key for st in live if st.status in (StepStatus.pending, StepStatus.running, StepStatus.waiting)}
    while grown := {st.key for st in live if st.key not in stale and stale.intersection(st.depends_on or ())}:
        stale |= grown
    room: dict[str, Decimal] = {}
    kept = False
    for st in sorted(live, key=lambda s: s.sort):
        if st.status != StepStatus.pending:
            continue
        if not all(d in settled and d not in stale for d in st.depends_on):
            continue
        st.attempts += 1
        if st.kind == StepKind.generate:
            await _start_generate(session, run, st, fx, room)
        elif st.kind == StepKind.checkpoint:
            st.status, st.started_at = StepStatus.waiting, _now()
        else:
            st.status, st.started_at = StepStatus.running, _now()
            fx.steps.append(st.id)
        if await _fall_back(session, st):
            kept = fx.advance = True  # planned as if it were being made: plan again with the one it keeps
    await session.flush()

    # a failure while starting (cap, validation) ends the run now rather than on the next advance
    if any(st.status == StepStatus.failed and not _optional(st) for st in live):
        fx.advance = True

    settled = settled_outputs(steps)
    result = recipe.result(inp, settled)
    previous = run.status
    finished = not kept and all(st.status in STEP_DONE for st in live)
    if finished and (why := recipe.failure(inp, settled)):
        run.status, run.error, run.finished_at = RunStatus.failed, why[:2000], _now()
    elif result is not None and finished:
        run.status, run.output, run.finished_at = RunStatus.succeeded, result, _now()
    elif any(st.status == StepStatus.waiting for st in live) and not any(
            st.status == StepStatus.running for st in live):
        run.status = RunStatus.waiting
    else:
        run.status = RunStatus.running
    if run.status != previous or fx.submit or fx.steps:
        await emit_run(session, run)


async def execute_step(session: AsyncSession, step: PipelineStep, run: PipelineRun) -> list[uuid.UUID]:
    """Run one local/llm step in place (or reword a refused take's prompt). Returns assets that need derivatives.
    Caller commits."""
    token = CURRENT_RUN.set(run.id)  # Claude calls made now are charged to this run
    try:
        return await _execute_step(session, step, run)
    finally:
        CURRENT_RUN.reset(token)


async def _execute_step(session: AsyncSession, step: PipelineStep, run: PipelineRun) -> list[uuid.UUID]:
    if step.kind == StepKind.generate:
        # once: a stale copy of this job finds the reworded take already rendering. And only while its run is going:
        # in one that ended (failed, or stopped after a restore) the refused take settles as refused, and nothing is paid
        if "_reword" in step.input and run.status not in RUN_DONE:
            await _reword(session, step, run)
        return []
    ops = {StepKind.local: LOCAL_OPS, StepKind.llm: LLM_OPS}.get(step.kind, {})
    op = ops.get(step.input.get("op", ""))
    key, step_id = step.key, step.id
    # a local op that fails takes back what it made (pieces of a split, their files); a Claude step keeps its rows,
    # since its charge was billed either way
    undo = await session.begin_nested() if step.kind == StepKind.local else None
    stored: list[str] = session.info.setdefault(STORED_KEYS, []) if undo is not None else []
    mark = len(stored)
    try:
        if op is None:
            raise StepFailed(f"no runner for {step.kind.value} step op {step.input.get('op')!r}")
        output = await op(session, run, step)
    except Exception as exc:
        if undo is not None:
            await undo.rollback()
            for k in stored[mark:]:  # each made asset's own folder (u/<user>/a/<asset>/)
                get_storage().delete_prefix(k.rsplit("/", 1)[0])
            del stored[mark:]
        if isinstance(exc, StepFailed):
            step.status, step.error = StepStatus.failed, str(exc)
        else:  # ffmpeg and friends: record it on the step rather than retrying forever
            log.exception("pipeline step %s (%s) failed", key, step_id)
            step.status, step.error = StepStatus.failed, f"{type(exc).__name__}: {str(exc)[-500:]}"
    else:
        if undo is not None:
            await undo.commit()
        derive = [uuid.UUID(a) for a in output.pop("derive", [])]
        step.status, step.output = StepStatus.succeeded, output
        step.finished_at = _now()
        return derive
    step.finished_at = _now()
    return []


async def _reword(session: AsyncSession, step: PipelineStep, run: PipelineRun) -> None:
    """Ask Claude for gentler prompts and put the step back in line with them. Its input hash stays the recipe's, so
    the plan keeps it; a real change to its input replaces the reworded prompts with the new ones."""
    reason = (step.input.get("_reword") or {}).get("reason", "")
    rest = {k: v for k, v in step.input.items() if k != "_reword"}
    texts = _texts(step)
    before = [text for *_, text in texts]
    try:
        new = await reword(session, run, before, reason)
    except Exception as exc:  # anything escaping would leave the step running, and the reaper would call Claude again
        if not isinstance(exc, StepFailed):
            log.exception("rewording step %s failed", step.key)
            exc = StepFailed(f"{type(exc).__name__}: {str(exc)[-300:]}")
        step.input = {**rest, "_reworded": {"from": before, "failed": str(exc)}}
        step.status, step.finished_at = StepStatus.failed, _now()
        step.error = f"{reason or 'refused'} (a reworded try wasn't possible: {exc})"[:2000]
        return
    step.input = {**_with_texts(rest, texts, new.prompts), "_reworded": {"from": before, "why": new.changed}}
    step.status, step.generation_id, step.error = StepStatus.pending, None, None


async def cancel_run(session: AsyncSession, run: PipelineRun, fx: Effects) -> None:
    # a step being run (an ffmpeg op, a Claude call) holds its row: skip it rather than wait; it finishes on its own
    steps = (await session.execute(select(PipelineStep).where(PipelineStep.run_id == run.id)
                                   .with_for_update(skip_locked=True))).scalars().all()
    for st in steps:
        if st.status in STEP_DONE:
            continue
        if st.kind == StepKind.generate and st.generation_id:
            gen = await session.get(Generation, st.generation_id, with_for_update=True)
            if gen and gen.status in (GenStatus.ingesting, GenStatus.unknown):
                # done at the provider and being saved, or held until someone checks it there: neither can be
                # stopped, so it settles into its step like a failed run's take (kept for a retry, or marked failed)
                continue
            if gen and not gen.status.terminal:
                remote = await cancel_generation(session, gen)
                if remote:
                    fx.cancel_remote.append(remote.id)
        st.status, st.finished_at = StepStatus.canceled, _now()
        await _fall_back(session, st)
    if run.status not in RUN_DONE:  # a failed run stays failed, with its reason; only its takes stop
        undone = (await session.execute(select(PipelineStep.id).where(
            PipelineStep.run_id == run.id, PipelineStep.status.in_([StepStatus.canceled, StepStatus.running]))
            .limit(1))).first()
        # a finished video whose new take was stopped has its earlier one back: it's as finished as it was
        run.status = RunStatus.canceled if undone or not run.output else RunStatus.succeeded
        run.finished_at = _now()
    await emit_run(session, run)


async def revise_run(session: AsyncSession, run: PipelineRun, new_input: dict[str, Any]) -> None:
    """Give a locked run a new input; its next advance redoes only the steps that change. A deploy since a step was
    planned may have moved its plan too, so the steps the revision plans the same (finished, or a take still rendering)
    are marked as planned from the new input: the plan keeps their work instead of redoing it as if this changed it."""
    recipe = get_recipe(run.recipe)
    steps = {st.key: st for st in (await session.execute(
        select(PipelineStep).where(PipelineStep.run_id == run.id))).scalars()}
    old, new = _input_digest(run.input), _input_digest(new_input)
    try:
        settled, reg = settled_outputs(steps), get_registry()
        before, after = [{sp.key: sp for sp in recipe.plan(recipe.Input.model_validate(i), settled, reg)}
                         for i in (run.input, new_input)]
    except Exception:  # an unknown recipe, or an input that can't be planned any more: the next advance says so
        before, after = {}, {}
    for key, st in steps.items():
        if key not in after:
            continue
        # a step being run holds its row (an ffmpeg op, a rewording): leave it, rather than wait here for it
        busy = st.status == StepStatus.running and (st.kind != StepKind.generate or "_reword" in st.input)
        if st.status == StepStatus.waiting:  # it can be answered before the next advance: ask about the new input now
            _apply_spec(st, after[key], st.sort, new)
        elif (not busy and st.input.get("_run") == old and key in before
              and before[key].digest() == after[key].digest()):
            st.input = {**st.input, "_run": new}
    run.input = new_input
    if run.status in RUN_DONE:  # its output stays until there's a new one: the video there is until then
        _go_on(run)


def _go_on(run: PipelineRun) -> None:
    run.status, run.error, run.finished_at = RunStatus.running, None, None


async def redo_step(session: AsyncSession, run: PipelineRun, key: str, *, prompt: str | None = None,
                    earlier: bool = False) -> None:
    """Make one finished take of a run again (or Claude's posting texts, which nothing is made from), with other words if
    `prompt` is given, or go back to the take before it (`earlier`). The run goes on from there: its next advance makes again what was made from it and keeps the rest. In a
    run that failed, its other failed steps get another go too. Writes nothing itself, so a change can be priced."""
    recipe, reg = get_recipe(run.recipe), get_registry()
    steps = {st.key: st for st in (await session.execute(
        select(PipelineStep).where(PipelineStep.run_id == run.id))).scalars()}
    st = steps.get(key)
    if recipe is None or st is None or not (st.kind == StepKind.generate or (st.kind == StepKind.llm and _optional(st))):
        raise LookupError(f"no take {key!r} in this run")
    if run.status == RunStatus.canceled:
        raise ValueError("this run was canceled; retry it first")
    if st.status not in (StepStatus.succeeded, StepStatus.failed):
        raise ValueError(f"{st.label} isn't made yet")
    if busy := _being_made_from(st, steps):  # it would be paid for twice: from this take, then from the new one
        raise ValueError(f"{busy.label} is being made from it: wait for that to finish, or cancel the run")
    specs, now = recipe.plan(recipe.Input.model_validate(run.input), settled_outputs(steps), reg), _input_digest(run.input)
    i, spec = next(((i, sp) for i, sp in enumerate(specs) if sp.key == key), (0, None))
    if spec is None:
        raise ValueError(f"{st.label} isn't used right now: the run has a question to answer first, or was changed")
    if _only_the_catalog_moved(st, steps, now, spec.soft):
        _adopt(st, spec.digest())
    if earlier:
        if not _was_made_for(st, spec.digest()) or not await _bring_back(session, st):
            raise ValueError(f"there's no earlier take of {st.label} to go back to")
        st.started_at = st.finished_at = _now()  # so what was made from the other one is out of date
    else:
        plain = spec.input.get("prompt")
        if prompt is None and ("_edited" in st.input or "_reworded" in st.input):  # it keeps the words it was made with
            prompt = st.input.get("prompt")
        if prompt and not plain:
            raise ValueError(f"{st.label} isn't made from words")
        _set_aside(st)
        st.input = {k: v for k, v in st.input.items() if k != "_edited"}
        _apply_spec(st, spec, i, now)
        if prompt and prompt.strip() != plain:
            st.input = {**st.input, "prompt": prompt.strip(), "_edited": {"from": plain}}
        _to_do(st)
    if run.status == RunStatus.failed:
        for other in steps.values():
            if other.status in (StepStatus.failed, StepStatus.canceled):
                _to_do(other)
    if run.status in RUN_DONE:
        _go_on(run)


def _being_made_from(st: PipelineStep, steps: dict[str, PipelineStep]) -> PipelineStep | None:
    """A take rendering now from this step's output, or from something made from it (a shot from its last frame)."""
    ids, seen = _ids(st.output), {st.key}
    while more := [s for s in steps.values() if s.key not in seen and ids & _ids(s.input)]:
        for s in more:
            if s.kind == StepKind.generate and s.status == StepStatus.running:
                return s
            seen.add(s.key)
            ids |= _ids(s.output)
    return None


async def retry_run(session: AsyncSession, run: PipelineRun) -> None:
    """Give failed steps another go (each attempt is a fresh generation; paid work is never resubmitted)."""
    steps = (await session.execute(select(PipelineStep).where(
        PipelineStep.run_id == run.id, PipelineStep.status.in_([StepStatus.failed, StepStatus.canceled]))
        .with_for_update())).scalars().all()
    for st in steps:
        _to_do(st)
    _go_on(run)
    await emit_run(session, run)


async def resolve_checkpoint(session: AsyncSession, run: PipelineRun, key: str, choice: str) -> PipelineStep:
    step = (await session.execute(select(PipelineStep).where(
        PipelineStep.run_id == run.id, PipelineStep.key == key).with_for_update())).scalar_one_or_none()
    if step is None or step.kind != StepKind.checkpoint:
        raise LookupError(f"no checkpoint {key!r} in this run")
    if step.status != StepStatus.waiting:
        raise ValueError("this checkpoint isn't waiting for an answer")
    remade = (await session.execute(select(PipelineStep.label).where(
        PipelineStep.run_id == run.id, PipelineStep.key.in_(step.depends_on or []),
        PipelineStep.status.in_([StepStatus.pending, StepStatus.running])).limit(1))).scalar()
    if remade:
        raise ValueError(f"{remade} is being made again: answer once you've seen the new one")
    values = [str(o.get("value")) for o in step.input.get("options", [])]
    if values and choice not in values:
        raise ValueError("pick one of the offered options")
    step.status, step.output, step.finished_at = StepStatus.succeeded, {"choice": choice}, _now()
    if step.input.get("type") == "pick_one":
        asset = await session.get(Asset, uuid.UUID(choice))
        if asset and asset.user_id == run.user_id:
            asset.favorite = True  # the pick is the keeper
    return step
