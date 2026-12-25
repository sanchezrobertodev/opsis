import assert from "node:assert/strict";
import { test } from "node:test";
import { AS_FILMED, type Grade, gradeMatrix, matchGrade } from "./grade.ts";

const grade = (g: Partial<Grade>) => ({ ...AS_FILMED, ...g });
/** A colour (0 to 1) through a grade, as the preview and the export work it out. */
const through = (m: number[] | undefined, rgb: number[]) => (m ? [0, 4, 8].map((r) => rgb.reduce((t, v, c) => t + v * m[r + c], m[r + 3])) : rgb);
const near = (got: number[], want: number[], by = 0.001) =>
  got.forEach((v, i) => assert.ok(Math.abs(v - want[i]) <= by, `${got} is not ${want}`));

test("a take nobody graded plays as it was filmed", () => {
  assert.equal(gradeMatrix(null, undefined), undefined);
  assert.equal(gradeMatrix(AS_FILMED, AS_FILMED), undefined);
});

test("each slider does what it says", () => {
  near(through(gradeMatrix(grade({ brightness: 1 })), [0.1, 0.2, 0.3]), [0.2, 0.4, 0.6]);
  near(through(gradeMatrix(grade({ contrast: 1 })), [0.5, 0.25, 0.75]), [0.5, 0, 1]); // around middle grey
  const grey = through(gradeMatrix(grade({ saturation: -1 })), [0.8, 0.4, 0.1]);
  near(grey, [grey[0], grey[0], grey[0]]);
  const [r, g, b] = through(gradeMatrix(grade({ warmth: 0.5 })), [0.5, 0.5, 0.5]);
  assert.ok(r > g && g > b);
});

test("the film's colour goes on top of the shot's", () => {
  const [shot, film] = [grade({ contrast: 0.4, warmth: -0.3 }), grade({ brightness: -0.5, saturation: 0.5 })];
  const rgb = [0.7, 0.3, 0.45];
  near(through(gradeMatrix(shot, film), rgb), through(gradeMatrix(film), through(gradeMatrix(shot), rgb)), 0.0001);
});

test("a shot is matched to another one as it looks in the cut", () => {
  // a picture with some of everything, and the same scene filmed darker, flatter and colder
  const scene = Array.from({ length: 400 }, (_, i) => [0.2 + 0.4 * ((i * 7) % 20) / 20, 0.25 + 0.3 * ((i * 3) % 25) / 25,
                                                       0.2 + 0.35 * ((i * 11) % 16) / 16]);
  const pixels = (colours: number[][]) => new Uint8ClampedArray(colours.flatMap((c) => [...c.map((v) => v * 255), 255]));
  const other = scene.map((c) => through(gradeMatrix(grade({ brightness: -0.4, contrast: -0.3, warmth: -0.5 })), c));
  const off = (a: number[][], b: number[][]) => a.reduce((t, c, i) => t + c.reduce((u, v, k) => u + Math.abs(v - b[i][k]), 0), 0) / (3 * a.length);
  const grading = gradeMatrix(matchGrade(pixels(other), pixels(scene)));
  const matched = other.map((c) => through(grading, c));
  assert.ok(off(other, scene) > 0.05 && off(matched, scene) < 0.015, `${off(other, scene)} became ${off(matched, scene)}`);
  assert.deepEqual(matchGrade(pixels(scene), pixels(scene)), AS_FILMED);
  // the other shot's own grade counts: against a scene turned black and white, the colour goes
  assert.ok(matchGrade(pixels(scene), pixels(scene), grade({ saturation: -1 })).saturation < -0.75);
  // a blue night matched to a warm dusk gets warmer: it doesn't lose its colour for a cast that warmth can't undo
  const [night, dusk] = [scene.map(([r, g, b]) => [r * 0.2, g * 0.4, b * 0.7]), scene.map(([r, g, b]) => [r, g * 0.6, b * 0.6])];
  const g = matchGrade(pixels(night), pixels(dusk));
  assert.ok(g.warmth > 0.5 && g.saturation > -0.2, JSON.stringify(g));
});
