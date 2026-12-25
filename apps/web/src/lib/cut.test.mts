import assert from "node:assert/strict";
import { test } from "node:test";
import type { Asset } from "./api.ts";
import type { CinemaDoc, Shot, Take } from "./cinema.ts";
import { fitLength, lengthsOf, libraryPicks, restoreScene, restoreShot, trimsFor, withDeleted, withPicks } from "./cut.ts";

const shot = (id: string, action = id) => ({ id, action }) as Shot;
const film = (scenes: [string, ...string[]][], items: string[] = [], audio: string[] = []) => ({
  scenes: scenes.map(([id, ...shots]) => ({ id, heading: id, summary: "", shots: shots.map((s) => shot(s)) })),
  cut: { items: items.map((s) => ({ id: `i-${s}`, shot_id: s, volume: 1 })), duck_music: true, fade_seconds: 0.5,
         audio: audio.map((s) => ({ id: `a-${s}`, shot_id: s, track: "dialogue" })) },
}) as unknown as CinemaDoc;
const shots = (d: CinemaDoc) => d.scenes.map((sc) => [sc.id, ...sc.shots.map((s) => s.id)]);
const items = (d: CinemaDoc) => d.cut!.items.map((i) => i.shot_id);

test("a length another model made is the nearest this one makes that covers it", () => {
  const model = (duration: object) => ({ parameters: [{ name: "duration", ...duration }] }) as never;
  const veo = lengthsOf(model({ type: "enum", options: ["8", "4", "6"] }));
  assert.deepEqual(veo, [4, 6, 8]);
  assert.deepEqual([3, 5, 6, 20].map((s) => fitLength(veo, s)), [4, 6, 6, 8]);
  assert.deepEqual(lengthsOf(model({ type: "int", min: 5, max: 15, step: 5 })), [5, 10, 15]);
  assert.equal(fitLength(lengthsOf({ parameters: [] }), 5), 5); // a model with no lengths to pick from
});

test("a deleted scene goes back to its place with the shots it had, not ones deleted before it", () => {
  const start = film([["a", "s1"], ["b", "s2", "s3", "s4"], ["c", "s5"]], ["s4", "s1", "s2", "s5"], ["s2", "s5"]);
  const without = film([["a", "s1"], ["b", "s2", "s4"], ["c", "s5"]], ["s4", "s1", "s2", "s5"], ["s2", "s5"]);
  const saved = film([["c", "s5"], ["a", "s1"]], ["s1", "s5"], ["s5"]); // the others moved meanwhile
  const out = restoreScene(saved, withDeleted(without, [{ id: "s3", before: start }]), without.scenes[1]);
  assert.deepEqual(shots(out), [["c", "s5"], ["a", "s1"], ["b", "s2", "s4"]]);
  assert.deepEqual(items(out), ["s4", "s1", "s2", "s5"]);
  assert.deepEqual(out.cut!.audio.map((a) => a.shot_id), ["s2", "s5"]);
});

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

test("what a shot picked elsewhere stands ahead of its own takes, and is asked for only when no shot made it", () => {
  const file = (id: string) => ({ id, title: id, created_at: "" }) as Asset;
  const take = (key: string, id: string, output_type: Take["output_type"], frame: Take["frame"] = null) =>
    ({ shot_key: key, output_type, frame, made_by: "model", asset: file(id) }) as Take;
  const doc = film([["a", "s1", "s2"]]);
  const [s1, s2] = doc.scenes[0].shots;
  Object.assign(s1, { hero_asset_id: "photo", take_asset_id: "v1" });
  Object.assign(s2, { hero_asset_id: "f2", end_asset_id: "f2", take_asset_id: "v1" }); // s2 plays s1's take
  const made = [take("s1", "v2", "video"), take("s1", "v1", "video"), take("s2", "f2", "image", "start")];
  assert.deepEqual(libraryPicks(doc, made), ["photo"]);
  const listed = withPicks(doc, made, new Map([["photo", file("photo")]]));
  assert.deepEqual(listed.map((t) => [t.shot_key, t.asset?.id, t.frame, t.made_by]), [
    ["s1", "photo", "start", "library"], ["s2", "f2", "end", "shot"], ["s2", "v1", null, "shot"],
    ["s1", "v2", null, "model"], ["s1", "v1", null, "model"], ["s2", "f2", "start", "model"]]);
  assert.deepEqual(withPicks(doc, made, new Map()).length, 5); // the photo isn't there yet, or was deleted
});

test("a shot's trims stay for another take only where they fit it", () => {
  const trimmed = { ...shot("s1"), trim_in: 1, trim_out: 4 } as Shot;
  const clip = (seconds: number) => ({ duration_ms: seconds * 1000 }) as Asset;
  assert.deepEqual(trimsFor(trimmed, clip(5)), { trim_in: 1, trim_out: 4 });
  assert.deepEqual(trimsFor(trimmed, clip(3)), { trim_in: 0, trim_out: null });
  assert.deepEqual(trimsFor({ ...trimmed, trim_out: null }, clip(1)), { trim_in: 0, trim_out: null });
  assert.deepEqual(trimsFor(trimmed, undefined), { trim_in: 1, trim_out: 4 });
});
