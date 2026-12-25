from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.api.deps import current_user, get_session
from studio.api.schemas import (
    CheckpointAnswer,
    ConfirmationProblem,
    RecipeOut,
    RunCreate,
    RunEstimateOut,
    RunOut,
    RunRetry,
    RunRevise,
    RunSummary,
    StepOut,
    StepRedo,
    ValidationProblem,
)
from studio.api.serializers import asset_out
from studio.budget import guard, modes
from studio.budget.features import claude_name
from studio.db.models import (
    Asset,
    Generation,
    PipelineRun,
    PipelineStep,
    RunStatus,
    StepKind,
    StepStatus,
    User,
)
from studio.director.elements import mentions
from studio.domain.enums import GenStatus
from studio.domain.generations import (
    ConfirmationRequired,
    GenerationRequestError,
    held_ids,
    quick_estimate,
    resolve_media_kinds,
)
from studio.llm import pricing
from studio.pipelines.engine import (
    Effects,
    ToMake,
    cancel_run,
    dropped_steps,
    earlier_take,
    emit_run,
    redo_step,
    resolve_checkpoint,
    retry_run,
    revise_run,
    run_spent,
    runs_spent,
    settled_outputs,
    still_to_make,
)
from studio.pipelines.recipe import PlannedJob, Recipe, asked_model
from studio.pipelines.recipes import RECIPES, get_recipe
from studio.pipelines.recipes.common import mention_refs
from studio.registry.loader import Registry, get_registry
from studio.worker.tasks.pipeline import apply, defer_advance

router = APIRouter(prefix="/pipelines", tags=["pipelines"])


@router.get("/recipes", response_model=list[RecipeOut])
async def list_recipes() -> list[RecipeOut]:
    return [RecipeOut(id=r.id, name=r.name, summary=r.summary, input_schema=r.Input.model_json_schema())
            for r in RECIPES.values()]


def _recipe(recipe_id: str) -> Recipe:
    recipe = get_recipe(recipe_id)
    if recipe is None:
        raise HTTPException(404, f"unknown recipe {recipe_id!r}")
    return recipe


async def _estimate(session: AsyncSession, user: User, body: RunCreate) -> tuple[Recipe, object, RunEstimateOut]:
    recipe = _recipe(body.recipe)
    try:
        inp = recipe.Input.model_validate(body.input)
    except ValidationError as exc:
        raise GenerationRequestError(
            [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]) from None
    reg = get_registry()
    inp = await recipe.resolve(session, user.id, inp, reg)  # first, so validate sees what it filled in
    if errors := recipe.validate(inp, reg):
        raise GenerationRequestError(errors)
    policy = await guard.get_policy(session, user.id)
    cap = Decimal(str(body.cap_usd)) if body.cap_usd is not None else policy.default_run_cap_usd
    return recipe, inp, await _priced(session, user, recipe.jobs(inp, reg), inp.model_dump_json(), reg, cap,
                                      recipe.claude_calls(inp))


async def _priced(session: AsyncSession, user: User, jobs: list[PlannedJob], saved: str, reg: Registry,
                  cap: Decimal, claude: Sequence[str] = ()) -> RunEstimateOut:
    # Claude writes first: a typical call per step on the model chosen for it, billed only when Claude is live
    m = await modes.current(session, user.id)
    picked = [m.claude(pricing.TYPICAL_CALLS[purpose][0]) for purpose in claude]
    claude_live = sum((pricing.typical_cost(purpose, model) for purpose, model in zip(claude, picked, strict=True)),
                      Decimal("0"))
    claude_usd = claude_live if m.llm == "live" else Decimal("0")
    total, live, live_known = claude_usd, claude_live, True
    by_key: dict[str, Decimal] = {}
    live_by_key: dict[str, Decimal] = {}
    for job in jobs:
        known = await resolve_media_kinds(session, user.id, [{"role": r, "asset_id": a} for r, a in job.media])             if job.media else None
        try:
            usd, live_usd = await quick_estimate(session, asked_model(reg, saved, job.model_id), job.mode, job.params,
                                                 list(job.roles), reg,
                                                 prompt="x" * job.prompt_chars if job.prompt_chars else "planned",
                                                 known=known, seconds=dict(job.planned_seconds))
        except GenerationRequestError as exc:
            if job.label:  # one of many: say which
                raise GenerationRequestError([f"{job.label}: {e}" for e in exc.errors]) from None
            raise
        total += usd
        if job.key is not None:
            by_key[job.key] = by_key.get(job.key, Decimal("0")) + usd
        if live_usd is None:
            live_known = False
        else:
            live += live_usd
            if job.key is not None:
                live_by_key[job.key] = live_by_key.get(job.key, Decimal("0")) + live_usd
    models = dict.fromkeys([*map(claude_name, picked),
                            *(spec.name if (spec := reg.model(job.model_id)) else job.model_id for job in jobs)])
    return RunEstimateOut(
        estimate_usd=float(total), live_estimate_usd=float(live) if live_known else None, generations=len(jobs),
        claude_usd=float(claude_usd), claude_live_usd=float(claude_live),
        models=list(models), cap_usd=float(cap), by_key={k: float(v) for k, v in by_key.items()},
        live_by_key={k: float(v) for k, v in live_by_key.items()} if live_known else None)


