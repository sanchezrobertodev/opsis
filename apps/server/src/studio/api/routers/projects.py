"""Projects (Cinema Studio films): a versioned document with revisions, a Claude shot plan, and each shot's takes.

Saves name the version they started from; a stale save gets 409 with the current version, so two tabs never
overwrite each other silently. Saves are kept as revisions that can be restored; unnamed autosaves keep one copy per
10 minutes. Takes are ordinary generations tagged with the project and shot (`project_id`, `shot_key`); the editor
picks them into the document.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.api.deps import current_user, get_session
from studio.api.schemas import AssetOut
from studio.api.serializers import asset_out
from studio.budget.guard import BudgetBlocked
from studio.characters.profile import profile_block
from studio.cinema.director_chat import DirectorTooLong, Turn, diff, revise
from studio.cinema.document import MAX_CAST, CinemaDocument, Scene
from studio.cinema.planner import MAX_SHOTS, ProposedCharacter, plan_shots
from studio.cinema.subtitles import Spoken, film_cues
from studio.db.models import (
    Asset,
    Element,
    ElementKind,
    Generation,
    GenerationAttempt,
    PipelineRun,
    Project,
    ProjectRevision,
    SpendLedger,
    User,
)
from studio.director.compiler import handle_of
from studio.director.elements import MENTION, unique_slug
from studio.domain.enums import SPENT, AssetKind
from studio.domain.fsm import preview_url
from studio.jutsu3d.document import Jutsu3dDocument, starter_scene
from studio.llm.client import LLMError, LLMUnavailable
from studio.media.ffmpeg import probe
from studio.pipelines.recipes.cinema import frame_kind
from studio.registry.loader import get_registry
from studio.storage.local import get_storage

router = APIRouter(prefix="/projects", tags=["projects"])

KINDS = {"cinema": CinemaDocument, "jutsu3d": Jutsu3dDocument}


class ProjectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = "cinema"
    title: str = Field(min_length=1, max_length=200)
    document: dict[str, Any] = Field(default_factory=dict)


class ProjectSave(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(description="The version this edit started from")
    title: str | None = Field(None, min_length=1, max_length=200)
    document: dict[str, Any]
    note: str = Field("", max_length=300)


class ProjectOut(BaseModel):
    id: uuid.UUID
    kind: str
    title: str
    version: int
    document: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class ProjectSummary(BaseModel):
    id: uuid.UUID
    kind: str
    title: str
    version: int
    scenes: int
    shots: int
    shots_with_takes: int
    objects: int = Field(0, description="3D scenes: how many objects")
    cover: AssetOut | None
    updated_at: datetime


class RevisionOut(BaseModel):
    version: int
    title: str
    note: str
    shots: int
    created_at: datetime


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    script: str = Field("", max_length=40000, description="Defaults to the project's saved script")
    logline: str = Field("", max_length=600, description="Defaults to the project's saved logline")
    cast: list[str] | None = Field(None, max_length=12, description="@mention slugs; defaults to the saved cast")
    notes: str = Field("", max_length=2000)
    max_shots: int = Field(12, ge=1, le=MAX_SHOTS)


class PlanOut(BaseModel):
    scenes: list[dict[str, Any]]
    characters: list[ProposedCharacter] = Field(
        description="People who recur but aren't in the cast, written into the scenes as @handle; save them with "
                    "POST /projects/{id}/cast")
    warnings: list[str]
    model: str
    mock: bool
    cost_usd: float


class DirectorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=4000)
    history: list[Turn] = Field(default_factory=list, max_length=40, description="Earlier turns, oldest first")
    scenes: list[dict[str, Any]] | None = Field(None, description="The storyboard on screen (autosave may not have "
                                                                  "stored it yet); defaults to the saved one")


class FieldChange(BaseModel):
    field: str
    before: Any = None
    after: Any = None


class StoryboardChange(BaseModel):
    kind: Literal["added", "removed", "moved", "changed"]
    scene_id: str
    shot_id: str | None = Field(None, description="None when the change is to the scene itself")
    label: str = Field(description="Shot 4, Shot 2 (was 5), or the scene heading")
    fields: list[FieldChange]


class DirectorOut(BaseModel):
    reply: str
    scenes: list[dict[str, Any]] = Field(description="The storyboard with the edits applied; apply it to keep them")
    changes: list[StoryboardChange] = Field(description="The diff against the storyboard that was sent")
    warnings: list[str]
    model: str
    mock: bool
    cost_usd: float


class TakeOut(BaseModel):
    generation_id: uuid.UUID | None = Field(description="None for a take cut or joined from others")
    frame: Literal["start", "end"] | None = Field(None, description="For hero frames: made as an opening frame or a "
                                                                    "closing one")
    shot_key: str
    made_by: str = Field("model", description="model; multi_shot (cut from a scene take); extend_after or "
                                              "extend_before (joined with a new part); edit; lipsync; region_edit")
    parent_asset_id: uuid.UUID | None = Field(None, description="The take this one was made from")
    lip_sync: str | None = Field(None, description="What was said over a lip-synced take, and how: another take with the "
                                                   "same one says the same")
    output_type: str
    status: str
    progress: float | None
    preview_url: str | None = Field(None, description="The latest frame while it renders (local ComfyUI)")
    error: str | None
    prompt: str
    asset: AssetOut | None
    created_at: datetime


# ---------------------------------------------------------------- helpers


def _validate(kind: str, document: dict[str, Any]) -> dict[str, Any]:
    model = KINDS.get(kind)
    if model is None:
        raise HTTPException(422, f"unknown project kind {kind!r}")
    try:
        return model.model_validate(document).model_dump(mode="json")
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}"
                                           for e in exc.errors())[:2000]) from None


async def _available(session: AsyncSession, user: User, ids: set[uuid.UUID]) -> set[uuid.UUID]:
    """Which of these assets the user still has. Locked FOR SHARE: a delete waits for this save to commit, or this save
    sees the asset gone (domain/removal.py)."""
    if not ids:
        return set()
    return set((await session.execute(select(Asset.id).where(
        Asset.id.in_(ids), Asset.user_id == user.id, Asset.deleted_at.is_(None)).with_for_update(read=True))).scalars())


PICKS = ("hero_asset_id", "end_asset_id", "take_asset_id")  # what a shot can pick: opening and closing frames, a take


def _referenced(kind: str, doc: dict[str, Any]) -> set[str]:
    """The assets a document points at: a film's picked frames and takes, a 3D scene's models and cover."""
    if kind == "jutsu3d":
        return Jutsu3dDocument.model_validate(doc).asset_ids()
    picks = {v for scene in doc.get("scenes", []) for shot in scene.get("shots", [])
             for v in (shot.get(field) for field in PICKS) if v}
    return picks | {a["asset_id"] for a in (doc.get("cut") or {}).get("audio", []) if a.get("asset_id")}


async def _check_assets(session: AsyncSession, user: User, doc: dict[str, Any], kind: str = "cinema") -> None:
    """Assets a document points at must be the user's own."""
    ids = _referenced(kind, doc)
    try:
        wanted = {uuid.UUID(i) for i in ids}
    except ValueError:
        raise HTTPException(422, "picked frames and takes must be asset ids") from None
    if missing := wanted - await _available(session, user, wanted):
        raise HTTPException(422, f"assets not found: {', '.join(sorted(map(str, missing)))}")


