"""The film cut: takes and title cards in order, joined with hard cuts or transitions, with words over the picture and
dialogue, music and SFX tracks mixed under them.

Timing is counted in frames at 24 fps (`plan`), the same way the Cut tab's preview counts them
(apps/web/src/lib/cut.ts), so the export and the preview have the same length and order. Every item is first
rendered to exactly its frame count at the same size and audio format (silence where a take has no sound); the
join then only lines them up: `concat` for a cut, `xfade` + `acrossfade` for a transition, which overlaps the two
items by its frames. Audio clips are mixed in a second pass; the dialogue bus is written to a file first so the
music can duck under it (splitting a stream to key `sidechaincompress` deadlocks ffmpeg 5's scheduler).
NVENC when the machine has it, x264 otherwise.
"""

from __future__ import annotations

import logging
import math
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import anyio
from PIL import Image, ImageDraw, ImageFont

from studio.media.captions import Text, texts_ass
from studio.media.ffmpeg import FFmpegError, Probe, ffmpeg, probe
from studio.media.ops import encode_args

log = logging.getLogger(__name__)

FPS = 24
SAMPLES_PER_FRAME = 48000 // FPS  # the parts' sound is 48 kHz (normalize_clip, render_card)
MIN_FRAMES = 5  # the shortest item (about 0.2 s)
MIN_SECONDS = 0.2
LOUDNESS = "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,aformat=channel_layouts=stereo"
# the cut's transitions (cinema/document.py:Transition) by ffmpeg's names; the preview draws them alike (CutPreview.tsx)
XFADE = {"fade": "fade", "black": "fadeblack", "white": "fadewhite", "slide": "slideleft", "wipe": "wipeleft"}


def to_frames(seconds: float) -> int:
    """Seconds to whole frames, rounding halves up like JavaScript's Math.round (the preview does the same)."""
    return math.floor(seconds * FPS + 0.5)


# ---------------------------------------------------------------- what goes in


@dataclass
class Clip:
    """A take (or any clip) on the picture track."""

    path: Path
    trim_in: float = 0.0
    trim_out: float | None = None
    transition: str = "cut"
    volume: float = 1.0  # its own sound; 0 mutes it (its dialogue is on the dialogue track)
    grade: list[float] | None = None  # its colours, as `write_cube` takes them


@dataclass
class Card:
    """A title card on the picture track: text on a plain background."""

    text: str
    subtext: str = ""
    seconds: float = 3.0
    background: str = "#0d0e10"
    color: str = "#f2efe8"
    transition: str = "fade"


@dataclass
class Sound:
    """A clip on an audio track, placed at `start` seconds into the film."""

    path: Path
    track: Literal["dialogue", "music", "sfx"]
    start: float = 0.0
    trim_in: float = 0.0
    length: float | None = None  # seconds used from trim_in; to the clip's end when empty
    volume: float = 1.0
    fade_in: float = 0.0
    fade_out: float = 0.0


Item = Clip | Card


@dataclass
class Segment:
    """Where an item sits on the film: its first frame, its length and the frames it overlaps the one before."""

    frames: int
    overlap: int
    start: int


@dataclass
class Plan:
    segments: list[Segment] = field(default_factory=list)
    frames: int = 0

    @property
    def seconds(self) -> float:
        return self.frames / FPS


def clip_seconds(full: float, trim_in: float, trim_out: float | None) -> tuple[float, float]:
    """(start, length) of a take's used part, given its full length (the preview applies the same rule)."""
    start = min(trim_in, max(0.0, full - MIN_SECONDS))
    end = min(trim_out or full, full) if full else (trim_out or 0)
    return start, max(MIN_SECONDS, end - start)


