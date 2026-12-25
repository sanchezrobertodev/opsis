from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request, UploadFile
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.api.deps import current_user, get_session
from studio.api.schemas import AssetLineageOut, AssetOut, AssetPage, AssetPatch, FrameIn, LineageEdge
from studio.api.serializers import asset_out
from studio.db.base import uuid7
from studio.db.models import Asset, AssetLineage, Element, ElementAsset, Generation, User
from studio.domain import fsm
from studio.domain.derived import frame_of
from studio.domain.enums import ACTIVE_STATUSES, AssetKind, AssetSource, AssetStatus
from studio.domain.removal import delete_files, remove_assets
from studio.media import reveal
from studio.media.derive import image_thumb, upright
from studio.media.ffmpeg import FFmpegError, Probe, measured_ms, probe
from studio.storage.base import asset_key
from studio.storage.local import get_storage
from studio.worker.tasks.assets import defer_derive

router = APIRouter(tags=["assets"])

MAX_UPLOAD_BYTES = 4 * 1024**3
# formats that are lists of other files: probing or converting one reads whatever it names on this machine
POINTS_ELSEWHERE = {"hls", "dash", "concat", "applehttp"}
CHUNK = 1 << 20
PROBE_BYTES = 1 << 20  # how much of a file ffprobe reads to guess its format


# files the studio keeps without reading them as media: the first bytes each must start with
NOT_MEDIA = {AssetKind.model3d: (b"glTF",), AssetKind.splat: (b"ply\n", b"ply\r", b"\x1f\x8b")}


# types that say nothing about the file (scripts, curl and some tools send these): the file name decides instead
GENERIC_TYPES = {"", "application/octet-stream", "binary/octet-stream", "application/binary"}
# extensions Windows' type table can lack, or Python's own (used where the system has none, like the server's image)
EXTRA_TYPES = {".webp": "image/webp", ".m4a": "audio/mp4", ".mkv": "video/x-matroska", ".m4v": "video/x-m4v"}


def _type_of_name(filename: str) -> str | None:
    return mimetypes.guess_type(filename)[0] or EXTRA_TYPES.get(Path(filename).suffix.lower())


def _sent_or_guessed(content_type: str | None, filename: str) -> str:
    """The type the client sent, unless it's a generic one; then the one the file name implies."""
    sent = (content_type or "").split(";")[0].strip().lower()
    guessed = _type_of_name(filename)
    return (guessed if sent in GENERIC_TYPES else sent) or guessed or "application/octet-stream"


def _extension(mime: str, filename: str) -> str:
    """The file name's own extension when it agrees with the type (a .mkv stays .mkv, a .jpeg .jpeg), else the
    type's usual one."""
    suffix = Path(filename).suffix.lower()
    if suffix and _type_of_name(filename) == mime:
        return suffix
    ext = mimetypes.guess_extension(mime) or suffix
    ext = ".jpg" if ext == ".jpe" else ext
    # /media picks the served type from the name: one that isn't media (".html") would be served as a web page
    named = _type_of_name(f"x{ext}") or ""
    return ext if named.split("/")[0] in ("image", "video", "audio") else ".bin"


def _names_other_files(start: bytes) -> bool:
    """A playlist or file list (HLS, DASH, ffconcat): ffprobe would open the files it names, so it must be refused
    before probing. HLS and ffconcat announce themselves in their first line, after an ID3 tag too (ffmpeg probes
    what follows one); ffprobe takes a file for DASH wherever `<MPD` and a DASH profile appear in what it reads to
    guess the format: the bytes after an ID3 tag, or all of them when the tag is longer than what it reads."""
    def dash(b: bytes) -> bool:
        return b"<mpd" in b and (b"dash:profile" in b or b"3gpp:pss:profile:dash1" in b)

    raw = start.lower()
    if start[:3] == b"ID3" and len(start) > 10:  # an ID3v2 tag: 10 bytes, a syncsafe size, then a footer if flagged
        size = 10 + sum((b & 0x7F) << shift for b, shift in zip(start[6:10], (21, 14, 7, 0), strict=True))
        start = start[size + (10 if start[5] & 0x10 else 0):]
    text = start.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return text.startswith((b"#extm3u", b"ffconcat")) or dash(text) or dash(raw)