async def _drop_gone_picks(session: AsyncSession, user: User, doc: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """An old version may pick frames or takes, or use sounds, deleted since; unpick or remove those. Returns the
    document and how many."""
    sounds = (doc.get("cut") or {}).get("audio", [])
    picked = _picked(doc, None) | {uuid.UUID(a["asset_id"]) for a in sounds if _is_uuid(a.get("asset_id"))}
    gone = {str(a) for a in picked - await _available(session, user, picked)}
    cleared = 0

    def clean(shot: dict[str, Any]) -> dict[str, Any]:
        nonlocal cleared
        shot = dict(shot)
        for field in PICKS:
            value = shot.get(field)
            if value and (str(value) in gone or not _is_uuid(value)):
                shot[field] = None
                cleared += 1
        return shot

    scenes = [{**scene, "shots": [clean(s) for s in scene.get("shots", [])]} for scene in doc.get("scenes", [])]
    kept = [a for a in sounds if _is_uuid(a.get("asset_id")) and str(a["asset_id"]) not in gone]
    cleared += len(sounds) - len(kept)
    out = {**doc, "scenes": scenes}
    if "cut" in doc:
        out["cut"] = {**doc["cut"], "audio": kept}
    return out, cleared


def _is_uuid(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _out(p: Project) -> ProjectOut:
    return ProjectOut(id=p.id, kind=p.kind, title=p.title, version=p.version, document=p.document,
                      created_at=p.created_at, updated_at=p.updated_at)


async def _project(session: AsyncSession, user: User, project_id: uuid.UUID, *, lock: bool = False) -> Project:
    p = await session.get(Project, project_id, with_for_update=lock)
    if p is None or p.user_id != user.id or p.deleted_at is not None:
        raise HTTPException(404, "project not found")
    return p


def _shots(doc: dict[str, Any]) -> list[dict[str, Any]]:
    return [shot for scene in doc.get("scenes", []) for shot in scene.get("shots", [])]


AUTOSAVE_STEP = timedelta(minutes=10)  # unnamed saves this close together are one step in the history


def _revision(p: Project, note: str) -> ProjectRevision:
    return ProjectRevision(project_id=p.id, user_id=p.user_id, version=p.version, title=p.title,
                           document=p.document, note=note)


# ---------------------------------------------------------------- CRUD


@router.get("", response_model=list[ProjectSummary])
async def list_projects(kind: str | None = None, session: AsyncSession = Depends(get_session),
                        user: User = Depends(current_user)) -> list[ProjectSummary]:
    q = select(Project).where(Project.user_id == user.id, Project.deleted_at.is_(None))
    if kind:
        q = q.where(Project.kind == kind)
    projects = (await session.execute(q.order_by(Project.updated_at.desc()))).scalars().all()
    covers: dict[uuid.UUID, str] = {}
    for p in projects:
        picked = p.document.get("cover_asset_id") or next(
            (s.get("take_asset_id") or s.get("hero_asset_id") for s in _shots(p.document)
             if s.get("take_asset_id") or s.get("hero_asset_id")), None)
        if picked:
            covers[p.id] = picked
    assets = {str(a.id): a for a in (await session.execute(select(Asset).where(
        Asset.id.in_([uuid.UUID(c) for c in covers.values()]), Asset.user_id == user.id,
        Asset.deleted_at.is_(None)))).scalars()} if covers else {}
    return [ProjectSummary(
        id=p.id, kind=p.kind, title=p.title, version=p.version, scenes=len(p.document.get("scenes", [])),
        shots=len(_shots(p.document)), shots_with_takes=sum(1 for s in _shots(p.document) if s.get("take_asset_id")),
        objects=len(p.document.get("objects", [])),
        cover=asset_out(assets[covers[p.id]]) if covers.get(p.id) in assets else None, updated_at=p.updated_at,
    ) for p in projects]


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectIn, session: AsyncSession = Depends(get_session),
                         user: User = Depends(current_user)) -> ProjectOut:
    # a new 3D scene starts with a camera, a figure and the sun
    doc = _validate(body.kind, body.document or (starter_scene() if body.kind == "jutsu3d" else {}))
    await _check_assets(session, user, doc, body.kind)
    p = Project(user_id=user.id, kind=body.kind, title=body.title.strip(), document=doc, version=1)
    session.add(p)
    await session.flush()
    session.add(_revision(p, "Created"))
    await session.commit()
    return _out(p)


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(project_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                      user: User = Depends(current_user)) -> ProjectOut:
    return _out(await _project(session, user, project_id))


@router.put("/{project_id}", response_model=ProjectOut,
            responses={409: {"description": "Saved meanwhile; reload and reapply"}})
async def save_project(project_id: uuid.UUID, body: ProjectSave, session: AsyncSession = Depends(get_session),
                       user: User = Depends(current_user)) -> ProjectOut:
    p = await _project(session, user, project_id, lock=True)
    if body.version != p.version:
        raise HTTPException(409, f"this project was saved meanwhile (version {p.version}); reload to see it")
    doc = _validate(p.kind, body.document)
    await _check_assets(session, user, doc, p.kind)
    p.document, p.version = doc, p.version + 1
    if body.title:
        p.title = body.title.strip()
    p.updated_at = datetime.now(UTC)
    latest = (await session.execute(select(ProjectRevision).where(ProjectRevision.project_id == p.id)
                                    .order_by(ProjectRevision.version.desc()).limit(1))).scalar_one_or_none()
    if not body.note and latest is not None and not latest.note and latest.created_at > p.updated_at - AUTOSAVE_STEP:
        # an autosave a moment after the last: replace that copy of the film instead of keeping one per pause
        latest.version, latest.title, latest.document = p.version, p.title, p.document
    else:
        session.add(_revision(p, body.note))
    await session.commit()
    return _out(p)


@router.delete("/{project_id}", status_code=204)
async def delete_project(project_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                         user: User = Depends(current_user)) -> None:
    """Hide the project. Its takes stay in the library."""
    p = await _project(session, user, project_id, lock=True)
    p.deleted_at = datetime.now(UTC)
    await session.commit()


@router.get("/{project_id}/revisions", response_model=list[RevisionOut])
async def list_revisions(project_id: uuid.UUID, limit: int = Query(50, ge=1, le=200),
                         session: AsyncSession = Depends(get_session),
                         user: User = Depends(current_user)) -> list[RevisionOut]:
    p = await _project(session, user, project_id)
    rows = (await session.execute(select(ProjectRevision).where(ProjectRevision.project_id == p.id)
                                  .order_by(ProjectRevision.version.desc()).limit(limit))).scalars().all()
    return [RevisionOut(version=r.version, title=r.title, note=r.note, shots=len(_shots(r.document)),
                        created_at=r.created_at) for r in rows]


@router.post("/{project_id}/revisions/{version}/restore", response_model=ProjectOut)
async def restore_revision(project_id: uuid.UUID, version: int, session: AsyncSession = Depends(get_session),
                           user: User = Depends(current_user)) -> ProjectOut:
    """Make an earlier version current again (as a new version, so nothing is lost)."""
    p = await _project(session, user, project_id, lock=True)
    rev = (await session.execute(select(ProjectRevision).where(
        ProjectRevision.project_id == p.id, ProjectRevision.version == version))).scalar_one_or_none()
    if rev is None:
        raise HTTPException(404, f"no version {version}")
    # what was deleted since that version can't be referenced any more (a save would refuse it)
    if p.kind == "jutsu3d":
        scene = Jutsu3dDocument.model_validate(rev.document)
        refs = {uuid.UUID(a) for a in scene.asset_ids()}
        gone = {str(a) for a in refs - await _available(session, user, refs)}
        restored, cleared = scene.without_assets(gone)
        document = restored.model_dump(mode="json")
    else:
        document, cleared = await _drop_gone_picks(session, user, rev.document)
    p.document, p.title, p.version = document, rev.title, p.version + 1
    p.updated_at = datetime.now(UTC)
    note = f"Restored version {version}"
    if cleared:
        note += f"; {cleared} pick deleted since was cleared" if cleared == 1 else f"; {cleared} picks deleted since were cleared"
    session.add(_revision(p, note))
    await session.commit()
    return _out(p)


# ---------------------------------------------------------------- shot plan and takes


async def _cast(session: AsyncSession, user: User, slugs: list[str]) -> list[tuple[str, str]]:
    """The film's cast as Claude reads it where it writes their lines: each one's handle (a mention wearing a look
    matches on the handle alone), name and description, and a character's profile under them."""
    handles = list(dict.fromkeys(h for s in slugs if (h := handle_of("@" + s.strip().lstrip("@")))))
    if not handles:
        return []
    rows = (await session.execute(select(Element).where(
        Element.user_id == user.id, Element.slug.in_(handles), Element.deleted_at.is_(None)))).scalars().all()
    return [(e.slug, "\n".join(x for x in (f"{e.name}. {e.description}".strip(), profile_block(
        e.profile if e.kind == ElementKind.character else None)) if x)) for e in rows]


@router.post("/{project_id}/plan", response_model=PlanOut,
             responses={402: {"description": "Spending limit"}, 502: {"description": "Claude failed"},
                        503: {"description": "No Anthropic key"}})
async def plan(project_id: uuid.UUID, body: PlanIn, session: AsyncSession = Depends(get_session),
               user: User = Depends(current_user)) -> PlanOut:
    """Claude proposes scenes and shots for the script. Nothing is saved; apply the proposal to the document."""
    p = await _project(session, user, project_id)
    doc = CinemaDocument.model_validate(p.document)
    script, logline = body.script or doc.script, body.logline or doc.logline
    slugs = doc.cast if body.cast is None else body.cast
    if not (script.strip() or logline.strip()):
        raise HTTPException(422, "write a script or a logline first")
    cast = await _cast(session, user, slugs)
    try:
        result, scenes, characters, warnings = await plan_shots(session, user.id, script=script, logline=logline,
                                                                cast=cast,
                                                    notes=body.notes, max_shots=body.max_shots)
    except BudgetBlocked as exc:
        raise HTTPException(402, f"Planning would go over your spending limit: {exc}") from exc
    except LLMUnavailable as exc:
        raise HTTPException(503, exc.message) from exc
    except LLMError as exc:
        await session.commit()  # a refusal was still billed
        raise HTTPException(502, exc.message) from exc
    await session.commit()
    return PlanOut(scenes=[s.model_dump(mode="json") for s in scenes], characters=characters, warnings=warnings,
                   model=result.model, mock=result.mock, cost_usd=float(result.cost_usd))


class CastIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    characters: list[ProposedCharacter] = Field(min_length=1, max_length=MAX_CAST)
    scenes: list[dict[str, Any]] = Field(description="The proposed scenes, which mention them by handle")
    cast: list[str] = Field(default_factory=list, max_length=MAX_CAST,
                            description="The film's cast on screen (autosave may not have stored it yet)")


class CastMember(BaseModel):
    id: uuid.UUID
    handle: str = Field(description="What the plan called them")
    slug: str = Field(description="Their @mention name now; differs from the handle when that was taken")
    name: str


class CastOut(BaseModel):
    scenes: list[dict[str, Any]] = Field(description="The scenes with each handle replaced by the saved character's")
    cast: list[CastMember]


@router.post("/{project_id}/cast", response_model=CastOut, status_code=201)
async def save_cast(project_id: uuid.UUID, body: CastIn, session: AsyncSession = Depends(get_session),
                    user: User = Depends(current_user)) -> CastOut:
    """Save the plan's proposed characters as Elements and point the proposal's mentions at them. Nothing is saved
    to the film; apply the scenes and add the slugs to its cast (then draw their pictures with `cinema_cast`)."""
    p = await _project(session, user, project_id)
    cast = set(CinemaDocument.model_validate(p.document).cast) | set(body.cast)
    new = {c.handle.strip().lstrip("@").lower() for c in body.characters}
    if len(cast) + len(new) > MAX_CAST:
        raise HTTPException(422, f"a film's cast holds {MAX_CAST}; it has {len(cast)}, so keep at most "
                                 f"{max(0, MAX_CAST - len(cast))} of these")
    try:
        scenes = [Scene.model_validate(x) for x in body.scenes]
    except ValidationError as exc:
        raise HTTPException(422, f"those scenes don't read as a storyboard: {exc.errors()[0]['msg']}") from exc
    members: list[CastMember] = []
    for c in body.characters:
        handle = c.handle.strip().lstrip("@").lower()
        if any(m.handle == handle for m in members):
            continue
        e = Element(user_id=user.id, kind=ElementKind.character, name=c.name.strip()[:80],
                    slug=await unique_slug(session, user.id, handle), description=c.description.strip()[:600])
        session.add(e)
        await session.flush()
        members.append(CastMember(id=e.id, handle=handle, slug=e.slug, name=e.name))
    await session.commit()
    slugs = {m.handle: m.slug for m in members}

    def fix(text: str) -> str:
        return MENTION.sub(lambda m: f"@{slugs.get(m.group(1).lower(), m.group(1))}", text)

    out = []
    for scene in scenes:
        for shot in scene.shots:
            shot.action = fix(shot.action)
            for line in shot.lines:
                line.who = fix(line.who)
            for feeling in shot.direction.cast_emotions:
                feeling.who = fix(feeling.who)
        out.append(scene.model_dump(mode="json"))
    return CastOut(scenes=out, cast=members)


@router.post("/{project_id}/director", response_model=DirectorOut,
             responses={402: {"description": "Spending limit"}, 502: {"description": "Claude failed"},
                        503: {"description": "No Anthropic key"}})
async def director(project_id: uuid.UUID, body: DirectorIn, session: AsyncSession = Depends(get_session),
                   user: User = Depends(current_user)) -> DirectorOut:
    """The AI Director chat: Claude answers a request with edits to the storyboard, returned as proposed scenes and a
    diff. Nothing is saved; apply the scenes to the document to keep them."""
    p = await _project(session, user, project_id)
    if p.kind != "cinema":
        raise HTTPException(422, "the director works on films")
    stored = dict(p.document)
    if body.scenes is not None:
        stored["scenes"] = body.scenes
    try:
        doc = CinemaDocument.model_validate(stored)
    except ValidationError as exc:
        raise HTTPException(422, f"the storyboard sent isn't valid: {exc.errors()[0]['msg']}") from exc
    cast = await _cast(session, user, doc.cast)
    try:
        result, scenes, warnings = await revise(session, user.id, doc=doc, message=body.message,
                                                history=body.history, cast=cast)
    except DirectorTooLong as exc:
        raise HTTPException(422, str(exc)) from exc
    except BudgetBlocked as exc:
        raise HTTPException(402, f"Asking the director would go over your spending limit: {exc}") from exc
    except LLMUnavailable as exc:
        raise HTTPException(503, exc.message) from exc
    except LLMError as exc:
        await session.commit()  # a refusal was still billed
        raise HTTPException(502, exc.message) from exc
    await session.commit()
    return DirectorOut(reply=result.output.reply, scenes=[s.model_dump(mode="json") for s in scenes],
                       changes=[StoryboardChange(**c) for c in diff(doc.scenes, scenes)], warnings=warnings,
                       model=result.model, mock=result.mock, cost_usd=float(result.cost_usd))


TAKES_PAGE = 400  # newest generations and derived clips listed per kind; picked ones are always included


def _generation_take(g: Generation, a: Asset | None) -> TakeOut:
    parent = next((m["asset_id"] for m in g.request.get("media", []) if m.get("role") in ("input_video", "draft")), None)
    spec = get_registry().model(g.model_id)
    mode = spec.mode(g.mode) if spec else None
    ops = mode.ops if mode else []
    made_by = ("lipsync" if "lipsync" in ops else "sound" if "add_sound" in ops else "finish" if "finish" in ops
               else "edit") if parent else "model"
    lip_sync = json.dumps([g.model_id, g.mode, g.request.get("params"), next(
        (m["asset_id"] for m in g.request.get("media", []) if m.get("role") == "input_audio"), None)],
        sort_keys=True) if made_by == "lipsync" else None
    prompt = g.request.get("prompt", "")
    frame = frame_kind(prompt) if g.output_type == "image" else None
    return TakeOut(generation_id=g.id, shot_key=g.shot_key or "", output_type=g.output_type, status=g.status.value,
                   progress=g.progress, preview_url=preview_url(g), error=g.error_message, prompt=prompt, frame=frame,
                   created_at=g.created_at, made_by=made_by, parent_asset_id=parent, lip_sync=lip_sync,
                   asset=asset_out(a) if a else None)


def _derived_take(a: Asset) -> TakeOut:
    m = a.metadata_ or {}
    return TakeOut(generation_id=None, shot_key=m["shot_key"], made_by=m.get("made_by", "derived"),
                   parent_asset_id=m.get("parent_asset_id"), output_type=a.kind.value, status="succeeded",
                   progress=1.0, error=None, prompt=m.get("prompt", ""), asset=asset_out(a), created_at=a.created_at)


def _picked(doc: dict[str, Any], shot_key: str | None) -> set[uuid.UUID]:
    """Frames and takes the document has picked (for one shot, or all)."""
    out = set()
    for scene in doc.get("scenes", []):
        for shot in scene.get("shots", []):
            if shot_key and shot.get("id") != shot_key:
                continue
            for v in (shot.get(field) for field in PICKS):
                try:
                    out.add(uuid.UUID(str(v)))
                except ValueError:
                    continue
    return out


class DialogueOut(BaseModel):
    shot_key: str
    asset: AssetOut
    lip_synced: bool = Field(description="The shot's picked take was lip-synced to this track (its own sound is the "
                                         "same speech)")
    mixed: bool = Field(False, description="Sounds were added to the take around this speech: it's heard there, and would "
                                           "be heard twice on a track too")


LINEAGE_HOPS = 6


async def _speech_in(session: AsyncSession, user: User,
                     take_id: uuid.UUID) -> tuple[uuid.UUID | None, Literal["same", "mixed", "late", "replaced"]]:
    """The speech a take was lip-synced to, following a take made from another (extended, edited, given sound, cut from
    a scene) back to it. Also what the take's own sound is now: that speech; that speech among sounds added to it
    (`mixed`) or after a part joined before it (`late`); or a new soundtrack in its place (`replaced`)."""
    sound: Literal["same", "mixed", "late", "replaced"] = "same"
    current = await session.get(Asset, take_id)
    for _ in range(LINEAGE_HOPS):
        if current is None or current.user_id != user.id:
            break
        meta = current.metadata_ or {}
        parent = meta.get("parent_asset_id")
        if meta.get("made_by") == "extend_before" and sound != "replaced":
            sound = "late"
        if current.generation_id is not None:
            g = await session.get(Generation, current.generation_id)
            given = {m.get("role"): m.get("asset_id") for m in ((g.request or {}).get("media") or [])} if g is not None else {}
            if audio := given.get("input_audio"):
                return (uuid.UUID(audio) if _is_uuid(audio) else None), sound
            parent = given.get("input_video")
            spec = get_registry().model(g.model_id) if g is not None else None
            if spec and (mode := spec.mode(g.mode)) and "add_sound" in mode.ops:
                if "keeps-speech" not in spec.tags:
                    sound = "replaced"  # gone, whatever was made from this take since
                elif sound == "same":
                    sound = "mixed"
        if not parent or not _is_uuid(parent):
            break
        current = await session.get(Asset, uuid.UUID(parent))
    return None, sound


@router.get("/{project_id}/dialogue", response_model=list[DialogueOut])
async def list_dialogue(project_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                        user: User = Depends(current_user)) -> list[DialogueOut]:
    """Each shot's speech as its own track, for the cut's dialogue track: the audio the picked take was lip-synced
    to (a take extended or edited from a lip-synced one counts too), or else the newest dialogue track a takes run
    made for the shot (lines voiced and joined). A shot whose take carries its speech somewhere other than its
    start (a part joined before it) is left out: its own sound already has the speech, in the right place."""
    p = await _project(session, user, project_id)
    picks = {shot["id"]: shot.get("take_asset_id") for shot in _shots(p.document) if shot.get("id")}
    found: dict[str, tuple[uuid.UUID, str]] = {}
    in_take: set[str] = set()
    for shot, take_id in picks.items():
        if not take_id or not _is_uuid(take_id):
            continue
        audio, sound = await _speech_in(session, user, uuid.UUID(take_id))
        if audio is not None and sound == "late":
            in_take.add(shot)
        elif audio is not None:
            found[shot] = (audio, sound)

    runs = [str(r) for r in (await session.execute(select(PipelineRun.id).where(
        PipelineRun.user_id == user.id, PipelineRun.input["project_id"].astext == str(p.id)))).scalars()]
    meta = Asset.metadata_
    tracks = (await session.execute(select(Asset).where(
        Asset.user_id == user.id, Asset.deleted_at.is_(None), Asset.kind == AssetKind.audio,
        meta["pipeline_run_id"].astext.in_(runs), meta["shot_key"].astext.in_(list(picks)))
        .order_by(Asset.created_at.desc()))).scalars().all() if runs and picks else []
    for t in tracks:
        if t.metadata_["shot_key"] not in in_take:
            found.setdefault(t.metadata_["shot_key"], (t.id, "replaced"))

    rows = {a.id: a for a in (await session.execute(select(Asset).where(
        Asset.id.in_([aid for aid, _ in found.values()]), Asset.user_id == user.id,
        Asset.deleted_at.is_(None)))).scalars().all()} if found else {}
    for a in rows.values():
        if a.duration_ms is None:  # tracks joined before derived audio recorded its length
            a.duration_ms = (await probe(get_storage().path_for(a.storage_key))).duration_ms
    await session.commit()
    return [DialogueOut(shot_key=shot, asset=asset_out(rows[aid]), lip_synced=sound == "same", mixed=sound == "mixed")
            for shot, (aid, sound) in found.items() if aid in rows]


class SubtitlesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    speech: list[Spoken] = Field(max_length=300)
    tall: bool = Field(False, description="The film is taller than wide: shorter lines")


class SubtitleOut(BaseModel):
    start: float = Field(description="Seconds into the film")
    end: float
    text: str


class SubtitlesOut(BaseModel):
    cues: list[SubtitleOut]
    untimed: int = Field(description="Speech files whose words nobody timed, such as your own recordings: they get none")


@router.post("/{project_id}/subtitles", response_model=SubtitlesOut)
async def film_subtitles(project_id: uuid.UUID, body: SubtitlesIn, session: AsyncSession = Depends(get_session),
                         user: User = Depends(current_user)) -> SubtitlesOut:
    """The subtitles an export of the cut would write, for its preview. Reads only."""
    await _project(session, user, project_id)
    found, untimed = await film_cues(session, user.id, body.speech, tall=body.tall)
    return SubtitlesOut(cues=[SubtitleOut(start=c.start, end=c.end, text=c.text) for c in found], untimed=untimed)


class SpendOut(BaseModel):
    total_usd: float = Field(description="Every generation made for the film, including whole-scene takes")
    shots: dict[str, float] = Field(description="Spent per shot id, for generations made for one shot (frames, takes, "
                                                "voiced lines, lip syncs, extends and edits, their in-between steps too)")


@router.get("/{project_id}/spend", response_model=SpendOut)
async def project_spend(project_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                        user: User = Depends(current_user)) -> SpendOut:
    """What the film's generations have cost so far: every charge in the spend ledger for their attempts, so
    attempts a provider billed and then failed (or that failed over to another route) count too. Jobs still
    running count once they settle. What a run makes on the way to a shot's take (a changed moment, a redrawn frame)
    isn't a take, so it names no shot itself: its run does."""
    p = await _project(session, user, project_id)
    shot = func.coalesce(Generation.shot_key, PipelineRun.input["shot_key"].astext).label("shot")
    rows = (await session.execute(
        select(shot, func.sum(SpendLedger.amount_usd))
        .join(GenerationAttempt, GenerationAttempt.generation_id == Generation.id)
        .join(SpendLedger, SpendLedger.generation_attempt_id == GenerationAttempt.id)
        .outerjoin(PipelineRun, PipelineRun.id == Generation.group_id)
        .where(Generation.project_id == p.id, Generation.user_id == user.id, SpendLedger.user_id == user.id,
               SpendLedger.entry_type.in_(SPENT))
        .group_by("shot"))).all()
    shots = {key: float(usd) for key, usd in rows if key and usd}
    return SpendOut(total_usd=float(sum((usd for _, usd in rows if usd), start=0)), shots=shots)


@router.get("/{project_id}/takes", response_model=list[TakeOut])
async def list_takes(project_id: uuid.UUID, shot_key: str | None = None, session: AsyncSession = Depends(get_session),
                     user: User = Depends(current_user)) -> list[TakeOut]:
    """Hero frames and takes made for the project's shots, newest first, finished or not. Besides the generations
    made for a shot, this lists takes cut from a multi-shot scene take and takes extended or edited from another
    (derived clips whose metadata names the project and shot), each with the take it came from. Takes the document
    has picked are always listed, however old, so the storyboard and the cut can show and export them; files a shot
    picked from the library aren't takes, so the editor reads those itself (`withPicks` in the web app)."""
    p = await _project(session, user, project_id)
    q = select(Generation).where(Generation.project_id == p.id, Generation.user_id == user.id,
                                 Generation.shot_key.is_not(None), Generation.deleted_at.is_(None))
    if shot_key:
        q = q.where(Generation.shot_key == shot_key)
    gens = list((await session.execute(q.order_by(Generation.created_at.desc()).limit(TAKES_PAGE))).scalars().all())
    assets = (await session.execute(select(Asset).where(
        Asset.generation_id.in_([g.id for g in gens]), Asset.user_id == user.id, Asset.deleted_at.is_(None))
        .order_by(Asset.output_index))).scalars().all() if gens else []
    by_gen: dict[uuid.UUID, list[Asset]] = {}
    for a in assets:
        by_gen.setdefault(a.generation_id, []).append(a)
    out = [_generation_take(g, a) for g in gens for a in (by_gen.get(g.id) or [None])]

    meta = Asset.metadata_
    dq = select(Asset).where(Asset.user_id == user.id, Asset.deleted_at.is_(None), Asset.generation_id.is_(None),
                             meta["project_id"].astext == str(p.id), meta["shot_key"].astext.is_not(None))
    if shot_key:
        dq = dq.where(meta["shot_key"].astext == shot_key)
    out += [_derived_take(a) for a in
            (await session.execute(dq.order_by(Asset.created_at.desc()).limit(TAKES_PAGE))).scalars().all()]

    # picked takes older than the newest page
    listed = {t.asset.id for t in out if t.asset}
    if missing := _picked(p.document, shot_key) - listed:
        rows = (await session.execute(select(Asset).where(
            Asset.id.in_(missing), Asset.user_id == user.id, Asset.deleted_at.is_(None)))).scalars().all()
        made_by = {g.id: g for g in (await session.execute(select(Generation).where(
            Generation.id.in_([a.generation_id for a in rows if a.generation_id])))).scalars().all()}
        for a in rows:
            g = made_by.get(a.generation_id) if a.generation_id else None
            if g is not None and g.project_id == p.id and g.shot_key:
                out.append(_generation_take(g, a))
            elif g is None and (a.metadata_ or {}).get("project_id") == str(p.id) and (a.metadata_ or {}).get("shot_key"):
                out.append(_derived_take(a))
    return sorted(out, key=lambda t: t.created_at, reverse=True)
