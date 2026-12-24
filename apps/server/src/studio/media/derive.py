"""Derivatives for the library: poster, thumbnail, hover-scrub filmstrip, browser-safe proxy."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import ExifTags, Image, ImageOps, JpegImagePlugin

from studio.media.ffmpeg import Probe, ffmpeg

THUMB_WIDTH = 480
FILMSTRIP_FRAMES = 10
FILMSTRIP_FRAME_WIDTH = 240
BROWSER_SAFE_VIDEO = {"h264", "vp9", "av1"}


async def video_poster(src: Path, dest: Path, duration_ms: int | None) -> None:
    at = max(0.0, min(1.0, (duration_ms or 0) / 1000 * 0.1))
    await ffmpeg("-ss", f"{at:.3f}", "-i", str(src), "-frames:v", "1", "-q:v", "3", str(dest))


MAX_THUMB_SOURCE_PIXELS = 50_000_000  # about 150 MB once decoded; bigger pictures are refused, not decoded


def open_picture(src: Path) -> Image.Image:
    """Open a picture once its size, read from the header alone, is safe to decode; ValueError if it isn't."""
    try:
        im = Image.open(src)  # reads only the header, so the size checks cost nothing
    except Image.DecompressionBombError as exc:  # Pillow's own, larger limit: the same answer as ours
        raise ValueError(f"picture too large ({exc})") from None
    w, h = im.size
    if w * h > MAX_THUMB_SOURCE_PIXELS:
        im.close()
        raise ValueError(f"picture too large ({w} x {h})")
    return im


def upright(src: Path) -> bytes | None:
    """A photo turned the way its camera held it, when only a note in its EXIF says so (phones): browsers and ffmpeg
    follow the note, Pillow and many models don't. None when there's nothing to turn."""
    try:
        with open_picture(src) as im:
            exif = Image.Exif()
            exif.load(im.info.get("exif", b""))  # not `getexif()`: that also reads XMP, which the others don't follow
            if im.format not in ("JPEG", "MPO") or exif.get(ExifTags.Base.Orientation) not in range(2, 9):
                return None
            out = io.BytesIO()
            # compressed as it was, so it stays about as big: a model's file limit mustn't refuse it for being turned
            ImageOps.exif_transpose(im).save(out, "JPEG", qtables=im.quantization,
                                             subsampling=JpegImagePlugin.get_sampling(im),
                                             icc_profile=im.info.get("icc_profile"))
    except Exception:  # not a picture Pillow reads, too big to decode, or damaged EXIF: kept as it was sent
        return None
    return out.getvalue()


def image_thumb(src: Path, dest: Path, width: int = THUMB_WIDTH) -> None:
    with open_picture(src) as im:
        im = im.convert("RGB")
        ratio = width / im.width
        im = im.resize((width, max(1, round(im.height * ratio))), Image.Resampling.LANCZOS)
        im.save(dest, "WEBP", quality=82)


async def video_filmstrip(src: Path, dest: Path, probe: Probe) -> int:
    """Horizontal sprite of evenly spaced frames; the UI maps cursor x to a frame. Returns frame count."""
    duration = (probe.duration_ms or 1000) / 1000
    frames = FILMSTRIP_FRAMES
    fps = frames / max(duration, 0.1)
    await ffmpeg(
        "-i", str(src),
        "-vf", f"fps={fps:.4f},scale={FILMSTRIP_FRAME_WIDTH}:-2,tile={frames}x1",
        "-frames:v", "1", "-q:v", "4", str(dest),
    )
    return frames


async def video_proxy(src: Path, dest: Path) -> None:
    """H.264/AAC MP4 for codecs browsers can't play (e.g. ProRes, HEVC from some providers)."""
    await ffmpeg(
        "-i", str(src), "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(dest),
    )


def needs_proxy(probe: Probe, mime: str) -> bool:
    return mime.startswith("video/") and (probe.codec or "") not in BROWSER_SAFE_VIDEO