def _kind_for(mime: str, filename: str = "") -> AssetKind:
    name = filename.lower()
    if mime == "model/gltf-binary" or name.endswith(".glb"):
        return AssetKind.model3d
    if name.endswith((".spz", ".ply")):
        return AssetKind.splat
    if mime == "image/svg+xml" or name.endswith((".svg", ".svgz")):
        raise HTTPException(415, "SVG can't be uploaded: it can carry scripts; export it as PNG or WebP")
    if mime.startswith("image/"):
        return AssetKind.image
    if mime.startswith("video/"):
        return AssetKind.video
    if mime.startswith("audio/"):
        return AssetKind.audio
    raise HTTPException(415, f"unsupported file type {mime!r}; upload an image, video, audio or GLB file")


def file_type(content_type: str | None, filename: str) -> tuple[AssetKind, str, str]:
    """The kind, type and extension a file sent as `filename` is kept as (415 for SVG and what isn't media or 3D).
    3D files are kept as what their first bytes say (`store_file` checks), never under the name sent: ".html" is a
    page."""
    mime = _sent_or_guessed(content_type, filename)
    kind = _kind_for(mime, filename)
    if kind == AssetKind.model3d:
        return kind, "model/gltf-binary", ".glb"
    if kind == AssetKind.splat:  # _kind_for took it for one by its .spz or .ply name
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        return kind, mime, ".ply" if filename.lower().endswith(".ply") else ".spz"
    return kind, mime, _extension(mime, filename)


def check_safetensors(path: Path) -> None:
    """LoRA weights (.safetensors): an 8-byte header length, a JSON header naming each tensor's type, shape and where
    its bytes lie in the rest of the file, then those bytes. A file that isn't one is refused (415)."""
    size = path.stat().st_size
    with path.open("rb") as fh:
        length = int.from_bytes(fh.read(8), "little")
        raw = fh.read(length) if 2 <= length <= min(100 << 20, size - 8) else b""
    try:
        header = json.loads(raw) if raw else None
    except (ValueError, RecursionError):  # not JSON, or nested too deep to read
        header = None
    data = size - 8 - length

    def tensor(t: Any) -> bool:
        offsets = t.get("data_offsets") if isinstance(t, dict) else None
        return (isinstance(t, dict) and isinstance(t.get("dtype"), str) and isinstance(t.get("shape"), list)
                and isinstance(offsets, list) and len(offsets) == 2 and all(type(o) is int for o in offsets)
                and 0 <= offsets[0] <= offsets[1] <= data)

    if not isinstance(header, dict) or not all(
            isinstance(v, dict) if k == "__metadata__" else tensor(v) for k, v in header.items()):
        raise HTTPException(415, "this doesn't look like LoRA weights (a .safetensors file)")