@router.post("/estimate", response_model=RunEstimateOut, responses={422: {"model": ValidationProblem}})
async def estimate_run(body: RunCreate, session: AsyncSession = Depends(get_session),
                       user: User = Depends(current_user)) -> RunEstimateOut:
    """What a run would cost, without starting it."""
    _, _, est = await _estimate(session, user, body)
    return est


@router.post("", response_model=RunOut, status_code=201,
             responses={409: {"model": ConfirmationProblem}, 422: {"model": ValidationProblem}})
async def start_run(body: RunCreate, session: AsyncSession = Depends(get_session),
                    user: User = Depends(current_user)) -> RunOut:
    recipe, inp, est = await _estimate(session, user, body)
    estimate = Decimal(str(est.estimate_usd))
    if estimate > Decimal(str(est.cap_usd)):
        raise GenerationRequestError([f"this run is estimated at ${estimate:.2f}, over its ${est.cap_usd:.2f} cap; "
                                      "raise the cap to start it"], needs_cap_usd=estimate)
    policy = await guard.get_policy(session, user.id)
    if guard.needs_confirmation(estimate, policy.confirm_over_usd, body.confirm_cost_usd):
        raise ConfirmationRequired(estimate, f"recipe:{recipe.id}", policy.confirm_over_usd)
    run = PipelineRun(user_id=user.id, recipe=recipe.id, title=(body.title or recipe.title(inp))[:200],
                      input=inp.model_dump(mode="json"), cap_usd=Decimal(str(est.cap_usd)), estimate_usd=estimate)
    session.add(run)
    await session.flush()
    await emit_run(session, run)
    await session.commit()
    await defer_advance(run.id)
    return await run_out(session, run)


@router.get("", response_model=list[RunSummary])
async def list_runs(limit: int = Query(30, ge=1, le=100), recipe: str | None = None,
                    channel_id: uuid.UUID | None = Query(None, description="Faceless episodes of one channel"),
                    project_id: uuid.UUID | None = Query(None, description="Runs for one Cinema project"),
                    status: list[RunStatus] | None = Query(None, description="Only runs in these statuses, e.g. "
                                                                             "running and waiting"),
                    before: datetime | None = Query(None, description="The next page: runs made before the last one "
                                                                      "shown (its created_at, with before_id its id)"),
                    before_id: uuid.UUID | None = None,
                    session: AsyncSession = Depends(get_session),
                    user: User = Depends(current_user)) -> list[RunSummary]:
    q = select(PipelineRun).where(PipelineRun.user_id == user.id)
    if recipe:
        q = q.where(PipelineRun.recipe == recipe)
    if channel_id:
        q = q.where(PipelineRun.input["channel_id"].astext == str(channel_id))
    if project_id:
        q = q.where(PipelineRun.input["project_id"].astext == str(project_id))
    if status:
        q = q.where(PipelineRun.status.in_(status))
    if before:
        q = q.where(or_(PipelineRun.created_at < before, and_(PipelineRun.created_at == before, PipelineRun.id < before_id))
                    if before_id else PipelineRun.created_at < before)
    runs = (await session.execute(q.order_by(PipelineRun.created_at.desc(), PipelineRun.id.desc()).limit(limit))
            ).scalars().all()
    counts = {rid: (done, total) for rid, done, total in (await session.execute(
        select(PipelineStep.run_id,
               func.count().filter(PipelineStep.status.in_([StepStatus.succeeded, StepStatus.skipped])),
               func.count().filter(PipelineStep.status != StepStatus.skipped))
        .where(PipelineStep.run_id.in_([r.id for r in runs])).group_by(PipelineStep.run_id))).all()}
    outputs = await _assets(session, user.id, [r.output.get("asset_id") for r in runs])
    spent = await runs_spent(session, [r.id for r in runs])
    return [_summary(r, outputs.get(r.output.get("asset_id") or ""), counts.get(r.id, (0, 0)), spent[r.id]) for r in runs]


