from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from studio.api.deps import current_user, get_session
from studio.api.schemas import CompileIn, CompileOut, DirectorLibraryOut
from studio.db.models import User
from studio.director.compiler import ShotDirection, compile_prompt, handle_of
from studio.director.elements import resolve_mentions, style_slug, unknown_styles, with_style
from studio.director.library import get_library
from studio.registry.loader import get_registry
from studio.registry.validate import RequestError
from studio.registry.virtual import resolve as resolve_virtual

router = APIRouter(prefix="/director", tags=["director"])


@router.get("/library", response_model=DirectorLibraryOut)
async def library() -> DirectorLibraryOut:
    """Camera moves and cinema looks for the director panel, and the picture styles for the style gallery."""
    return DirectorLibraryOut.model_validate(get_library().model_dump())


@router.post("/compile", response_model=CompileOut)
async def compile_preview(
    body: CompileIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
) -> CompileOut:
    """Preview the exact prompt a model will receive for this prompt and direction. Free; no generation."""
    spec = get_registry().model(body.model_id)
    if spec is None:
        raise HTTPException(404, f"unknown model {body.model_id}")
    if body.mode is not None and spec.mode(body.mode) is None:
        raise HTTPException(422, f"{spec.name} has no mode {body.mode!r}")
    direction, prompt, mode, warnings, names = body.direction, body.prompt, body.mode, [], None
    if mode is not None and spec.kind == "virtual":  # Cinema Studio: its engine's model gets the prompt
        try:
            v = resolve_virtual(get_registry(), spec, mode, body.params,
                                direction.model_dump(exclude_defaults=True) if direction else None)
        except RequestError as exc:
            raise HTTPException(422, "; ".join(exc.errors)) from None
        spec, mode = v.spec, v.mode
        direction = ShotDirection.model_validate(v.direction) if v.direction else None
    if direction is not None and (slug := style_slug(direction.style)):  # a saved style, named like a generation does
        if await unknown_styles(session, user.id, [slug]):
            raise HTTPException(422, f"unknown style @{slug}")
        direction, prompt = direction.model_copy(update={"style": None}), with_style(prompt, slug)
    if mode is not None:
        media = [{"role": m.role, "asset_id": str(m.asset_id)} for m in body.media]
        speakers = [s for x in (direction.dialogue if direction else []) if (s := handle_of(x.who))]
        mention = await resolve_mentions(session, user.id, spec, mode, prompt, media, speakers)
        prompt, warnings, names = mention.prompt, mention.warnings, mention.names
    c = compile_prompt(spec, prompt, direction, names=names)
    return CompileOut(prompt=c.prompt, warnings=[*warnings, *c.warnings], dialect=c.dialect,
                      max_chars=spec.prompt.max_chars)