async def store_file(session: AsyncSession, user_id: uuid.UUID, tmp: Path, *, kind: AssetKind, mime: str, ext: str,
                     size: int, content_hash: str, source: AssetSource, title: str,
                     metadata: dict[str, Any] | None = None) -> Asset:
    """Check a file written to `tmp` as every upload is checked (no playlists or lists of other files; 3D files and
    LoRA weights by what they hold; media that ffprobe reads), move it into storage and add it as a ready asset. The
    caller commits, then defers its derivatives (`defer_derive`)."""
    async with await anyio.open_file(tmp, "rb") as fh:
        start = await fh.read(PROBE_BYTES)
    if _names_other_files(start):
        raise HTTPException(415, "playlists and lists of other files can't be uploaded; upload the media itself")
    unprobed = Probe(None, None, None, None, False, None, None, {})
    if kind == AssetKind.lora:
        await anyio.to_thread.run_sync(check_safetensors, tmp)
        info = unprobed
    elif kind in NOT_MEDIA:
        if not start[:4].startswith(NOT_MEDIA[kind]):
            raise HTTPException(415, f"this doesn't look like a {'GLB' if kind == AssetKind.model3d else 'splat'} file")
        info = unprobed
    else:
        if kind == AssetKind.image and (turned := await anyio.to_thread.run_sync(upright, tmp)):
            await anyio.Path(tmp).write_bytes(turned)
            size, content_hash = len(turned), hashlib.sha256(turned).hexdigest()
        try:
            info = await probe(tmp)
        except FFmpegError:
            raise HTTPException(415, "could not read this file as media") from None
        if set((info.format_name or "").split(",")) & POINTS_ELSEWHERE:
            raise HTTPException(415, "playlists and lists of other files can't be uploaded; upload the media itself")
        if kind in (AssetKind.video, AssetKind.audio) and not info.duration_ms:  # prices and length limits need it
            try:
                info.duration_ms = await measured_ms(tmp)
            except FFmpegError:
                pass
            if not info.duration_ms:
                raise HTTPException(415, "could not tell how long this file plays; save it as MP4, MP3 or WAV and "
                                         "upload that")
    asset_id = uuid7()
    key = asset_key(user_id, asset_id, f"original{ext}")
    get_storage().put_file(key, tmp, move=True)
    asset = Asset(
        id=asset_id, user_id=user_id, kind=kind, status=AssetStatus.ready, source=source, mime=mime,
        storage_key=key, size_bytes=size, content_hash=content_hash, width=info.width, height=info.height,
        duration_ms=info.duration_ms if kind != AssetKind.image else None, fps=info.fps if kind == AssetKind.video else None,
        has_audio=info.has_audio, codec=info.codec, title=title[:200], metadata_=metadata or {},
    )
    session.add(asset)
    await session.flush()
    await fsm.emit(session, user_id=user_id, topic="asset", type="asset.created", subject_id=asset_id,
                   payload={"asset_id": str(asset_id), "kind": kind.value})
    return asset


@router.post("/uploads", response_model=AssetOut, status_code=201)
async def upload(
    file: UploadFile, session: AsyncSession = Depends(get_session), user: User = Depends(current_user)
) -> AssetOut:
    kind, mime, ext = file_type(file.content_type, file.filename or "")
    tmp = get_storage().temp_dir() / f"upload-{uuid7().hex}{ext}"
    digest = hashlib.sha256()
    size = 0
    try:
        async with await anyio.open_file(tmp, "wb") as out:
            while chunk := await file.read(CHUNK):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, "file too large")
                digest.update(chunk)
                await out.write(chunk)
        asset = await store_file(session, user.id, tmp, kind=kind, mime=mime, ext=ext, size=size,
                                 content_hash=digest.hexdigest(), source=AssetSource.upload,
                                 title=file.filename or "upload", metadata={"original_filename": file.filename})
    finally:
        if tmp.exists():
            tmp.unlink()
    await session.commit()
    await defer_derive(asset.id)
    return asset_out(asset)


@router.post("/assets/{asset_id}/thumbnail", response_model=AssetOut)
async def set_thumbnail(asset_id: uuid.UUID, file: UploadFile, session: AsyncSession = Depends(get_session),
                        user: User = Depends(current_user)) -> AssetOut:
    """A picture for an asset that can't be thumbnailed here (a 3D model the browser drew)."""
    asset = await session.get(Asset, asset_id, with_for_update=True)
    if asset is None or asset.user_id != user.id or asset.deleted_at is not None:
        raise HTTPException(404, "asset not found")
    if (file.content_type or "") not in ("image/png", "image/jpeg", "image/webp"):
        raise HTTPException(415, "the thumbnail must be PNG, JPEG or WebP")
    data = await file.read(10 * 1024 * 1024 + 1)  # a small file can still decode huge: image_thumb checks
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(413, "thumbnail too large")
    storage = get_storage()
    tmp = storage.temp_dir() / f"thumb-{uuid7().hex}"
    tmp.write_bytes(data)
    # media is cached as immutable per key, so a redrawn picture gets a new name instead of replacing the old one
    old = (asset.derivatives or {}).get("thumb")
    key = asset_key(user.id, asset.id, f"thumb-{uuid7().hex[-12:]}.webp")
    try:
        await anyio.to_thread.run_sync(image_thumb, tmp, storage.path_for(key))
    except ValueError as exc:
        raise HTTPException(413, str(exc)) from None
    finally:
        tmp.unlink(missing_ok=True)
    asset.derivatives = {**(asset.derivatives or {}), "thumb": key}
    await fsm.emit(session, user_id=user.id, topic="asset", type="asset.updated", subject_id=asset.id,
                   payload={"asset_id": str(asset.id), "derivatives": ["thumb"]})
    await session.commit()
    if isinstance(old, str) and old != key:
        storage.delete_prefix(old)
    return asset_out(asset)