async def _assets(session: AsyncSession, user_id: uuid.UUID, ids: list[str | None]) -> dict[str, Asset]:
    wanted = {uuid.UUID(i) for i in ids if i}
    if not wanted:
        return {}
    return {str(a.id): a for a in (await session.execute(select(Asset).where(
        Asset.id.in_(wanted), Asset.user_id == user_id, Asset.deleted_at.is_(None)))).scalars()}


def _summary(run: PipelineRun, out: Asset | None, counts: tuple[int, int], spent: Decimal) -> RunSummary:
    recipe = get_recipe(run.recipe)
    return RunSummary(
        id=run.id, recipe=run.recipe, recipe_name=recipe.name if recipe else run.recipe, title=run.title,
        status=run.status.value, error=run.error,
        estimate_usd=float(run.estimate_usd) if run.estimate_usd is not None else None,
        cap_usd=float(run.cap_usd) if run.cap_usd is not None else None, created_at=run.created_at,
        finished_at=run.finished_at, output_asset=asset_out(out) if out else None,
        steps_done=counts[0], steps_total=counts[1], spent_usd=float(spent),
    )


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _made(run: PipelineRun, steps: Sequence[PipelineStep]) -> dict[str, Any] | None:
    """What a run that hasn't ended has made already: its video is there to watch while it still asks about the thumbnail."""
    recipe = get_recipe(run.recipe)
    if recipe is None or run.status in (RunStatus.succeeded, RunStatus.failed):
        return None
    try:
        inp = recipe.Input.model_validate(run.input)
    except ValidationError:  # saved by a version whose settings have changed since
        return None
    return recipe.result(inp, settled_outputs({st.key: st for st in steps}))


async def run_out(session: AsyncSession, run: PipelineRun) -> RunOut:
    steps = (await session.execute(select(PipelineStep).where(PipelineStep.run_id == run.id)
                                   .order_by(PipelineStep.sort, PipelineStep.created_at))).scalars().all()
    gens = {g.id: g for g in (await session.execute(select(Generation).where(
        Generation.id.in_([s.generation_id for s in steps if s.generation_id])))).scalars()} if steps else {}
    made = _made(run, steps)
    output = made or run.output
    files = {k.removesuffix("_asset_id"): v for k, v in output.items() if k.endswith("_asset_id") and v != output.get("asset_id")}
    ids: list[str | None] = [output.get("asset_id"), *files.values()]
    for st in steps:
        ids += [st.output.get("asset_id"), *st.output.get("asset_ids", []), earlier_take(st).get("asset_id")]
        if st.kind == StepKind.checkpoint:  # pick options are asset ids; approve options are plain words
            ids += [v for o in st.input.get("options", []) if _is_uuid(v := str(o.get("value")))]
    assets = await _assets(session, run.user_id, ids)
    held = await held_ids(session, list(gens.values()))

    def step_out(st: PipelineStep) -> StepOut:
        gen = gens.get(st.generation_id) if st.generation_id else None
        mine = st.output.get("asset_ids") or ([st.output["asset_id"]] if st.output.get("asset_id") else [])
        options = [{**o, "asset": asset_out(assets[o["value"]]).model_dump(mode="json") if o.get("value") in assets else None}
                   for o in st.input.get("options", [])]
        return StepOut(
            key=st.key, kind=st.kind.value, label=st.label, status=st.status.value, depends_on=st.depends_on,
            # a take held (unknown, or stopped while it was being sent) says why: its step can't show it
            error=st.error or (gen.error_message if gen and (gen.status == GenStatus.unknown or gen.id in held)
                               else None),
            output=st.output, options=options, prompt=st.input.get("prompt") or None, generation_id=st.generation_id,
            generation_status=gen.status.value if gen else None, progress=gen.progress if gen else None,
            held=bool(gen and gen.id in held),
            assets=[asset_out(assets[i]) for i in mine if i in assets],
            earlier=asset_out(was) if (was := assets.get(earlier_take(st).get("asset_id") or "")) else None,
            started_at=st.started_at, finished_at=st.finished_at,
        )

    visible = [st for st in steps if st.status != StepStatus.skipped]
    done = sum(st.status == StepStatus.succeeded for st in visible)
    base = _summary(run, assets.get(output.get("asset_id") or ""), (done, len(visible)), await run_spent(session, run))
    return RunOut(**base.model_dump(), input=run.input, output=output, steps=[step_out(st) for st in visible],
                  # until a change has made a new one, what there is is the version before it
                  output_current=run.status == RunStatus.succeeded or output.get("asset_id") != run.output.get("asset_id"),
                  files={k: asset_out(assets[v]) for k, v in files.items() if v in assets})


