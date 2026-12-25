"""How the exported film looks: its transitions, a take's colour and words over the picture, read back from the file.
What the preview draws of the same is in apps/web/src/lib/cut.ts, lib/grade.ts and components/cinema/CutPreview.tsx."""

from __future__ import annotations

from pathlib import Path
from typing import get_args

import pytest
from PIL import Image

from studio.cinema.document import CinemaDocument, FilmText, Transition
from studio.media.captions import PLACES, SIZES, Text
from studio.media.ffmpeg import ffmpeg
from studio.media.timeline import FPS, XFADE, Clip, cut_film

RED, BLUE = (200, 40, 40), (40, 40, 200)


async def solid(tmp_path: Path, name: str, rgb: tuple[int, int, int], seconds: float = 2.0) -> Path:
    dest = tmp_path / f"{name}.mp4"
    await ffmpeg("-f", "lavfi", "-i", f"color=c=0x{bytes(rgb).hex()}:s=640x360:r=24:d={seconds}", "-vf",
                 "scale=out_color_matrix=bt709,format=yuv420p", "-colorspace", "bt709", "-c:v", "libx264", str(dest))
    return dest


async def frame(film: Path, number: int) -> Image.Image:
    still = film.with_name(f"{film.stem}_{number}.png")
    # half a frame early, so a rounded time never lands on the next one
    await ffmpeg("-ss", f"{max(0.0, (number - 0.5) / FPS):.4f}", "-i", str(film), "-frames:v", "1", str(still))
    return Image.open(still).convert("RGB")


def near(got: tuple[int, ...], want: tuple[int, ...], tol: int = 14) -> bool:
    return all(abs(a - b) <= tol for a, b in zip(got, want, strict=True))


def test_every_choice_in_the_film_can_be_drawn():
    assert set(get_args(Transition)) == {"cut", *XFADE}
    assert set(get_args(FilmText.model_fields["place"].annotation)) == set(PLACES)
    assert set(get_args(FilmText.model_fields["size"].annotation)) == set(SIZES)


async def test_transitions_are_drawn_as_the_preview_draws_them(tmp_path):
    red, blue = await solid(tmp_path, "red", RED), await solid(tmp_path, "blue", BLUE)
    left, right = (100, 180), (540, 180)
    # frames 36 to 48 are the transition: how much of each picture shows at its first, sixth and ninth frame. The rest is
    # ffmpeg's black or white, which lie a little past a video's own (0 and 255 in luma, where the picture has 16 to 235)
    shares = {"fade": ((0.917, 0.083), (0.5, 0.5), (0.25, 0.75)), "black": ((0.572, 0), (0, 0.341), (0, 0.741))}
    past = {"fade": 0, "black": -16 * 255 / 219, "white": 235 * 255 / 219}
    for name in XFADE:
        film = tmp_path / f"{name}.mp4"
        p = await cut_film([Clip(red), Clip(blue, transition=name)], film, tmp_path / f"w_{name}", fade=0.5)
        assert (p.frames, p.segments[1].start) == (84, 36)
        assert near((await frame(film, 30)).getpixel(left), RED) and near((await frame(film, 60)).getpixel(left), BLUE)
        if name in ("slide", "wipe"):  # the new picture comes in from the right
            img = await frame(film, 42)
            assert near(img.getpixel(left), RED) and near(img.getpixel(right), BLUE), name
            continue
        for number, (a, b) in zip((37, 42, 45), shares.get(name, shares["black"]), strict=True):
            mix = tuple(min(255, max(0, round(x * a + y * b + past[name] * (1 - a - b))))
                        for x, y in zip(RED, BLUE, strict=True))
            got = (await frame(film, number)).getpixel(left)
            assert near(got, mix), (name, number, got, mix)


async def test_a_graded_take_keeps_its_place_and_the_others_keep_their_colour(tmp_path):
    red = await solid(tmp_path, "red", RED, 1.0)
    as_filmed = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0]
    grey = [0.2126, 0.7152, 0.0722, 0] * 3
    strong = [3, 0, 0, -1, 0, 1, 0, 0.1, 0, 0, 1, 0.1]  # shares above 2, and past both ends
    film = tmp_path / "film.mp4"
    await cut_film([Clip(red), Clip(red, grade=as_filmed), Clip(red, grade=grey), Clip(red, grade=strong)], film,
                   tmp_path / "w")
    plain, same, black_and_white, pushed = [(await frame(film, n)).getpixel((320, 180)) for n in (12, 36, 60, 84)]
    assert near(plain, RED, 6) and near(same, plain, 4)
    level = round(0.2126 * RED[0] + 0.7152 * RED[1] + 0.0722 * RED[2])
    assert near(black_and_white, (level,) * 3, 6)
    assert near(pushed, (255, RED[1] + 26, RED[2] + 26), 8)


async def test_words_show_where_and_when_they_should(tmp_path):
    dark = await solid(tmp_path, "dark", (16, 16, 16), 3.0)

    async def words(name: str, **kwargs) -> list[tuple[int, int, int, int] | None]:
        film = tmp_path / f"{name}.mp4"
        await cut_film([Clip(dark)], film, tmp_path / f"w_{name}",
                       texts=[Text("The harbour\nBefore {dawn}", 1.0, 1.0, **kwargs)], subtitled=name == "above")
        return [(await frame(film, n)).convert("L").point(lambda v: 255 * (v > 120)).getbbox() for n in (18, 36, 54)]

    before, low_left, after = await words("low")
    assert before is None and after is None  # only from 1 to 2 seconds
    x0, y0, x1, y1 = low_left
    assert 20 <= x0 <= 36 and x1 < 320 and 250 < y0 and y1 <= 314  # by the left side, clear of the bottom 13%
    _, above, _ = await words("above")
    assert above[1] < y0 - 25  # room for two lines of subtitles
    _, top_right, _ = await words("top", place="top-right", size="small", color="#ffcc00")
    assert top_right[0] > 320 and top_right[2] >= 600 and top_right[3] < 90
    assert top_right[3] - top_right[1] < y1 - y0


def test_words_tied_to_a_shot_leave_the_film_with_it():
    doc = CinemaDocument.model_validate({
        "scenes": [{"id": "cone", "shots": [{"id": "sone", "grade": {"warmth": 0.2}}]}],
        "cut": {"texts": [{"id": "tone", "text": "Here", "shot_id": "sone"}, {"id": "ttwo", "text": "Gone", "shot_id": "sold"},
                          {"id": "tall", "text": "Made with AI", "length": 60}]}})
    assert [t.id for t in doc.cut.texts] == ["tone", "tall"]
    with pytest.raises(ValueError, match="less than or equal to 1"):
        CinemaDocument.model_validate({"cut": {"grade": {"contrast": 1.5}}})
