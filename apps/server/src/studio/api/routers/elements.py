"""Characters, locations, props and styles (Elements), and casts: saved groups of characters. Mention one as
`@handle` in any prompt, a character's look as `@handle:look`. A character also has a profile (how they behave and
talk, for the lines writers give them) and a likeness check (Claude compares a take with their pictures)."""

from __future__ import annotations

import contextlib
import shutil
import uuid
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path as FilePath
from typing import Any, Literal

import anyio
from fastapi import APIRouter, Depends, HTTPException, Path, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from studio.api.deps import current_user, get_session
from studio.api.routers.assets import file_type, store_file
from studio.api.schemas import AssetOut
from studio.api.serializers import asset_out
from studio.budget import modes
from studio.budget.guard import BudgetBlocked
from studio.characters import bundle
from studio.characters.likeness import MAX_REFERENCES, Likeness, check_likeness
from studio.characters.profile import ElementProfile, draft_profile
from studio.config import get_settings
from studio.db.base import uuid7
from studio.db.models import (
    Asset,
    Channel,
    Element,
    ElementAsset,
    ElementKind,
    ElementMember,
    Generation,
    User,
)
from studio.director.elements import (
    CAST_SIZE,
    LOOK_SLUG,
    UNATTACHED_VIEWS,
    ElementLook,
    View,
    cast_members,
    identities,
    slugify,
    unique_slug,
)
from studio.domain.enums import AssetKind, AssetSource, AssetStatus
from studio.llm.client import LLMError, LLMUnavailable
from studio.llm.images import ImageError, load
from studio.media.ffmpeg import ffmpeg
from studio.providers import elevenlabs
from studio.providers.base import ProviderError
from studio.registry.loader import get_registry
from studio.registry.schema import EnumParam
from studio.storage.local import get_storage
from studio.worker.tasks.assets import defer_derive

router = APIRouter(prefix="/elements", tags=["elements"])

Kind = Literal["character", "location", "prop", "style", "voice", "cast"]


class ElementImageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: uuid.UUID
    view: View = "front"
    look: str | None = Field(None, pattern=LOOK_SLUG, description="The character's look this picture shows "
                                                                   "(`@handle:look`); none for a main picture")


class VoiceIn(BaseModel):
    """The voice a character speaks with: a text-to-speech model and its params (e.g. voice_id)."""

    model_config = ConfigDict(extra="forbid")
    model_id: str = "eleven-v4"
    params: dict[str, Any] = {}
    sample_asset_id: uuid.UUID | None = Field(
        None, description="A recording of the voice (2-30 s): models that take reference audio speak with it")


def _check_voice(voice: VoiceIn) -> dict[str, Any]:
    from studio.pipelines.recipes.common import mode_with_op
    from studio.registry.validate import RequestError, normalize

    spec = get_registry().model(voice.model_id)
    mode = mode_with_op(spec, "tts") if spec else None
    if spec is None or mode is None:
        raise HTTPException(422, f"{voice.model_id!r} can't speak")
    try:
        req = normalize(spec, mode.id, "voice check", voice.params, [])
    except RequestError as exc:
        raise HTTPException(422, "; ".join(exc.errors)) from None
    if unknown := [w for w in req.warnings if "unknown parameter" in w]:
        raise HTTPException(422, "; ".join(unknown))
    out: dict[str, Any] = {"model_id": spec.id, "params": {k: v for k, v in voice.params.items() if v is not None}}
    if voice.sample_asset_id:
        out["sample_asset_id"] = str(voice.sample_asset_id)
    return out


SAMPLE_SECONDS = (2, 30)  # H3 takes 2-15 s of reference audio, Seedance up to 30 s


async def _check_sample(session: AsyncSession, user: User, voice: VoiceIn | None) -> None:
    """A voice sample must be one of your recordings, ready, and 2-30 s long."""
    if voice is None or voice.sample_asset_id is None:
        return
    a = (await _owned_assets(session, user, [voice.sample_asset_id], images=False))[voice.sample_asset_id]
    seconds = (a.duration_ms or 0) / 1000
    if a.kind != AssetKind.audio or a.status != AssetStatus.ready:
        raise HTTPException(422, "a voice sample must be a recording (an audio file)")
    if not SAMPLE_SECONDS[0] <= seconds <= SAMPLE_SECONDS[1]:
        raise HTTPException(422, f"a voice sample must last {SAMPLE_SECONDS[0]} to {SAMPLE_SECONDS[1]} s "
                                 f"(this one is {seconds:.0f} s); 5 to 15 s of clear speech works best")


class ElementCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Kind = "character"
    name: str = Field(min_length=1, max_length=80)
    description: str = Field("", max_length=600)
    attributes: dict[str, Any] = {}
    images: list[ElementImageIn] = []
    voice: VoiceIn | None = None
    members: list[uuid.UUID] | None = Field(None, description="A cast (group)'s characters, 2-8, in order")
    profile: ElementProfile | None = Field(None, description="A character's personality, backstory, catchphrases and "
                                                             "how they talk")


class ElementPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Kind | None = None
    name: str | None = Field(None, min_length=1, max_length=80)
    description: str | None = Field(None, max_length=600)
    attributes: dict[str, Any] | None = Field(None, description="Merged into the saved attributes by key (a key "
                                                                "set to null is removed), so others are kept")
    cover_asset_id: uuid.UUID | None = None
    voice: VoiceIn | None = Field(None, description="Set the voice; `clear_voice` removes it")
    clear_voice: bool = False
    clear_lora: str | None = Field(None, max_length=80, description="Forget the trained identity for this LoRA base "
                                                                   "(the LoRA files stay in the library)")
    members: list[uuid.UUID] | None = Field(None, description="A cast (group)'s characters, all of them, in order")
    profile: ElementProfile | None = Field(None, description="A character's profile: the fields sent replace the "
                                                             "saved ones, the others are kept")

    @field_validator("clear_lora", mode="before")
    @classmethod
    def _old_page(cls, v: Any) -> Any:
        return None if v is False else v  # a page loaded before identities were per base sends false with every save


class ElementImagePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    look: str | None = Field(None, pattern=LOOK_SLUG, description="Make it a picture of this look; null makes it a "
                                                                   "main picture again")
    view: View | None = None
    primary: bool | None = Field(None, description="True makes it the picture a mention attaches first")


class ElementImageOut(BaseModel):
    asset: AssetOut
    view: str
    is_primary: bool
    look: str | None = None


class ElementMemberOut(BaseModel):
    id: uuid.UUID
    name: str
    handle: str
    cover: AssetOut | None


class ElementOut(BaseModel):
    id: uuid.UUID
    kind: Kind
    name: str
    slug: str
    handle: str
    description: str
    attributes: dict[str, Any]
    voice: dict[str, Any] | None = Field(None, description="{model_id, params}: how this character speaks")
    lora: dict[str, dict[str, Any]] | None = Field(
        None, description="Trained identities by LoRA base: {base: {base, trigger, low, high, steps, run_id, "
                          "trained_at}}; a model with the lora strategy loads its base's when the character is mentioned")
    cover: AssetOut | None
    images: list[ElementImageOut]
    looks: dict[str, ElementLook] = Field({}, description="A character's looks by handle (`@handle:look`)")
    members: list[ElementMemberOut] = Field([], description="A cast (group)'s characters in order; none for other kinds")
    profile: ElementProfile = Field(ElementProfile(),
                                    description="A character's personality, backstory, catchphrases and how they talk")
    created_at: datetime


async def _owned_assets(session: AsyncSession, user: User, ids: list[uuid.UUID],
                        images: bool = True) -> dict[uuid.UUID, Asset]:
    # FOR SHARE: a delete waits for this save, or this save sees the asset gone (domain/removal.py)
    rows = (await session.execute(select(Asset).where(
        Asset.id.in_(ids), Asset.user_id == user.id, Asset.deleted_at.is_(None)).with_for_update(read=True))).scalars().all()
    found = {a.id: a for a in rows}
    missing = [str(i) for i in ids if i not in found]
    if missing:
        raise HTTPException(422, f"assets not found: {', '.join(missing)}")
    bad = [str(a.id) for a in rows if a.kind.value != "image"]
    if images and bad:
        raise HTTPException(422, "reference images must be images")
    return found


def _aside(look: str | None, view: str) -> bool:
    """A look's picture or a grid sheet, which a plain mention never attaches: never the cover or the primary one."""
    return bool(look) or view in UNATTACHED_VIEWS


async def _out(session: AsyncSession, e: Element) -> ElementOut:
    return (await _outs(session, [e]))[0]


async def _outs(session: AsyncSession, elements: list[Element]) -> list[ElementOut]:
    """Elements with their pictures and their casts' members, in two queries however many there are."""
    crews = await cast_members(session, [e.id for e in elements if e.kind == ElementKind.cast])
    pictured = {e.id for e in elements} | {m.id for crew in crews.values() for m in crew}
    images: dict[uuid.UUID, list[ElementImageOut]] = {i: [] for i in pictured}
    for link, a in (await session.execute(
        select(ElementAsset, Asset).join(Asset, Asset.id == ElementAsset.asset_id)
        .where(ElementAsset.element_id.in_(pictured), Asset.deleted_at.is_(None))
        .order_by(ElementAsset.is_primary.desc(), ElementAsset.sort)
    )).all():
        images[link.element_id].append(
            ElementImageOut(asset=asset_out(a), view=link.view, is_primary=link.is_primary, look=link.look))

    def cover(e: Element) -> AssetOut | None:
        mine = images[e.id]
        return next((i.asset for i in mine if str(i.asset.id) == str(e.cover_asset_id)),
                    next((i.asset for i in mine if not _aside(i.look, i.view)), None))

    return [ElementOut(id=e.id, kind=e.kind.value, name=e.name, slug=e.slug, handle=f"@{e.slug}",
                       description=e.description, attributes=e.attributes or {}, voice=e.voice or None,
                       lora=identities(e.lora) or None, cover=cover(e), images=images[e.id], looks=e.looks or {},
                       members=[ElementMemberOut(id=m.id, name=m.name, handle=f"@{m.slug}", cover=cover(m))
                                for m in crews.get(e.id, [])],
                       profile=ElementProfile.model_validate(e.profile or {}), created_at=e.created_at)
            for e in elements]


async def _get(session: AsyncSession, user: User, element_id: uuid.UUID, lock: bool = False) -> Element:
    e = await session.get(Element, element_id, with_for_update=lock)
    if e is None or e.user_id != user.id or e.deleted_at is not None:
        raise HTTPException(404, "element not found")
    return e