async def _owned(session: AsyncSession, user: User, run_id: uuid.UUID, lock: bool = False) -> PipelineRun:
    run = await session.get(PipelineRun, run_id, with_for_update=lock)
    if run is None or run.user_id != user.id:
        raise HTTPException(404, "run not found")
    return run


@router.get("/{run_id}", response_model=RunOut)
async def get_run(run_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                  user: User = Depends(current_user)) -> RunOut:
    return await run_out(session, await _owned(session, user, run_id))


@router.post("/{run_id}/cancel", response_model=RunOut)
async def cancel(run_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                 user: User = Depends(current_user)) -> RunOut:
    run = await _owned(session, user, run_id, lock=True)
    fx = Effects()
    # a failed run can still have takes rendering (they're kept for a retry): canceling stops them too
    if run.status not in (RunStatus.succeeded, RunStatus.canceled):
        await cancel_run(session, run, fx)
    await session.commit()
    await apply(fx, run.id)
    return await run_out(session, run)


@router.get("/{run_id}/retry/estimate", response_model=RunEstimateOut, responses={422: {"model": ValidationProblem}})
async def retry_estimate(run_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                         user: User = Depends(current_user)) -> RunEstimateOut:
    """What a retry makes: the takes and Claude's writing of the failed and canceled steps, and of those that never
    started, less those an edit took out. Steps the plan adds once those finish aren't known yet; they start only within
    the run's cap."""
    return await _retry_estimate(session, user, await _owned(session, user, run_id))


async def _retry_estimate(session: AsyncSession, user: User, run: PipelineRun) -> RunEstimateOut:
    steps = (await session.execute(select(PipelineStep).where(PipelineStep.run_id == run.id)
                                   .order_by(PipelineStep.sort))).scalars().all()
    dropped = dropped_steps(run, list(steps))
    return await _steps_estimate(session, user, run, [(st.key, st.kind, st.input) for st in steps if st.key not in dropped
                                                      and st.status in (StepStatus.failed, StepStatus.canceled, StepStatus.pending)])


async def _steps_estimate(session: AsyncSession, user: User, run: PipelineRun, steps: list[ToMake],
                          lengths: dict[str, float] | None = None) -> RunEstimateOut:
    """What those steps' takes and Claude's writing cost. `lengths`: the inputs that don't exist yet, and the seconds
    each will run."""
    reg, lengths = get_registry(), lengths or {}
    jobs, claude = [], []
    for key, kind, inp in steps:
        if kind == StepKind.llm:
            claude.append(".".join(inp["op"].rsplit("_", 1)))  # faceless_script -> its ledger purpose
        if kind != StepKind.generate:
            continue
        media = [(m["role"], str(m["asset_id"])) for m in inp.get("media") or []]
        roles = tuple(r for r, _ in media)
        prompt = inp.get("prompt") or ""
        if spec := reg.model(inp["model_id"]):
            # @mentions attach their pictures when the take is made, so price them like the recipes' jobs() do
            roles += mention_refs(spec, inp["mode"], characters=len(mentions(prompt)),
                                  style=(inp.get("direction") or {}).get("style"), have=roles)
        jobs.append(PlannedJob(inp["model_id"], inp["mode"], inp.get("params") or {}, roles, prompt_chars=len(prompt),
                               media=tuple(m for m in media if m[1] not in lengths),
                               planned_seconds=tuple((r, lengths[a]) for r, a in media if a in lengths), key=key))
    policy = await guard.get_policy(session, user.id)
    cap = run.cap_usd if run.cap_usd is not None else policy.default_run_cap_usd
    return await _priced(session, user, jobs, json.dumps(run.input), reg, cap, claude)


