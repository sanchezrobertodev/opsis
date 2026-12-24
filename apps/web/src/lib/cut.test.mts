import assert from "node:assert/strict";
import { test } from "node:test";
import type { CinemaDoc, Shot } from "./cinema.ts";
import { restoreShot, withDeleted } from "./cut.ts";

const shot = (id: string, action = id) => ({ id, action }) as Shot;
const film = (scenes: [string, ...string[]][], items: string[] = [], audio: string[] = []) => ({
  scenes: scenes.map(([id, ...shots]) => ({ id, heading: id, summary: "", shots: shots.map((s) => shot(s)) })),
  cut: { items: items.map((s) => ({ id: `i-${s}`, shot_id: s, volume: 1 })), duck_music: true, fade_seconds: 0.5,
         audio: audio.map((s) => ({ id: `a-${s}`, shot_id: s, track: "dialogue" })) },
}) as unknown as CinemaDoc;
const shots = (d: CinemaDoc) => d.scenes.map((sc) => [sc.id, ...sc.shots.map((s) => s.id)]);
const items = (d: CinemaDoc) => d.cut!.items.map((i) => i.shot_id);

test("a deleted shot goes back to its place, with its item and sound in the cut", () => {
  const before = film([["a", "s1", "s2"], ["b", "s3"]], ["s3", "s2", "s1"], ["s2", "s3"]);
  const saved = film([["a", "s1"], ["b", "s3"]], ["s3", "s1"], ["s3"]); // a save drops them with the shot
  const out = restoreShot(saved, before, "s2");
  assert.deepEqual(shots(out), [["a", "s1", "s2"], ["b", "s3"]]);
  assert.deepEqual(items(out), ["s3", "s2", "s1"]);
  assert.deepEqual(out.cut!.audio.map((a) => a.id), ["a-s2", "a-s3"]);
  // before the save, the cut still lists them: nothing doubles
  assert.deepEqual(items(restoreShot({ ...before, scenes: saved.scenes }, before, "s2")), ["s3", "s2", "s1"]);
});

test("what changed since the deletion stays", () => {
  const before = film([["a", "s1", "s2", "s3"]]);
  const now = film([["a", "s3", "s4"]]); // s1 deleted too, s4 added
  now.scenes[0].shots[0] = shot("s3", "rewritten");
  const out = restoreShot(now, before, "s2");
  assert.deepEqual(shots(out), [["a", "s2", "s3", "s4"]]);
  assert.equal(out.scenes[0].shots[1].action, "rewritten");
  assert.equal(restoreShot(out, before, "s2"), out); // twice is once
  assert.deepEqual(shots(restoreShot(film([["b", "s9"]]), before, "s1")), [["b", "s9"], ["a", "s1"]]); // its scene went
});

test("shots deleted one after another go back to their places in whatever order they're undone", () => {
  const orders = (ids: string[]): string[][] => (ids.length < 2 ? [ids]
    : ids.flatMap((id) => orders(ids.filter((x) => x !== id)).map((rest) => [id, ...rest])));
  const all = ["s1", "s2", "s3", "s4"];
  for (const deleted of orders(all)) for (const undone of orders(deleted)) {
    let now = film([["a", ...all]], all);
    const gone: { id: string; before: CinemaDoc }[] = [];
    for (const id of deleted) {
      gone.push({ id, before: withDeleted(now, gone) });
      const left = now.scenes[0].shots.map((s) => s.id).filter((s) => s !== id);
      now = film([["a", ...left]], left);
    }
    for (const id of undone) now = restoreShot(now, gone.find((g) => g.id === id)!.before, id);
    assert.deepEqual([shots(now), items(now)], [[["a", ...all]], all], `deleted ${deleted}, undone ${undone}`);
  }
});
