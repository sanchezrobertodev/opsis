"""Changing part of a clip and keeping the rest as filmed: one object (`masked_merge`) or one moment (`cut_moment`,
`put_back`).

Edit models regenerate the whole frame, so walls, faces and light can drift even when only one object was
meant to change. `masked_merge` lays the edited clip over the original through the tracked matte: the matte
is thresholded (white = the object), grown a few pixels to cover the object's new outline, and feathered so
the seam doesn't show. Frame rate, size and length follow the original; its sound is kept.

A moment is counted in the clip's own frames, so the changed part goes back exactly where it was cut from.
"""

from __future__ import annotations

import logging
from pathlib import Path

from studio.media.ffmpeg import FFmpegError, Probe, ffmpeg, probe
from studio.media.ops import encode_args

log = logging.getLogger(__name__)

MAX_GROW = 12  # each dilation pass grows the matte by one pixel
BLEND = 3  # frames a changed moment takes to blend in and out, so a slight shift in light or color doesn't jump


def merge_graph(width: int, height: int, fps: float, *, grow: int, feather: float) -> str:
    size = f"scale={width}:{height},setsar=1"
    matte = [f"fps={fps:.3f}", size, "format=gray", "lut=c0='if(gt(val,127),255,0)'"]
    matte += ["dilation"] * max(0, min(grow, MAX_GROW))
    if feather > 0:
        matte.append(f"gblur=sigma={feather:.2f}")
    return ";".join([
        f"[0:v]fps={fps:.3f},{size},format=gbrp[base]",
        f"[1:v]fps={fps:.3f},{size},format=gbrp[top]",
        f"[2:v]{','.join(matte)},format=gbrp[matte]",
        "[base][top][matte]maskedmerge,format=yuv420p[v]",
    ])


async def masked_merge(original: Path, edited: Path, matte: Path, dest: Path, *, grow: int = 6,
                       feather: float = 4.0) -> None:
    info = await probe(original)
    await _render([original, edited, matte], merge_graph(*_size(info), info.fps or 24, grow=grow, feather=feather), info, dest)


def _size(info: Probe) -> tuple[int, int]:
    return (info.width or 1280) // 2 * 2, (info.height or 720) // 2 * 2


async def _render(inputs: list[Path], graph: str, info: Probe, dest: Path) -> None:
    """The graph's picture at the length of the first input, the original (`info`), and with its sound."""
    args = [*(a for src in inputs for a in ("-i", str(src))), "-filter_complex", graph, "-map", "[v]"]
    length = ["-t", f"{info.duration_ms / 1000:.3f}"] if info.duration_ms else ["-shortest"]
    sound = ["-map", "0:a?", "-c:a", "aac", "-b:a", "192k", *length, "-movflags", "+faststart", str(dest)]
    encode = await encode_args()
    try:
        await ffmpeg(*args, *encode, *sound)
    except FFmpegError:
        if encode[1] != "h264_nvenc":
            raise
        log.warning("NVENC encode failed; retrying with x264")
        await ffmpeg(*args, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", *sound)


def moment(info: Probe, start: float, end: float) -> tuple[int, int, int]:
    """The clip's frames from `start` to `end` seconds: the first one and the one after the last, of how many."""
    fps, seconds = info.fps or 24, (info.duration_ms or 0) / 1000
    first, last = round(start * fps), round(min(end, seconds) * fps)
    if last - first < 2:
        raise ValueError(f"the moment from {start:g} s to {end:g} s isn't in this clip, which is {seconds:.1f} s long")
    return first, last, round(seconds * fps)


async def cut_moment(src: Path, dest: Path, start: float, end: float) -> float:
    """Part of a clip, for changing on its own; returns when its first frame plays in the clip. Silent: the sound stays
    with the clip it goes back into."""
    info = await probe(src)
    fps, (width, height) = info.fps or 24, _size(info)
    first, last, _ = moment(info, start, end)
    vf = f"fps={fps:.3f},trim=start_frame={first}:end_frame={last},setpts=PTS-STARTPTS,scale={width}:{height},setsar=1"
    # -r: without it ffmpeg 7 drops the last frame's length, so the part measures a frame short
    await ffmpeg("-i", str(src), "-vf", vf, "-r", f"{fps:.3f}", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "14",
                 "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest))
    return first / fps


def moment_graph(width: int, height: int, fps: float, first: int, last: int, total: int, *, pace: float = 1.0) -> str:
    frames = last - first
    blend = min(BLEND, frames // 4)
    fades = [f"fade=in:0:{blend}:alpha=1"] if first > 0 else []  # nothing to blend with where the clip itself starts...
    fades += [f"fade=out:{frames - blend}:{blend}:alpha=1"] if last < total else []  # ...or ends
    return ";".join([
        f"[0:v]fps={fps:.3f},scale={width}:{height},setsar=1[base]",
        ",".join([f"[1:v]setpts=(PTS-STARTPTS)*{pace:.5f}", f"fps={fps:.3f}",
                  f"scale={width}:{height}:force_original_aspect_ratio=increase", f"crop={width}:{height}", "setsar=1",
                  "format=yuva420p", *(fades if blend else []), f"setpts=PTS+{first}[part]"]),  # a tick is a frame here
        f"[base][part]overlay=enable='between(t,{(first - 0.5) / fps:.4f},{(last - 0.5) / fps:.4f})',format=yuv420p[v]",
    ])


async def put_back(original: Path, part: Path, dest: Path, start: float, end: float) -> None:
    """The clip with its moment from `start` to `end` replaced by `part`: a part that came back a little long or short is
    paced to fit, one that's too short holds its last frame, and one that's too long is cut."""
    info, new = await probe(original), await probe(part)
    first, last, total = moment(info, start, end)
    fps = info.fps or 24
    pace = (last - first) / fps / ((new.duration_ms or 0) / 1000 or 1)
    graph = moment_graph(*_size(info), fps, first, last, total, pace=pace if 0.8 < pace < 1.25 else 1.0)
    await _render([original, part], graph, info, dest)