def _cursor(a: Asset) -> str:
    return base64.urlsafe_b64encode(f"{a.created_at.isoformat()}|{a.id}".encode()).decode()


@router.get("/assets", response_model=AssetPage)
async def list_assets(
    kind: Literal["video", "image", "audio", "model3d", "splat", "lora", "archive"] | None = None,
    source: Literal["upload", "generation"] | None = None,
    favorite: bool | None = None,
    tag: str | None = Query(None, description="Only assets with this tag (e.g. `driving` for movement clips)"),
    projection: Literal["equirectangular"] | None = Query(None, description="Only 360 panoramas"),
    q: str | None = Query(None, max_length=200, description="Words to find in the name, the prompt, the uploaded "
                                                            "file's name, the tags or the name of the saved character "
                                                            "it shows; all of them must be there"),
    limit: int = Query(40, ge=1, le=200),
    cursor: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
) -> AssetPage:
    stmt = select(Asset).where(Asset.user_id == user.id, Asset.deleted_at.is_(None))
    if kind:
        stmt = stmt.where(Asset.kind == AssetKind(kind))
    else:  # trained LoRAs and training zips are the studio's working files, listed only when asked for
        stmt = stmt.where(Asset.kind.not_in([AssetKind.lora, AssetKind.archive]))
    if source:
        stmt = stmt.where(Asset.source == AssetSource(source))
    if favorite is not None:
        stmt = stmt.where(Asset.favorite == favorite)
    if tag:
        stmt = stmt.where(Asset.tags.contains([tag]))
    if projection:
        stmt = stmt.where(Asset.metadata_["projection"].astext == projection)
    # shortcut: reads every row of the library; a pg_trgm index once one passes some 100,000 files
    for word in (q or "").split():
        theirs = select(ElementAsset.asset_id).join(Element, Element.id == ElementAsset.element_id).where(
            Element.user_id == user.id, Element.deleted_at.is_(None), Element.name.icontains(word, autoescape=True))
        stmt = stmt.where(or_(Asset.id.in_(theirs), *(text.icontains(word, autoescape=True) for text in (
            Asset.title, Asset.metadata_["prompt"].astext, Asset.metadata_["original_filename"].astext,
            func.array_to_string(Asset.tags, " ")))))
    if cursor:
        try:
            ts, aid = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
            ts_dt, aid_u = datetime.fromisoformat(ts), uuid.UUID(aid)
        except Exception:
            raise HTTPException(400, "bad cursor") from None
        stmt = stmt.where(or_(Asset.created_at < ts_dt, and_(Asset.created_at == ts_dt, Asset.id < aid_u)))
    rows = (await session.execute(stmt.order_by(Asset.created_at.desc(), Asset.id.desc()).limit(limit + 1))).scalars().all()
    page, more = rows[:limit], len(rows) > limit
    return AssetPage(items=[asset_out(a) for a in page], next_cursor=_cursor(page[-1]) if more else None)


async def _owned(session: AsyncSession, user: User, asset_id: uuid.UUID, lock: bool = False) -> Asset:
    asset = await session.get(Asset, asset_id, with_for_update=lock)
    if asset is None or asset.user_id != user.id or asset.deleted_at is not None:
        raise HTTPException(404, "asset not found")
    return asset


@router.get("/assets/{asset_id}", response_model=AssetOut)
async def get_asset(asset_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                    user: User = Depends(current_user)) -> AssetOut:
    return asset_out(await _owned(session, user, asset_id))


@router.patch("/assets/{asset_id}", response_model=AssetOut)
async def patch_asset(asset_id: uuid.UUID, body: AssetPatch, session: AsyncSession = Depends(get_session),
                      user: User = Depends(current_user)) -> AssetOut:
    asset = await _owned(session, user, asset_id, lock=True)
    if body.title is not None:
        asset.title = body.title[:200]
    if body.tags is not None:
        asset.tags = [t[:64] for t in body.tags][:50]
    if body.add_tags:
        asset.tags = list(dict.fromkeys([*(asset.tags or []), *(t[:64] for t in body.add_tags)]))[:50]
    if body.favorite is not None:
        asset.favorite = body.favorite
    await session.commit()
    return asset_out(asset)


