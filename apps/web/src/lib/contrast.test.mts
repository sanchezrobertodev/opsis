import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

// The text colours of app/globals.css against every solid surface they sit on: 4.5 to 1 is the least small text needs.
// Faint and fault aren't used on what's selected.
const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");
type Rgba = [number, number, number, number];
function token(name: string): Rgba {
  const value = new RegExp(`--color-${name}: ([^;]+);`).exec(css)![1];
  if (value.startsWith("#")) return [1, 3, 5].map((i) => parseInt(value.slice(i, i + 2), 16)).concat(1) as Rgba;
  return value.match(/[\d.]+/g)!.map(Number) as Rgba;
}
const over = (top: Rgba, under: Rgba, alpha = top[3]): Rgba =>
  [0, 1, 2].map((i) => top[i] * alpha + under[i] * (1 - alpha)).concat(1) as Rgba;
const light = (c: Rgba) => [0.2126, 0.7152, 0.0722].reduce((sum, weight, i) => {
  const v = c[i] / 255;
  return sum + weight * (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
}, 0);
function contrast(a: Rgba, b: Rgba) {
  const [hi, lo] = [light(a), light(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const bay = token("bay"), sheet = token("sheet"), raised = token("raised"), fault = token("fault");
const panel = over(token("panel"), bay);
const surfaces: Record<string, Rgba> = { bay, panel, sheet, raised, "selected on the page": over(token("select"), bay),
                                         "selected on a panel": over(token("select"), panel), "selected in a dialog": over(token("select"), sheet) };

test("small text is readable on every surface", () => {
  const faint: string[] = [];
  for (const text of ["chalk", "muted", "faint", "tungsten", "done", "fault"]) {
    for (const [name, surface] of Object.entries(surfaces)) {
      if (name.startsWith("selected") && (text === "faint" || text === "fault")) continue;
      const ratio = contrast(token(text), surface);
      if (ratio < 4.5) faint.push(`${text} on ${name}: ${ratio.toFixed(2)}`);
    }
  }
  assert.deepEqual(faint, []);
});

test("a danger button's words are readable on its own tint, under the mouse too", () => {
  for (const under of [bay, panel, sheet]) {
    for (const tint of [0.15, 0.2]) assert.ok(contrast(fault, over(fault, under, tint)) >= 4.5);
  }
});