async def _check_room(session: AsyncSession, user: User, run: PipelineRun, est: RunEstimateOut) -> None:
    """Stop here when what's next doesn't fit in the run's cap: it would only fail there, or lose its clips."""
    if not est.estimate_usd:
        return
    spent = await run_spent(session, run)
    needs = spent + Decimal(str(est.estimate_usd))
    if est.claude_usd:  # a Claude step starts only when its longest answer fits, well over the typical one priced
        needs += pricing.longest_cost((await modes.current(session, user.id)).claude("smart"))
    if needs > Decimal(str(est.cap_usd)):
        raise GenerationRequestError([f"this run spent ${spent:.2f} and needs about ${needs:.2f} in all, over its "
                                      f"${est.cap_usd:.2f} cap; raise the cap to go on"], needs_cap_usd=needs)


@router.post("/{run_id}/retry", response_model=RunOut, responses={422: {"model": ValidationProblem}})
async def retry(run_id: uuid.UUID, body: RunRetry | None = None, session: AsyncSession = Depends(get_session),
                user: User = Depends(current_user)) -> RunOut:
    """Try the failed steps again. Finished steps are kept, so only what failed is redone (and paid for)."""
    run = await _owned(session, user, run_id, lock=True)
    if run.status not in (RunStatus.failed, RunStatus.canceled):
        raise HTTPException(409, "only failed or canceled runs can be retried")
    if body and body.cap_usd is not None:
        run.cap_usd = Decimal(str(body.cap_usd))
    try:
        est = await _retry_estimate(session, user, run)
    except GenerationRequestError:  # a step that can't be priced says why itself when it starts
        est = None
    if est:
        await _check_room(session, user, run, est)
    await retry_run(session, run)
    await session.commit()
    await defer_advance(run.id)
    return await run_out(session, run)


async def _next_estimate(session: AsyncSession, user: User, run: PipelineRun) -> RunEstimateOut:
    return await _steps_estimate(session, user, run, *await still_to_make(session, run))


async def _next_must_fit(session: AsyncSession, user: User, run: PipelineRun) -> None:
    try:
        est = await _next_estimate(session, user, run)
    except Exception:  # a run that can't be planned or priced any more says why itself when it goes on
        return
    await _check_room(session, user, run, est)


@router.post("/{run_id}/revise/estimate", response_model=RunEstimateOut, responses={422: {"model": ValidationProblem}})
async def revise_estimate(run_id: uuid.UUID, body: RunRevise, session: AsyncSession = Depends(get_session),
                          user: User = Depends(current_user)) -> RunEstimateOut:
    """What a run would make again with that input, without changing it."""
    run = await _owned(session, user, run_id)
    with session.no_autoflush:  # changed in this session only: a write would hold rows the run's next step needs
        await _revise(session, user, run, body)
        return await _next_estimate(session, user, run)


@router.post("/{run_id}/revise", response_model=RunOut, responses={422: {"model": ValidationProblem}})
async def revise(run_id: uuid.UUID, body: RunRevise, session: AsyncSession = Depends(get_session),
                 user: User = Depends(current_user)) -> RunOut:
    """Change a run's input (e.g. rewrite shot 3). Steps whose inputs are unchanged keep their results; only the changed
    ones, and whatever depends on them, run again. A finished run keeps its result until there's a new one. Refused
    (`needs_cap_usd`) when what it makes again doesn't fit in the run's cap."""
    run = await _owned(session, user, run_id, lock=True)
    await _revise(session, user, run, body)
    return await _go_on(session, user, run, body.cap_usd)