@router.delete("/assets/{asset_id}", status_code=204)
async def delete_asset(asset_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                       user: User = Depends(current_user)) -> None:
    """Remove from the library and delete its files from disk. Refused while a character or a project uses it. A take
    whose last file this was leaves history too."""
    # the take before its file: the order a take's delete locks them in, so the two never wait on each other
    gen_id = (await session.execute(select(Asset.generation_id).where(Asset.id == asset_id))).scalar_one_or_none()
    gen = await session.get(Generation, gen_id, with_for_update=True) if gen_id else None
    asset = await _owned(session, user, asset_id, lock=True)
    removed, kept = await remove_assets(session, user.id, [asset])
    if kept:
        raise HTTPException(409, f"{kept[asset.id][0].upper()}{kept[asset.id][1:]} uses this, so it can't be deleted yet.")
    await fsm.emit(session, user_id=user.id, topic="asset", type="asset.deleted", subject_id=asset_id,
                   payload={"asset_id": str(asset_id)})
    if gen is not None and gen.deleted_at is None and gen.status not in ACTIVE_STATUSES and (await session.execute(
            select(Asset.id).where(Asset.generation_id == gen.id, Asset.deleted_at.is_(None), Asset.id != asset.id)
            .limit(1))).first() is None:
        gen.deleted_at = datetime.now(UTC)
        await fsm.emit(session, user_id=user.id, topic="generation", type="generation.deleted", subject_id=gen.id,
                       payload={"generation_id": str(gen.id)})
    await session.commit()
    await delete_files(user.id, removed)


@router.post("/assets/{asset_id}/reveal", status_code=204)
async def reveal_asset(asset_id: uuid.UUID, request: Request, session: AsyncSession = Depends(get_session),
                       user: User = Depends(current_user)) -> None:
    """Show the file in this computer's file manager. Only for a browser on the machine the API runs on."""
    if not reveal.can_reveal(request):
        raise HTTPException(403, "Show in folder works only when the studio runs on this computer")
    asset = await _owned(session, user, asset_id)
    storage = get_storage()
    path = storage.path_for(asset.storage_key)
    if (storage.root / "u" / str(user.id)) not in path.parents or not path.is_file():
        raise HTTPException(404, "file not found")
    reveal.reveal(path)


@router.get("/assets/{asset_id}/lineage", response_model=AssetLineageOut)
async def lineage(asset_id: uuid.UUID, session: AsyncSession = Depends(get_session),
                  user: User = Depends(current_user)) -> AssetLineageOut:
    await _owned(session, user, asset_id)
    parents = (await session.execute(select(AssetLineage).where(AssetLineage.child_asset_id == asset_id))).scalars()
    children = (await session.execute(select(AssetLineage).where(AssetLineage.parent_asset_id == asset_id))).scalars()

    def edge(e: AssetLineage) -> LineageEdge:
        return LineageEdge(parent_asset_id=e.parent_asset_id, child_asset_id=e.child_asset_id,
                           relation=e.relation, generation_id=e.generation_id)

    return AssetLineageOut(parents=[edge(e) for e in parents], children=[edge(e) for e in children])



@router.post("/assets/{asset_id}/frames", response_model=AssetOut)
async def grab_frame(asset_id: uuid.UUID, body: FrameIn, session: AsyncSession = Depends(get_session),
                     user: User = Depends(current_user)) -> AssetOut:
    """Save one frame of a video as an image, e.g. the last frame to continue a shot from. Idempotent."""
    video = await _owned(session, user, asset_id)
    if video.kind != AssetKind.video:
        raise HTTPException(422, "frames come from videos; this asset is not a video")
    try:
        frame, created = await frame_of(session, video, body.at)
    except FFmpegError as exc:
        raise HTTPException(422, f"could not read a frame from this clip: {str(exc)[-200:]}") from exc
    await session.commit()
    if created:
        await defer_derive(frame.id)
    return asset_out(frame)