def plan(lengths: list[float], transitions: list[str], fade: float) -> Plan:
    """Lay items out in frames. A transition overlaps the item before by `fade`, but never more than half of either."""
    out = Plan()
    for i, (seconds, transition) in enumerate(zip(lengths, transitions, strict=True)):
        frames = max(MIN_FRAMES, to_frames(seconds))
        overlap = 0
        if i and transition != "cut":
            overlap = min(to_frames(fade), out.segments[-1].frames // 2, frames // 2)
        start = out.frames - overlap
        out.segments.append(Segment(frames, overlap, start))
        out.frames = start + frames
    return out


# ---------------------------------------------------------------- rendering items


async def _encode(args: list[str], tail: list[str], cwd: Path | None = None) -> None:
    encode = await encode_args()
    try:
        await ffmpeg(*args, *encode, "-pix_fmt", "yuv420p", *tail, cwd=cwd)
    except FFmpegError:
        if encode[1] != "h264_nvenc":
            raise
        log.warning("NVENC encode failed; retrying with x264")
        await ffmpeg(*args, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", *tail, cwd=cwd)


def _fit(size: tuple[int, int], grade: str = "") -> str:
    w, h = size
    return (f"scale={w}:{h}:force_original_aspect_ratio=decrease,{grade}pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"setsar=1,fps={FPS},format=yuv420p")


def write_cube(matrix: list[float], dest: Path, n: int = 33) -> None:
    """A take's colours as a LUT file: `matrix` is a row each for red, green and blue, of its share of the three and an
    offset, which the preview gives `feColorMatrix` (web: lib/grade.ts). ffmpeg's own colour mixer stops at shares of 2."""
    steps = [i / (n - 1) for i in range(n)]
    rows = [matrix[i:i + 4] for i in (0, 4, 8)]
    dest.write_text(f"LUT_3D_SIZE {n}\n" + "".join(
        " ".join(f"{min(1.0, max(0.0, r * x + g * y + b * z + offset)):.5f}" for x, y, z, offset in rows) + "\n"
        for b in steps for g in steps for r in steps), encoding="ascii")


def _grade(lut: str, info: Probe) -> str:
    """The filters that put a clip through a LUT (which works on RGB), there and back by the clip's own colour standard:
    HD's, unless it says it's the older one."""
    video = next((s for s in info.raw.get("streams", []) if s.get("codec_type") == "video"), {})
    std = "smpte170m" if video.get("color_space") in ("smpte170m", "bt470bg") else "bt709"
    return (f"scale=in_color_matrix={std}:out_range=pc,format=gbrp,lut3d={lut},"
            f"scale=out_color_matrix={std}:out_range=tv,format=yuv420p,setparams=colorspace={std}:range=tv,")


async def normalize_clip(clip: Clip, dest: Path, size: tuple[int, int], frames: int | None = None) -> float:
    """Trim and conform one take to exactly `frames` frames (its trimmed length when not given); returns seconds."""
    info = await probe(clip.path)
    start, length = clip_seconds((info.duration_ms or 0) / 1000, clip.trim_in, clip.trim_out)
    frames = frames or max(MIN_FRAMES, to_frames(length))
    seconds = frames / FPS
    # read a little past the end and pad the last frame, so a take a hair short still fills its frames
    inputs = ["-ss", f"{start:.3f}", "-t", f"{seconds + 0.5:.3f}", "-i", str(clip.path)]
    grade = ""
    if clip.grade:
        lut = dest.with_suffix(".cube")  # named from the folder ffmpeg runs in, so its path needs no escaping
        await anyio.to_thread.run_sync(write_cube, clip.grade, lut)
        grade = _grade(lut.name, info)
    vf = f"{_fit(size, grade)},tpad=stop_mode=clone:stop_duration=1"
    level = f",volume={clip.volume:.3f}" if clip.volume != 1 else ""
    if info.has_audio:
        audio = ["-map", "0:v", "-map", "0:a",
                 "-af", f"aformat=sample_rates=48000:channel_layouts=stereo{level},apad,atrim=0:{seconds:.6f}"]
    else:
        inputs += ["-f", "lavfi", "-t", f"{seconds:.6f}", "-i", "anullsrc=r=48000:cl=stereo"]
        audio = ["-map", "0:v", "-map", "1:a"]
    await _encode([*inputs, "-vf", vf, *audio, "-frames:v", str(frames)],
                  ["-c:a", "aac", "-b:a", "192k", "-t", f"{seconds:.6f}", str(dest)], cwd=dest.parent)
    return seconds


def _font(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, px)
        except OSError:
            continue
    return ImageFont.load_default()


CARD_TEXT_WIDTH = 0.86  # of the frame; the preview wraps its card text at the same width


def wrap(text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont, width: float) -> str:
    """Break text into lines no wider than `width` pixels, at spaces where possible (a word longer than a line is
    split between letters). Newlines the writer typed are kept."""
    lines: list[str] = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split(" "):
            candidate = f"{line} {word}" if line else word
            if font.getlength(candidate) <= width:
                line = candidate
                continue
            if line:
                lines.append(line)
            line = ""
            for ch in word:  # a word wider than the card on its own
                if line and font.getlength(line + ch) > width:
                    lines.append(line)
                    line = ""
                line += ch
        lines.append(line)
    return "\n".join(lines)


def draw_card(card: Card, size: tuple[int, int], dest: Path) -> None:
    """The card as a picture: the text centred and wrapped to the card, the subtext smaller under it."""
    w, h = size
    img = Image.new("RGB", (w, h), card.background)
    draw = ImageDraw.Draw(img)
    title, sub = _font(max(18, h // 11)), _font(max(12, h // 24))
    text = wrap(card.text, title, w * CARD_TEXT_WIDTH)
    subtext = wrap(card.subtext, sub, w * CARD_TEXT_WIDTH) if card.subtext else ""
    t_box = draw.multiline_textbbox((0, 0), text, font=title, align="center")
    s_box = draw.multiline_textbbox((0, 0), subtext, font=sub, align="center") if subtext else (0, 0, 0, 0)
    gap = h // 30 if subtext else 0
    block = (t_box[3] - t_box[1]) + gap + (s_box[3] - s_box[1])
    y = (h - block) // 2
    draw.multiline_text(((w - (t_box[2] - t_box[0])) // 2, y - t_box[1]), text, font=title, fill=card.color,
                        align="center")
    if subtext:
        y += (t_box[3] - t_box[1]) + gap
        draw.multiline_text(((w - (s_box[2] - s_box[0])) // 2, y - s_box[1]), subtext, font=sub,
                            fill=card.color, align="center")
    img.save(dest)


async def render_card(card: Card, dest: Path, size: tuple[int, int], frames: int, workdir: Path) -> None:
    still = workdir / f"{dest.stem}.png"
    await anyio.to_thread.run_sync(draw_card, card, size, still)
    seconds = frames / FPS
    await _encode(["-loop", "1", "-framerate", str(FPS), "-i", str(still),
                   "-f", "lavfi", "-t", f"{seconds:.6f}", "-i", "anullsrc=r=48000:cl=stereo",
                   "-vf", _fit(size), "-map", "0:v", "-map", "1:a", "-frames:v", str(frames)],
                  ["-c:a", "aac", "-b:a", "192k", "-t", f"{seconds:.6f}", str(dest)])


# ---------------------------------------------------------------- joining and mixing


def join_graph(lengths: list[float], transitions: list[str], fade: float, over: str = "null") -> tuple[str, float]:
    """Filter graph joining inputs 0..n-1 (video+audio) into [v][a], with the filter `over` drawing on the whole film;
    returns it and the total length (seconds)."""
    p = plan(lengths, transitions, fade)
    # Every xfade input ends on fps: one time base (1/FPS) and a stated frame rate. xfade refuses inputs whose time
    # bases differ (a concat's output and a part), and from ffmpeg 7 on also any whose rate is unknown, which both
    # setpts and concat leave behind.
    rate = f"fps={FPS}"
    # each part's sound padded or cut to exactly its frames (48 kHz: 2,000 samples a frame), or every join drifts the
    # picture a few ms from the dialogue track, which is laid on the film's own timeline
    chains = [f"[{i}:v]setpts=PTS-STARTPTS,{rate}[p{i}v];[{i}:a]asetpts=PTS-STARTPTS,"
              f"apad=whole_len={seg.frames * SAMPLES_PER_FRAME},atrim=end_sample={seg.frames * SAMPLES_PER_FRAME}[p{i}a]"
              for i, seg in enumerate(p.segments)]
    v, a = "p0v", "p0a"
    for i, seg in enumerate(p.segments[1:], 1):
        nv, na = f"v{i}", f"a{i}"
        if seg.overlap:
            d = seg.overlap / FPS
            chains.append(f"[{v}][p{i}v]xfade=transition={XFADE[transitions[i]]}:duration={d:.3f}:"
                          f"offset={seg.start / FPS:.3f}[{nv}]")
            chains.append(f"[{a}][p{i}a]acrossfade=d={d:.3f}[{na}]")
        else:
            chains.append(f"[{v}][{a}][p{i}v][p{i}a]concat=n=2:v=1:a=1[c{i}v][{na}];[c{i}v]{rate}[{nv}]")
        v, a = nv, na
    chains.append(f"[{v}]{over}[v];[{a}]anull[a]")
    return ";".join(chains), round(p.seconds, 3)


async def sound_seconds(sound: Sound) -> float:
    info = await probe(sound.path)
    full = (info.duration_ms or 0) / 1000
    available = max(0.0, full - sound.trim_in)
    return min(sound.length, available) if sound.length else available


def _placed(index: int, sound: Sound, seconds: float, total: float, label: str) -> str | None:
    """One sound trimmed, faded, set to its level and moved to its start; None if it lands after the end."""
    if sound.start >= total or seconds <= 0:
        return None
    seconds = min(seconds, total - sound.start)
    fades = ""
    if sound.fade_in:
        fades += f",afade=t=in:d={min(sound.fade_in, seconds / 2):.3f}"
    if sound.fade_out:
        d = min(sound.fade_out, seconds / 2)
        fades += f",afade=t=out:st={seconds - d:.3f}:d={d:.3f}"
    delay = round(sound.start * 1000)
    return (f"[{index}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"atrim=start={sound.trim_in:.3f}:duration={seconds:.3f},asetpts=PTS-STARTPTS{fades},"
            f"volume={sound.volume:.3f},adelay={delay}|{delay}[{label}]")


def _bus(labels: list[str], name: str, total: float) -> str:
    joined = "".join(f"[{x}]" for x in labels)
    mix = f"amix=inputs={len(labels)}:duration=longest:normalize=0," if len(labels) > 1 else ""
    return f"{joined}{mix}apad=whole_dur={total:.3f},atrim=0:{total:.3f}[{name}]"


async def mix_tracks(film: Path, sounds: list[Sound], dest: Path, workdir: Path, total: float, *,
                     duck_music: bool = True) -> None:
    """Mix the tracks under the film's own sound and write `dest` (the picture copied as is)."""
    lengths = [await sound_seconds(s) for s in sounds]
    by_track: dict[str, list[tuple[Sound, float]]] = {"dialogue": [], "music": [], "sfx": []}
    for s, seconds in zip(sounds, lengths, strict=True):
        by_track[s.track].append((s, seconds))

    dialogue = workdir / "dialogue.wav"
    if by_track["dialogue"]:
        inputs, chains, labels = [], [], []
        for s, seconds in by_track["dialogue"]:
            chain = _placed(len(inputs) // 2, s, seconds, total, f"d{len(labels)}")
            if chain:
                inputs += ["-i", str(s.path)]
                chains.append(chain)
                labels.append(f"d{len(labels)}")
        if labels:
            chains.append(_bus(labels, "dlg", total))
            await ffmpeg(*inputs, "-filter_complex", ";".join(chains), "-map", "[dlg]", "-c:a", "pcm_s16le",
                         str(dialogue))
    has_dialogue = dialogue.exists()

    inputs = ["-i", str(film)]
    chains: list[str] = ["[0:a]aformat=sample_rates=48000:channel_layouts=stereo[take]"]
    mixes = ["take"]
    if has_dialogue:
        inputs += ["-i", str(dialogue), "-i", str(dialogue)]  # read twice: once to hear, once to key the ducking
        mixes.append("1:a")
    for track in ("music", "sfx"):
        labels = []
        for s, seconds in by_track[track]:
            label = f"{track[0]}{len(labels)}"
            chain = _placed(len(inputs) // 2, s, seconds, total, label)
            if chain:
                inputs += ["-i", str(s.path)]
                chains.append(chain)
                labels.append(label)
        if not labels:
            continue
        chains.append(_bus(labels, track, total))
        if track == "music" and duck_music and has_dialogue:
            chains.append("[music][2:a]sidechaincompress=threshold=0.02:ratio=6:attack=15:release=350[musicd]")
            mixes.append("musicd")
        else:
            mixes.append(track)
    if len(mixes) == 1:  # nothing landed inside the film
        shutil.copyfile(film, dest)
        return
    chains.append("".join(f"[{m}]" for m in mixes)
                  + f"amix=inputs={len(mixes)}:duration=first:normalize=0,{LOUDNESS}[out]")
    await ffmpeg(*inputs, "-filter_complex", ";".join(chains), "-map", "0:v", "-map", "[out]", "-c:v", "copy",
                 "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.6f}", "-movflags", "+faststart", str(dest))


def film_size(takes: list[tuple[int, int]], aspect: str | None = None) -> tuple[int, int]:
    """The film's frame: its first take's size. With an `aspect` ("16:9"), the first take of that shape, or that shape
    around the first take's short side when none has it, so a phone clip doesn't turn a wide film on its side."""
    w, h = takes[0] if takes else (1280, 720)
    if aspect:
        a, b = (int(n) for n in aspect.split(":"))
        alike = [(x, y) for x, y in takes if abs(x * b / (y * a) - 1) < 0.05]  # models round their sizes to 16 or 32
        short = min(w, h)
        w, h = alike[0] if alike else (round(short * a / b), short) if a > b else (short, round(short * b / a))
    return w // 2 * 2, h // 2 * 2


async def cut_film(items: list[Item], dest: Path, workdir: Path, *, fade: float = 0.5,
                   sounds: list[Sound] | None = None, duck_music: bool = True, aspect: str | None = None,
                   texts: list[Text] | None = None, subtitled: bool = False) -> Plan:
    """Write the film to `dest` and return its plan. `film_size` says how big its frame is; `subtitled`: subtitles get
    burned in after, so the texts leave them room."""
    if not items:
        raise ValueError("nothing to cut")
    workdir.mkdir(parents=True, exist_ok=True)
    lengths, takes = [], []
    for item in items:
        if isinstance(item, Card):
            lengths.append(item.seconds)
        else:
            info = await probe(item.path)
            takes.append((info.width or 1280, info.height or 720))
            lengths.append(clip_seconds((info.duration_ms or 0) / 1000, item.trim_in, item.trim_out)[1])
    size = film_size(takes, aspect)
    p = plan(lengths, [i.transition for i in items], fade)
    parts = []
    for i, (item, seg) in enumerate(zip(items, p.segments, strict=True)):
        part = workdir / f"part_{i:03d}.mp4"
        if isinstance(item, Card):
            await render_card(item, part, size, seg.frames, workdir)
        else:
            await normalize_clip(item, part, size, seg.frames)
        parts.append(part)

    joined = dest if not sounds else workdir / "picture.mp4"
    if texts:
        (workdir / "texts.ass").write_text(texts_ass(texts, *size, subtitled=subtitled), encoding="utf-8")
    if len(parts) == 1 and not texts:
        await ffmpeg("-i", str(parts[0]), "-c", "copy", "-movflags", "+faststart", str(joined))
    else:
        graph, _ = join_graph(lengths, [i.transition for i in items], fade, "subtitles=texts.ass" if texts else "null")
        inputs = [x for part in parts for x in ("-i", str(part))]
        await _encode([*inputs, "-filter_complex", graph, "-map", "[v]", "-map", "[a]"],
                      ["-c:a", "aac", "-b:a", "192k", "-t", f"{p.seconds:.6f}", "-movflags", "+faststart",
                       str(joined)], cwd=workdir)
    if sounds:
        await mix_tracks(joined, sounds, dest, workdir, p.seconds, duck_music=duck_music)
    return p


async def cut_timeline(clips: list[Clip], dest: Path, workdir: Path, *, fade: float = 0.5) -> float:
    """Takes only, joined (extends and older exports); returns the film's length in seconds."""
    return (await cut_film(list(clips), dest, workdir, fade=fade)).seconds