async def _revise(session: AsyncSession, user: User, run: PipelineRun, body: RunRevise) -> None:
    recipe = _recipe(run.recipe)
    try:
        inp = recipe.Input.model_validate(body.input)
    except ValidationError as exc:
        raise GenerationRequestError(
            [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]) from None
    inp = await recipe.resolve(session, user.id, inp, get_registry())
    if errors := recipe.validate(inp, get_registry()):
        raise GenerationRequestError(errors)
    if run.status == RunStatus.canceled:
        raise HTTPException(409, "a canceled run can't be revised; start a new one")
    await revise_run(session, run, inp.model_dump(mode="json"))


async def _go_on(session: AsyncSession, user: User, run: PipelineRun, cap_usd: float | None) -> RunOut:
    """Start what a change to the run makes, if it fits in its cap."""
    if cap_usd is not None:
        run.cap_usd = Decimal(str(cap_usd))
    await _next_must_fit(session, user, run)
    await emit_run(session, run)
    await session.commit()
    await defer_advance(run.id)
    return await run_out(session, run)


@router.post("/{run_id}/steps/{key}/redo/estimate", response_model=RunEstimateOut,
             responses={422: {"model": ValidationProblem}})
async def redo_estimate(run_id: uuid.UUID, key: str, body: StepRedo, session: AsyncSession = Depends(get_session),
                        user: User = Depends(current_user)) -> RunEstimateOut:
    """What making that take again costs, with whatever is made from it (`by_key`), without starting it."""
    run = await _owned(session, user, run_id)
    with session.no_autoflush:  # changed in this session only: a write would hold rows the run's next step needs
        await _redo(session, run, key, body)
        return await _next_estimate(session, user, run)


@router.post("/{run_id}/steps/{key}/redo", response_model=RunOut, responses={422: {"model": ValidationProblem}})
async def redo(run_id: uuid.UUID, key: str, body: StepRedo, session: AsyncSession = Depends(get_session),
               user: User = Depends(current_user)) -> RunOut:
    """Make one finished take of a run (a picture, a clip, a line) again, or go back to the one before it. What was made
    from it is made again too, and the rest is kept. If the new take fails, the one there was stays. Refused
    (`needs_cap_usd`) when it doesn't fit in the run's cap."""
    run = await _owned(session, user, run_id, lock=True)
    await _redo(session, run, key, body)
    return await _go_on(session, user, run, body.cap_usd)


async def _redo(session: AsyncSession, run: PipelineRun, key: str, body: StepRedo) -> None:
    try:
        await redo_step(session, run, key, prompt=body.prompt, earlier=body.earlier)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/{run_id}/checkpoints/{key}/estimate", response_model=RunEstimateOut,
            responses={422: {"model": ValidationProblem}})
async def answer_estimate(run_id: uuid.UUID, key: str, session: AsyncSession = Depends(get_session),
                          user: User = Depends(current_user)) -> RunEstimateOut:
    """What the run makes once this waiting question is answered (with its first option). Steps that only a later one
    decides aren't known yet."""
    run = await _owned(session, user, run_id)
    step = (await session.execute(select(PipelineStep).where(PipelineStep.run_id == run.id, PipelineStep.key == key,
                                                             PipelineStep.status == StepStatus.waiting))).scalar_one_or_none()
    if step is None:
        raise HTTPException(404, f"no question {key!r} waiting in this run")
    with session.no_autoflush:  # answered in this session only: a write would hold rows the run's next step needs
        step.status = StepStatus.succeeded
        step.output = {"choice": str((step.input.get("options") or [{}])[0].get("value", "approve"))}
        return await _next_estimate(session, user, run)


@router.post("/{run_id}/checkpoints/{key}", response_model=RunOut, responses={422: {"model": ValidationProblem}})
async def answer_checkpoint(run_id: uuid.UUID, key: str, body: CheckpointAnswer,
                            session: AsyncSession = Depends(get_session),
                            user: User = Depends(current_user)) -> RunOut:
    """Answer a run's waiting question. Refused (`needs_cap_usd`) when what comes next doesn't fit in the run's cap."""
    run = await _owned(session, user, run_id, lock=True)
    if body.cap_usd is not None:
        run.cap_usd = Decimal(str(body.cap_usd))
    try:
        await resolve_checkpoint(session, run, key, body.choice)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await _next_must_fit(session, user, run)
    await session.commit()
    await defer_advance(run.id)
    return await run_out(session, run)
