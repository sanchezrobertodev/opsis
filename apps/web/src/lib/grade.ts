/** The colour of a shot's take in the cut, or of the whole film's (studio/cinema/document.py:Grade): each from -1 to 1,
 * 0 as filmed. It ends up as one matrix, so the preview (`feColorMatrix`) and the export (a LUT) do the same sum. */
export type Grade = { brightness: number; contrast: number; saturation: number; warmth: number };

export const AS_FILMED: Grade = { brightness: 0, contrast: 0, saturation: 0, warmth: 0 };
export const GRADES: { id: keyof Grade; label: string }[] = [
  { id: "brightness", label: "Brightness" }, { id: "contrast", label: "Contrast" },
  { id: "saturation", label: "Colour strength" }, { id: "warmth", label: "Warmth" },
];

/** A row each for red, green and blue: its share of the three, and an offset. */
type Matrix = number[];
const LUMA = [0.2126, 0.7152, 0.0722];

/** `b` after `a`. */
function then(a: Matrix, b: Matrix): Matrix {
  return [0, 4, 8].flatMap((r) => [0, 1, 2, 3].map((c) =>
    b[r] * a[c] + b[r + 1] * a[c + 4] + b[r + 2] * a[c + 8] + (c === 3 ? b[r + 3] : 0)));
}

function matrixOf(g: Grade): Matrix {
  const gain = 2 ** g.brightness;
  const [red, blue] = [1 + 0.2 * g.warmth, 1 - 0.2 * g.warmth];
  const k = 2 ** g.contrast;
  const s = 1 + g.saturation;
  return [
    [gain * red, 0, 0, 0, 0, gain, 0, 0, 0, 0, gain * blue, 0],
    [k, 0, 0, (1 - k) / 2, 0, k, 0, (1 - k) / 2, 0, 0, k, (1 - k) / 2], // around middle grey
    [0, 1, 2].flatMap((r) => [...LUMA.map((l, c) => l * (1 - s) + (r === c ? s : 0)), 0]),
  ].reduce(then);
}

/** A shot's grade with the film's on top, as the export takes it; undefined where the take plays as it was filmed. */
export function gradeMatrix(shot?: Grade | null, film?: Grade | null): Matrix | undefined {
  const set = [shot, film].filter((g): g is Grade => Boolean(g && GRADES.some(({ id }) => g[id])));
  return set.length ? set.map(matrixOf).reduce(then).map((n) => Math.round(n * 1e5) / 1e5) : undefined;
}

/** What each slider is there to change: how light a picture is, how far light and dark lie apart, how far its colours lie
 * from their average, and how much more red than blue that average has. */
function looksOf(p: Uint8ClampedArray, m: Matrix): Grade {
  const at = (row: number, i: number) => Math.min(1, Math.max(0,
    (m[row] * p[i] + m[row + 1] * p[i + 1] + m[row + 2] * p[i + 2]) / 255 + m[row + 3]));
  let [light, red, blue, lights, reds, blues] = [0, 0, 0, 0, 0, 0]; // sums, and of the squares
  for (let i = 0; i < p.length; i += 4) {
    const r = at(0, i), b = at(8, i);
    const y = r * LUMA[0] + at(4, i) * LUMA[1] + b * LUMA[2];
    light += y;
    red += r - y;
    blue += b - y;
    lights += y * y;
    reds += (r - y) ** 2;
    blues += (b - y) ** 2;
  }
  const n = p.length / 4;
  return { brightness: light / n, contrast: Math.sqrt(Math.max(0, lights / n - (light / n) ** 2)),
           saturation: Math.sqrt(Math.max(0, (reds + blues) / n - (red / n) ** 2 - (blue / n) ** 2)), warmth: (red - blue) / n };
}

/** How gently a match pulls: enough that two different scenes end up alike and neither looks doctored. */
const GENTLE = 0.003;

/** The grade that brings a picture close to another one as it looks in the cut (pixels as a canvas gives them): each
 * slider in turn goes up or down by smaller and smaller steps, judged only by what it's there for. Judged together, a
 * colour cast that warmth can't undo would take the colour away. */
export function matchGrade(from: Uint8ClampedArray, to: Uint8ClampedArray, toGrade?: Grade | null): Grade {
  const want = looksOf(to, matrixOf(toGrade ?? AS_FILMED));
  const off = (g: Grade, id: keyof Grade) => (looksOf(from, matrixOf(g))[id] - want[id]) ** 2 + GENTLE * g[id] ** 2;
  let best = AS_FILMED;
  for (let step = 0.32; step >= 0.01; step /= 2) for (let round = 0; round < 4; round++) for (const { id } of GRADES) {
    const tries = [0, step, -step].map((d) => ({ ...best, [id]: Math.round(Math.min(1, Math.max(-1, best[id] + d)) * 100) / 100 }));
    best = tries.reduce((a, b) => (off(b, id) < off(a, id) ? b : a));
  }
  return best;
}