async def _members(session: AsyncSession, user: User, ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """A cast's characters: 2-8 of yours, each once. FOR SHARE, like pictures: a character being deleted meanwhile is
    either found gone, or waits for this save and then leaves the cast."""
    ids = list(dict.fromkeys(ids))
    if not CAST_SIZE[0] <= len(ids) <= CAST_SIZE[1]:
        raise HTTPException(422, f"a cast (group) has {CAST_SIZE[0]} to {CAST_SIZE[1]} different characters")
    found = set((await session.execute(select(Element.id).where(
        Element.id.in_(ids), Element.user_id == user.id, Element.kind == ElementKind.character,
        Element.deleted_at.is_(None)).with_for_update(read=True))).scalars())
    if missing := [str(i) for i in ids if i not in found]:
        raise HTTPException(422, f"a cast (group) holds only your characters; these aren't: {', '.join(missing)}")
    return ids


def _add_members(session: AsyncSession, user: User, e: Element, ids: list[uuid.UUID]) -> None:
    session.add_all(ElementMember(group_id=e.id, member_id=m, user_id=user.id, sort=n) for n, m in enumerate(ids))


def _check_looks(e: Element, looks: Iterable[str | None]) -> None:
    if unknown := sorted({x for x in looks if x and x not in (e.looks or {})}):
        raise HTTPException(422, f"@{e.slug} has no look called {', '.join(unknown)}; make the look first")


@router.get("", response_model=list[ElementOut])
async def list_elements(kind: Kind | None = None, q: str | None = Query(None, max_length=60),
                        session: AsyncSession = Depends(get_session),
                        user: User = Depends(current_user)) -> list[ElementOut]:
    stmt = select(Element).where(Element.user_id == user.id, Element.deleted_at.is_(None))
    if kind:
        stmt = stmt.where(Element.kind == ElementKind(kind))
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(func.lower(Element.name).like(like) | Element.slug.like(like))
    rows = (await session.execute(stmt.order_by(Element.updated_at.desc()).limit(200))).scalars().all()
    return await _outs(session, list(rows))


@router.post("", response_model=ElementOut, status_code=201)
async def create_element(body: ElementCreate, session: AsyncSession = Depends(get_session),
                         user: User = Depends(current_user)) -> ElementOut:
    if (body.kind == "cast") != (body.members is not None):
        raise HTTPException(422, "a cast (group) needs its characters (members), and only a cast has them")
    if any(i.look for i in body.images):
        raise HTTPException(422, "a new character has no looks yet: add a look's pictures once it's made")
    if body.profile is not None and body.kind != "character":
        raise HTTPException(422, "only characters have a profile")
    members = await _members(session, user, body.members) if body.members is not None else []
    assets = await _owned_assets(session, user, [i.asset_id for i in body.images])
    await _check_sample(session, user, body.voice)
    e = Element(user_id=user.id, kind=ElementKind(body.kind), name=body.name.strip(),
                slug=await unique_slug(session, user.id, body.name), description=body.description.strip(),
                attributes=body.attributes, voice=_check_voice(body.voice) if body.voice else {},
                profile=body.profile.model_dump() if body.profile else {})
    session.add(e)
    await session.flush()
    _add_members(session, user, e, members)
    first = next((i for i in body.images if not _aside(i.look, i.view)), None)  # never a grid sheet
    for n, img in enumerate(body.images):
        session.add(ElementAsset(element_id=e.id, asset_id=assets[img.asset_id].id, view=img.view,
                                 is_primary=img is first, sort=n))
    if first is not None:
        e.cover_asset_id = first.asset_id
    await session.commit()
    return await _out(session, e)


SAMPLE_MAX_BYTES = 25 << 20
SAMPLES_MAX_BYTES = 50 << 20
STAND_IN = "mock-voice-"  # how a voice cloned in mock mode starts


class CloneVoiceIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    samples: list[uuid.UUID] = Field(min_length=1, max_length=5, description="Recordings of the voice (audio or clips)")
    remove_background_noise: bool = False
    consent: Literal[True] = Field(description="The speaker agreed to having their voice cloned")


@router.post("/clone-voice", response_model=ElementOut, status_code=201,
             responses={502: {"description": "The voice service refused or failed"}})
async def clone_voice(body: CloneVoiceIn, session: AsyncSession = Depends(get_session),
                      user: User = Depends(current_user)) -> ElementOut:
    """Make a voice from recordings (an ElevenLabs instant clone) and keep it as a voice you can pick anywhere.
    In mock mode nothing is sent and a stand-in voice is made."""
    assets = await _owned_assets(session, user, body.samples, images=False)
    sounds = [a for a in assets.values() if a.kind in (AssetKind.audio, AssetKind.video) and a.has_audio is not False]
    if len(sounds) != len(body.samples):
        raise HTTPException(422, "every sample must be a recording or a clip with sound")
    if any((a.size_bytes or 0) > SAMPLE_MAX_BYTES for a in sounds) or \
            sum(a.size_bytes or 0 for a in sounds) > SAMPLES_MAX_BYTES:
        raise HTTPException(422, f"keep each sample under {SAMPLE_MAX_BYTES >> 20} MB and all of them under "
                                 f"{SAMPLES_MAX_BYTES >> 20} MB; a minute or two of clear speech is plenty")
    mode = (await modes.current(session, user.id)).provider
    live = mode == "live" or (mode == "mixed" and any(r.endswith("@elevenlabs") for r in get_settings().live_routes))
    if not live:  # mock, or mixed without an ElevenLabs route allowed: nothing leaves the studio
        voice_id = f"{STAND_IN}{uuid.uuid4().hex[:12]}"
    else:
        storage = get_storage()
        work = storage.temp_dir() / f"clone-{uuid.uuid4().hex}"
        work.mkdir(parents=True)
        try:
            files = []
            for i, a in enumerate(sounds):
                path = storage.path_for(a.storage_key)
                if a.kind == AssetKind.video:  # the voice service takes audio: the clip's sound
                    path = work / f"sample_{i}.mp3"
                    await ffmpeg("-i", str(storage.path_for(a.storage_key)), "-vn", "-c:a", "libmp3lame", str(path))
                files.append(path)
            voice_id = await elevenlabs.clone_voice(body.name.strip(), files,
                                                    remove_background_noise=body.remove_background_noise)
        except ProviderError as exc:
            raise HTTPException(502, f"ElevenLabs couldn't clone the voice: {exc.message}") from exc
        finally:
            shutil.rmtree(work, ignore_errors=True)
    # a short recording of it, for models that take reference audio (H3 takes 2-15 s)
    sample = next((a for a in sounds if a.kind == AssetKind.audio and 2 <= (a.duration_ms or 0) / 1000 <= 15), None)
    e = Element(user_id=user.id, kind=ElementKind.voice, name=body.name.strip(),
                slug=await unique_slug(session, user.id, body.name), description="",
                attributes={"samples": [str(a.id) for a in sounds]},
                voice={"model_id": "eleven-v4", "params": {"voice_id": voice_id},
                       **({"sample_asset_id": str(sample.id)} if sample else {})},
                cloned_voice_id=voice_id if live else None)
    session.add(e)
    await session.commit()
    return await _out(session, e)


@router.get("/{element_id}", response_model=ElementOut)
async def get_element(element_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                      user: User = Depends(current_user)) -> ElementOut:
    return await _out(session, await _get(session, user, element_id))


@router.patch("/{element_id}", response_model=ElementOut)
async def patch_element(element_id: uuid.UUID, body: ElementPatch, session: AsyncSession = Depends(get_session),
                        user: User = Depends(current_user)) -> ElementOut:
    e = await _get(session, user, element_id, lock=True)
    if body.kind is not None and (body.kind == "cast") != (e.kind == ElementKind.cast):
        raise HTTPException(422, "a cast (group) stays a cast, and nothing else becomes one")
    if body.profile is not None and (body.kind or e.kind.value) != "character":
        raise HTTPException(422, "only characters have a profile")
    if body.members is not None:
        if e.kind != ElementKind.cast:
            raise HTTPException(422, "only a cast (group) has members")
        members = await _members(session, user, body.members)
        await session.execute(delete(ElementMember).where(ElementMember.group_id == e.id))
        _add_members(session, user, e, members)
    if body.name is not None and body.name.strip() != e.name:
        e.name = body.name.strip()
        e.slug = await unique_slug(session, user.id, e.name, exclude=e.id)
    if body.kind is not None:
        if e.kind == ElementKind.character and body.kind != "character":  # a cast holds characters only
            await session.execute(delete(ElementMember).where(ElementMember.member_id == e.id))
        e.kind = ElementKind(body.kind)
    if body.description is not None:
        e.description = body.description.strip()
    if body.attributes is not None:
        e.attributes = {k: v for k, v in {**(e.attributes or {}), **body.attributes}.items() if v is not None}
    if body.cover_asset_id is not None:
        await _owned_assets(session, user, [body.cover_asset_id])  # only a picture of yours can be the cover
        e.cover_asset_id = body.cover_asset_id
    if body.voice is not None:
        await _check_sample(session, user, body.voice)
        e.voice = _check_voice(body.voice)
    elif body.clear_voice:
        e.voice = {}
    if body.clear_lora:
        e.lora = {base: ident for base, ident in identities(e.lora).items() if base != body.clear_lora}
    if body.profile is not None:
        e.profile = {**(e.profile or {}), **body.profile.model_dump(exclude_unset=True)}
    await session.commit()
    return await _out(session, e)


@router.delete("/{element_id}", status_code=204)
async def delete_element(element_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                         user: User = Depends(current_user)) -> None:
    e = await _get(session, user, element_id, lock=True)
    if e.cloned_voice_id:  # only a voice the clone endpoint made, never an id typed into the element
        try:  # free the account's voice slot; keep ours if that fails, so the slot isn't lost track of
            await elevenlabs.delete_voice(e.cloned_voice_id)
        except ProviderError as exc:
            raise HTTPException(502, f"ElevenLabs couldn't remove the voice: {exc.message}") from exc
    # cloned here, so no one can speak with it now (the element's own voice may have been changed or cleared since)
    own = ((e.voice or {}).get("params") or {}).get("voice_id") or ""
    if gone := e.cloned_voice_id or (own if own.startswith(STAND_IN) and (e.attributes or {}).get("samples") else None):
        await _forget_voice(session, user, gone)
    e.deleted_at = datetime.now(UTC)
    e.slug = f"{e.slug[:29]}-del-{uuid.uuid4().hex[:6]}"  # frees the handle for reuse; fits slug's 40 characters
    # a character leaves the casts it was in; a cast lets its characters go
    await session.execute(delete(ElementMember).where(
        or_(ElementMember.group_id == e.id, ElementMember.member_id == e.id)))
    await session.commit()


async def _forget_voice(session: AsyncSession, user: User, voice_id: str) -> None:
    """Take a voice that's gone off your characters and channels, which would fail asking for it."""
    speakers = await session.execute(select(Element).where(
        Element.user_id == user.id, Element.kind != ElementKind.voice, Element.deleted_at.is_(None),
        Element.voice["params"]["voice_id"].astext == voice_id))
    for x in speakers.scalars():
        params = {k: v for k, v in x.voice["params"].items() if k != "voice_id"}
        x.voice = {**x.voice, "params": params} if params or x.voice.get("sample_asset_id") else {}
    channels = await session.execute(select(Channel).where(
        Channel.user_id == user.id, Channel.deleted_at.is_(None),
        Channel.defaults["voice"]["voice_id"].astext == voice_id))
    for c in channels.scalars():
        c.defaults = {**c.defaults, "voice": {k: v for k, v in c.defaults["voice"].items() if k != "voice_id"}}


@router.post("/{element_id}/images", response_model=ElementOut)
async def add_images(element_id: uuid.UUID, body: list[ElementImageIn], session: AsyncSession = Depends(get_session),
                     user: User = Depends(current_user)) -> ElementOut:
    e = await _get(session, user, element_id, lock=True)
    _check_looks(e, (i.look for i in body))
    await _owned_assets(session, user, [i.asset_id for i in body])
    existing = set((await session.execute(select(ElementAsset.asset_id).where(
        ElementAsset.element_id == e.id))).scalars())
    count = len(existing)
    for img in body:
        if img.asset_id in existing:
            continue
        session.add(ElementAsset(element_id=e.id, asset_id=img.asset_id, view=img.view, sort=count, look=img.look,
                                 is_primary=count == 0 and not _aside(img.look, img.view)))
        count += 1
    if e.cover_asset_id is None and (main := [i for i in body if not _aside(i.look, i.view)]):
        e.cover_asset_id = main[0].asset_id
    e.updated_at = datetime.now(UTC)
    await session.commit()
    return await _out(session, e)


@router.delete("/{element_id}/images/{asset_id}", response_model=ElementOut)
async def remove_image(element_id: uuid.UUID, asset_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                       user: User = Depends(current_user)) -> ElementOut:
    e = await _get(session, user, element_id, lock=True)
    link = await session.get(ElementAsset, (e.id, asset_id))
    if link is None:
        raise HTTPException(404, "image not attached to this element")
    await session.delete(link)
    if e.cover_asset_id == asset_id:
        e.cover_asset_id = None
    await session.commit()
    return await _out(session, e)


@router.patch("/{element_id}/images/{asset_id}", response_model=ElementOut)
async def patch_image(element_id: uuid.UUID, asset_id: uuid.UUID, body: ElementImagePatch,
                      session: AsyncSession = Depends(get_session), user: User = Depends(current_user)) -> ElementOut:
    """Change one of an element's pictures: the look it shows (null: a main picture again), its view, or make it the
    first of its pictures (the main ones, or its look's), the one a mention attaches first; the first main picture is
    also the cover."""
    e = await _get(session, user, element_id, lock=True)
    link = await session.get(ElementAsset, (e.id, asset_id))
    if link is None:
        raise HTTPException(404, "image not attached to this element")
    if "look" in body.model_fields_set and body.look != link.look:
        _check_looks(e, [body.look])
        link.look, link.is_primary = body.look, False
        if body.look and e.cover_asset_id == asset_id:  # a look's picture never covers
            e.cover_asset_id = None
    if body.view is not None:
        link.view = body.view
    if link.view in UNATTACHED_VIEWS:  # a grid sheet is never attached, so it never comes first or covers
        if body.primary:
            raise HTTPException(422, "a grid sheet is never attached, so it can't come first")
        link.is_primary = False
        if e.cover_asset_id == asset_id:
            e.cover_asset_id = None
    if body.primary:
        same = ElementAsset.look.is_(None) if link.look is None else ElementAsset.look == link.look
        await session.execute(update(ElementAsset).where(
            ElementAsset.element_id == e.id, ElementAsset.asset_id != asset_id, same).values(is_primary=False))
        if link.look is None:
            e.cover_asset_id = asset_id
    if body.primary is not None:
        link.is_primary = body.primary
    e.updated_at = datetime.now(UTC)
    await session.commit()
    return await _out(session, e)


@router.put("/{element_id}/looks/{look}", response_model=ElementOut)
async def put_look(element_id: uuid.UUID, body: ElementLook, look: str = Path(pattern=LOOK_SLUG),
                   session: AsyncSession = Depends(get_session), user: User = Depends(current_user)) -> ElementOut:
    """Make or rename one of a character's looks (`@handle:look`). Its pictures are the ones kept with that `look`,
    which the `character_look` recipe draws."""
    e = await _get(session, user, element_id, lock=True)
    if e.kind != ElementKind.character:
        raise HTTPException(422, "only characters have looks")
    e.looks = {**(e.looks or {}), look: body.model_dump()}
    e.updated_at = datetime.now(UTC)
    await session.commit()
    return await _out(session, e)


@router.delete("/{element_id}/looks/{look}", response_model=ElementOut)
async def delete_look(element_id: uuid.UUID, look: str = Path(pattern=LOOK_SLUG),
                      session: AsyncSession = Depends(get_session), user: User = Depends(current_user)) -> ElementOut:
    """Forget a look. Its pictures leave the character rather than become main ones; they stay in the library."""
    e = await _get(session, user, element_id, lock=True)
    if look not in (e.looks or {}):
        raise HTTPException(404, f"@{e.slug} has no look called {look}")
    gone = set((await session.execute(delete(ElementAsset).where(
        ElementAsset.element_id == e.id, ElementAsset.look == look).returning(ElementAsset.asset_id))).scalars())
    if e.cover_asset_id in gone:
        e.cover_asset_id = None
    e.looks = {k: v for k, v in e.looks.items() if k != look}
    e.updated_at = datetime.now(UTC)
    await session.commit()
    return await _out(session, e)


# ---------------------------------------------------------------- export and import (a zip)


def _portable_voice(voice: dict[str, Any]) -> bundle.BundleVoice | None:
    """A voice as another studio can use it: its model and params, without an id only this studio's accounts know
    (a cloned or stand-in voice: an open choice that isn't one of the model's own) or its recording."""
    spec = get_registry().model(str(voice.get("model_id") or ""))
    if spec is None:
        return None
    params = {k: v for k, v in (voice.get("params") or {}).items()
              if not (isinstance(p := spec.param(k), EnumParam) and p.open and v not in p.options and v not in p.replaced)}
    return bundle.BundleVoice(model_id=spec.id, params=params)


@contextlib.contextmanager
def _in_zip(name: str) -> Iterator[None]:
    """An upload check that refuses one of a zip's files says which one."""
    try:
        yield
    except HTTPException as exc:
        raise HTTPException(exc.status_code, f"{name} in the zip: {exc.detail}") from None


@router.get("/{element_id}/export", response_class=FileResponse,
            responses={200: {"content": {"application/zip": {}}, "description": "The element as a zip"},
                       422: {"description": "A cast or a voice, or files too large to export"}})
async def export_element(element_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                         user: User = Depends(current_user)) -> FileResponse:
    """The element as a zip to keep, or to import here or into another studio (`POST /elements/import`):
    `character.json` (name, handle, description, traits, profile, looks, voice, trained identities and which picture
    is which) and its pictures and LoRA files under `files/`. Ids, cloned voices, voice recordings and runs stay here.
    Casts and voices aren't exported; a cast's characters are, one by one."""
    e = await _get(session, user, element_id)
    if e.kind in (ElementKind.cast, ElementKind.voice):
        raise HTTPException(422, "a cast or a voice can't be exported; export a cast's characters one by one")
    links = (await session.execute(
        select(ElementAsset, Asset).join(Asset, Asset.id == ElementAsset.asset_id)
        .where(ElementAsset.element_id == e.id, Asset.deleted_at.is_(None), Asset.status == AssetStatus.ready,
               Asset.kind == AssetKind.image)
        .order_by(ElementAsset.sort, Asset.created_at))).all()
    storage = get_storage()

    def kept(a: Asset) -> bool:  # a file gone from data/media (a database restored without it) stays out, not the rest
        return storage.path_for(a.storage_key).is_file()

    files: dict[str, FilePath] = {}
    images: list[bundle.BundleImage] = []
    cover = None
    # numbered in their order: imported pictures are all made at once, so the order can't rest on when they were
    for n, (link, a) in enumerate((link, a) for link, a in links if kept(a)):
        name = f"files/{n + 1:03d}-{link.view}{FilePath(a.storage_key).suffix.lower()}"
        files[name] = storage.path_for(a.storage_key)
        images.append(bundle.BundleImage(file=name, type=a.mime, view=link.view, primary=link.is_primary, sort=n,
                                         look=link.look))
        cover = name if a.id == e.cover_asset_id else cover
    ids = identities(e.lora)
    wanted = [uuid.UUID(str(i[k])) for i in ids.values() for k in ("low", "high") if i.get(k)]
    weights = {str(a.id): a for a in (await session.execute(select(Asset).where(
        Asset.id.in_(wanted), Asset.user_id == user.id, Asset.deleted_at.is_(None), Asset.status == AssetStatus.ready,
        Asset.kind == AssetKind.lora))).scalars() if kept(a)} if wanted else {}
    lora: dict[str, bundle.BundleIdentity] = {}
    for base, ident in ids.items():
        if str(ident.get("low")) not in weights:  # its weights are gone: nothing would load
            continue
        named: dict[str, str] = {}
        for expert in ("low", "high"):
            if a := weights.get(str(ident.get(expert))):
                named[expert] = f"files/lora-{slugify(base)}-{expert}.safetensors"
                files[named[expert]] = storage.path_for(a.storage_key)
        lora[base] = bundle.BundleIdentity(trigger=str(ident.get("trigger") or e.slug), steps=ident.get("steps"),
                                           trained_at=ident.get("trained_at"), **named)
    manifest = bundle.Manifest(
        kind=e.kind.value, name=e.name, slug=e.slug, description=e.description, attributes=e.attributes or {},
        profile=ElementProfile.model_validate(e.profile or {}), looks=e.looks or {},
        voice=_portable_voice(e.voice) if e.voice else None, lora=lora, images=images, cover=cover)
    if sum(p.stat().st_size for p in files.values()) > bundle.MAX_UNPACKED:
        raise HTTPException(422, f"its files come to more than {bundle.MAX_UNPACKED >> 20} MB, too large to export")
    dest = storage.temp_dir() / f"export-{uuid7().hex}.zip"
    try:
        await anyio.to_thread.run_sync(bundle.pack, dest, manifest, files)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return FileResponse(dest, media_type="application/zip", filename=f"{e.slug}.zip",
                        background=BackgroundTask(dest.unlink, missing_ok=True))


@router.post("/import", response_model=ElementOut, status_code=201,
             responses={413: {"description": "The zip is too large"},
                        415: {"description": "A file in it isn't a picture or LoRA weights"},
                        422: {"description": "Not a character zip, or one the studio can't take"}})
async def import_element(file: UploadFile, session: AsyncSession = Depends(get_session),
                         user: User = Depends(current_user)) -> ElementOut:
    """Make a new element of yours from a zip `GET /elements/{id}/export` made, here or in another studio: its
    pictures (checked like uploads), looks, profile, voice and trained identities (their LoRA files). It keeps its
    handle when that's free. A cloned voice never travels: the voice is one of its model's own, or its default, and
    stays behind when no model here can speak it."""
    storage = get_storage()
    work = storage.temp_dir() / f"import-{uuid7().hex}"
    (work / "files").mkdir(parents=True)
    stored: list[Asset] = []
    try:
        src, size = work / "bundle.zip", 0
        async with await anyio.open_file(src, "wb") as out:
            while chunk := await file.read(bundle.CHUNK):
                size += len(chunk)
                if size > bundle.MAX_BYTES:
                    raise HTTPException(413, f"a character zip can be up to {bundle.MAX_BYTES >> 30} GB")
                await out.write(chunk)
        try:
            manifest, files = await anyio.to_thread.run_sync(bundle.unpack, src, work / "files")
        except bundle.BundleError as exc:
            raise HTTPException(422, str(exc)) from None
        voice: dict[str, Any] = {}
        portable = _portable_voice(manifest.voice.model_dump()) if manifest.voice else None
        with contextlib.suppress(HTTPException):  # a voice no model here speaks stays behind, not the character
            voice = _check_voice(VoiceIn(**portable.model_dump())) if portable else {}
        types: dict[str, tuple[AssetKind, str, str]] = {}
        for i in manifest.images:
            with _in_zip(i.file):
                types[i.file] = file_type(i.type, i.file)
        if bad := [name for name, (kind, _, _) in types.items() if kind != AssetKind.image]:
            raise HTTPException(422, f"a character's pictures must be pictures: {', '.join(bad)}")

        async def keep(name: str, kind: AssetKind, mime: str, ext: str, **metadata: str) -> Asset:
            f = files[name]
            with _in_zip(name):
                asset = await store_file(session, user.id, f.path, kind=kind, mime=mime, ext=ext, size=f.size,
                                         content_hash=f.sha256, source=AssetSource.import_, title=FilePath(name).name,
                                         metadata={"original_filename": FilePath(name).name, **metadata})
            stored.append(asset)
            return asset

        pictures = {i.file: await keep(i.file, *types[i.file]) for i in manifest.images}
        lora: dict[str, dict[str, Any]] = {}
        for base, x in manifest.lora.items():
            low = await keep(x.low, AssetKind.lora, "application/octet-stream", ".safetensors", expert="low", base=base)
            high = await keep(x.high, AssetKind.lora, "application/octet-stream", ".safetensors", expert="high",
                              base=base) if x.high else None
            lora[base] = {"base": base, "trigger": x.trigger, "low": str(low.id), "high": str(high.id) if high else None,
                          "steps": x.steps, "trained_at": x.trained_at}
        e = Element(user_id=user.id, kind=ElementKind(manifest.kind), name=manifest.name.strip(),
                    slug=await unique_slug(session, user.id, manifest.slug), description=manifest.description.strip(),
                    attributes=manifest.attributes, voice=voice, lora=lora,
                    looks={k: v.model_dump() for k, v in manifest.looks.items()},
                    profile=manifest.profile.model_dump(exclude_defaults=True))
        session.add(e)
        await session.flush()
        for img in manifest.images:  # a grid sheet never comes first
            session.add(ElementAsset(element_id=e.id, asset_id=pictures[img.file].id, view=img.view, look=img.look,
                                     is_primary=img.primary and img.view not in UNATTACHED_VIEWS, sort=img.sort))
        main = [i.file for i in sorted(manifest.images, key=lambda i: (not i.primary, i.sort))
                if not _aside(i.look, i.view)]
        if main:
            e.cover_asset_id = pictures[manifest.cover if manifest.cover in main else main[0]].id
        await session.commit()
    except BaseException:
        for a in stored:  # a refused import's files go too
            await anyio.to_thread.run_sync(storage.delete_prefix, a.storage_key.rsplit("/", 1)[0])
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    for a in pictures.values():
        await defer_derive(a.id)
    return await _out(session, e)


# ---------------------------------------------------------------- a character's profile and likeness (Claude)

CLAUDE_ERRORS: dict[int | str, dict[str, Any]] = {
    402: {"description": "Spending limit"}, 502: {"description": "Claude failed"},
    503: {"description": "No Anthropic key"}}


class ProfileDraftOut(BaseModel):
    profile: ElementProfile
    model: str
    mock: bool = Field(description="LLM_MODE=mock: a canned draft, nothing was billed")
    cost_usd: float


async def _character(session: AsyncSession, user: User, element_id: uuid.UUID, what: str) -> Element:
    e = await _get(session, user, element_id)
    if e.kind != ElementKind.character:
        raise HTTPException(422, f"only characters have {what}")
    return e


@router.post("/{element_id}/profile/draft", response_model=ProfileDraftOut, responses=CLAUDE_ERRORS)
async def draft_element_profile(element_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                                user: User = Depends(current_user)) -> ProfileDraftOut:
    """Claude drafts a character's profile from its name, description, traits and looks. Saves nothing: save it
    with PATCH `profile`. Billed to your budget in live LLM mode."""
    e = await _character(session, user, element_id, "a profile")
    try:
        result = await draft_profile(session, user.id, e)
    except BudgetBlocked as exc:
        raise HTTPException(402, f"Asking Claude would go over your spending limit: {exc}") from exc
    except LLMUnavailable as exc:
        raise HTTPException(503, exc.message) from exc
    except LLMError as exc:
        await session.commit()  # a refusal or truncated answer was still billed
        raise HTTPException(502, exc.message) from exc
    await session.commit()
    return ProfileDraftOut(profile=result.output, model=result.model, mock=result.mock,
                           cost_usd=float(result.cost_usd))


class LikenessIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: uuid.UUID = Field(description="A picture or a clip of yours (a clip is checked at its middle frame)")


class LikenessOut(Likeness):
    model: str
    mock: bool = Field(description="LLM_MODE=mock: a canned answer, nothing was billed")
    cost_usd: float


async def _references(session: AsyncSession, e: Element, look: str | None, checked: uuid.UUID) -> list[uuid.UUID]:
    """What a take is compared with: the look's pictures when it wore one (up to MAX_REFERENCES), else the first two
    main pictures, as a mention attaches them (never a grid sheet, never the checked picture itself)."""
    rows = (await session.execute(
        select(ElementAsset.asset_id, ElementAsset.look).join(Asset, Asset.id == ElementAsset.asset_id)
        .where(ElementAsset.element_id == e.id, ElementAsset.asset_id != checked, Asset.kind == AssetKind.image,
               Asset.status == AssetStatus.ready, Asset.deleted_at.is_(None),
               ElementAsset.view.not_in(UNATTACHED_VIEWS))
        .order_by(ElementAsset.is_primary.desc(), ElementAsset.sort, Asset.created_at))).all()
    worn = [a for a, x in rows if look and x == look]
    return worn[:MAX_REFERENCES] if worn else [a for a, x in rows if x is None][:2]


@router.post("/{element_id}/check", response_model=LikenessOut,
             responses={**CLAUDE_ERRORS, 422: {"description": "Not a character, no pictures, or an asset that can't go"}})
async def check_element_likeness(element_id: uuid.UUID, body: LikenessIn, session: AsyncSession = Depends(get_session),
                                 user: User = Depends(current_user)) -> LikenessOut:
    """Claude compares a picture or clip with the character's pictures (the look's, when the take mentioned
    `@handle:look`) and says how alike they are and what differs. The answer is kept on the asset, in
    `metadata.consistency[<character id>]`. Billed to your budget in live LLM mode."""
    e = await _character(session, user, element_id, "a likeness to check")
    try:
        asset = (await load(session, user.id, [body.asset_id]))[0]
    except ImageError as exc:
        raise HTTPException(422, exc.message) from exc
    gen = await session.get(Generation, asset.generation_id) if asset.generation_id else None
    request = (gen.request or {}) if gen is not None else {}
    mention = next((m for m in request.get("mentions") or [] if isinstance(m, dict) and m.get("id") == str(e.id)),
                   None)  # a cast's mention names the cast, so its members are checked against their main pictures
    look = mention.get("look") if mention and mention.get("look") in (e.looks or {}) else None
    refs = await _references(session, e, look, asset.id)
    if not refs:
        raise HTTPException(422, f"@{e.slug} has no pictures to compare with; add one first")
    worn = (e.looks or {}).get(look) or {} if look else {}
    try:
        result = await check_likeness(
            session, user.id, references=refs, asset_id=asset.id, name=e.name, prompt=str(request.get("prompt") or ""),
            look=", ".join(x for x in (str(worn.get("name") or look or ""), str(worn.get("description") or "")) if x))
    except ImageError as exc:
        raise HTTPException(422, exc.message) from exc
    except BudgetBlocked as exc:
        raise HTTPException(402, f"Asking Claude would go over your spending limit: {exc}") from exc
    except LLMUnavailable as exc:
        raise HTTPException(503, exc.message) from exc
    except LLMError as exc:
        await session.commit()  # a refusal or truncated answer was still billed
        raise HTTPException(502, exc.message) from exc
    out = result.output
    # kept on the take; locked only now, so nothing waits on the asset while Claude looks
    await session.refresh(asset, ["metadata_"], with_for_update=True)
    meta = dict(asset.metadata_ or {})
    meta["consistency"] = {**(meta.get("consistency") or {}), str(e.id): {
        **out.model_dump(mode="json"), "look": look, "model": result.model, "mock": result.mock,
        "checked_at": datetime.now(UTC).isoformat()}}
    asset.metadata_ = meta
    await session.commit()
    return LikenessOut(**out.model_dump(), model=result.model, mock=result.mock, cost_usd=float(result.cost_usd))
