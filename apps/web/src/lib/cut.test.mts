import assert from "node:assert/strict";
import { test } from "node:test";
import type { Asset } from "./api.ts";
import type { CinemaDoc, Shot, Take } from "./cinema.ts";
import { cutOf, engineOf, exportInput, fitLength, lengthsOf, libraryPicks, linesOf, placeTexts, restoreScene, restoreShot, sequence,
         speechOf, textAt, trimsFor, withDeleted, withPicks } from "./cut.ts";

const shot = (id: string, action = id) => ({ id, action }) as Shot;
/** `tied`: the shots with a sound and words of their own in the cut. */
const film = (scenes: [string, ...string[]][], items: string[] = [], tied: string[] = []) => ({
  scenes: scenes.map(([id, ...shots]) => ({ id, heading: id, summary: "", shots: shots.map((s) => shot(s)) })),
  cut: { items: items.map((s) => ({ id: `i-${s}`, shot_id: s, volume: 1 })), duck_music: true, fade_seconds: 0.5,
         audio: tied.map((s) => ({ id: `a-${s}`, shot_id: s, track: "dialogue" })),
         texts: tied.map((s) => ({ id: `t-${s}`, shot_id: s, text: s })) },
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
  const engines = [{ id: "seedance", label: "Seedance", modes: {} }, { id: "veo", label: "Veo", modes: {} }];
  const studio = { engine_param: "engine", engines, director: [] }; // it films on the engine picked, whose lengths count
  assert.deepEqual([{ engine: "veo" }, { engine: "gone" }, undefined].map((p) => engineOf(studio, p)?.id), ["veo", "seedance", "seedance"]);
  assert.equal(engineOf(null, {}), undefined);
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

test("a deleted shot goes back to its place, with its item, sound and words in the cut", () => {
  const before = film([["a", "s1", "s2"], ["b", "s3"]], ["s3", "s2", "s1"], ["s2", "s3"]);
  const saved = film([["a", "s1"], ["b", "s3"]], ["s3", "s1"], ["s3"]); // a save drops them with the shot
  const out = restoreShot(saved, before, "s2");
  assert.deepEqual(shots(out), [["a", "s1", "s2"], ["b", "s3"]]);
  assert.deepEqual(items(out), ["s3", "s2", "s1"]);
  assert.deepEqual(out.cut!.audio.map((a) => a.id), ["a-s2", "a-s3"]);
  assert.deepEqual(out.cut!.texts.map((t) => t.id), ["t-s2", "t-s3"]);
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

/** Three takes of 4 s, the second coming in through black over half a second, with a card before the third. */
function cutFilm(cut: object = {}, own: Record<string, object> = {}) {
  const doc = film([["a", "s1", "s2", "s3"]]);
  doc.scenes[0].shots.forEach((s) => Object.assign(s, { take_asset_id: `v-${s.id}`, trim_in: 0, trim_out: null, transition: "cut",
                                                        lines: [], ...own[s.id] }));
  Object.assign(doc.scenes[0].shots[1], { transition: "black" });
  const items = [["s1"], ["s2"], [null, 1], ["s3"]].map(([shot_id, card]) => ({
    id: `i-${shot_id ?? "card"}`, shot_id, volume: 1, ...(card && { card: { text: "Later", duration: 1, transition: "cut" } }) }));
  Object.assign(doc, { settings: { aspect_ratio: "16:9" }, cut: { items, audio: [], duck_music: true, fade_seconds: 0.5, ...cut } });
  const clips = new Map(["s1", "s2", "s3"].map((s) => [`v-${s}`, { id: `v-${s}`, duration_ms: 4000, has_audio: true } as Asset]));
  return { doc, cut: cutOf(doc), ...sequence(doc, clips) };
}

test("words over the picture show for as long as their shot does, and move with it", () => {
  const text = { text: "Harbour", length: 3, place: "bottom-left", size: "medium", color: "#ffffff" };
  const texts = [{ ...text, id: "tied", start: 2.5, shot_id: "s2" }, { ...text, id: "loose", start: 11 },
                 { ...text, id: "gone", start: 0, shot_id: "s9" }, { ...text, id: "past", start: 13, shot_id: null }];
  const { cut, entries, frames, doc } = cutFilm({ texts });
  assert.deepEqual([entries.map((e) => e.start), frames], [[0, 84, 180, 204], 300]); // 12 frames shared by the first two
  assert.deepEqual(placeTexts(cut, entries).map((t) => [t.text.id, t.from, t.frames]),
                   [["tied", 144, 36], ["loose", 264, 36]]); // to the end of its shot, and of the film
  assert.deepEqual((exportInput("p", "Film", doc, entries).texts ?? []).map((t) => [t.start, t.length]), [[6, 1.5], [11, 1.5]]);
  assert.equal("texts" in exportInput("p", "Film", cutFilm().doc, entries), false); // an export without any is as it was

  assert.deepEqual(textAt(entries, 3.5, true), { start: 0, shot_id: "s2" }); // where two overlap, the one coming in
  assert.deepEqual(textAt(entries, 4.2, true).shot_id, "s2");
  assert.ok(Math.abs(textAt(entries, 4.2, true).start - 0.7) < 1e-9);
  assert.deepEqual(textAt(entries, 8, true), { start: 8, shot_id: null }); // nothing to move with over a card
  assert.deepEqual(textAt(entries, 4.2, false), { start: 4.2, shot_id: null });
});

test("subtitles say what's heard: the dialogue track, else a take's own speech or its shot's lines", () => {
  const track = { id: "a1", track: "dialogue", asset_id: "voice", shot_id: "s1", start: 0, trim_in: 0, length: null, volume: 1 };
  const lines = { lines: [{ who: "nova", text: " Who goes there? " }, { who: "", text: " " }] };
  const { cut, entries } = cutFilm({ audio: [track, { ...track, id: "a2", track: "music", shot_id: null }] },
                                   { s1: lines, s2: { ...lines, trim_in: 1 }, s3: lines });
  const said = (heard: object[]) => speechOf(cut, entries, heard as never).map((s) =>
    [s.asset_id ?? s.lines, s.start, s.trim_in, s.length, ...(s.take_length ? [s.take_length] : [])]);
  const heard = (shot_key: string, how: object) => ({ shot_key, asset: { id: `speech-${shot_key}` }, lip_synced: false, mixed: false, ...how });
  // a trimmed take leaves out what's said in the part that's gone, so its length in full goes along
  assert.deepEqual(said([]), [["voice", 0, 0, 4], [["Who goes there?"], 3.5, 1, 3, 4], [["Who goes there?"], 7.5, 0, 4, 4]]);
  assert.deepEqual(said([heard("s1", { lip_synced: true }), heard("s2", { lip_synced: true }), heard("s3", { mixed: true })]),
                   [["voice", 0, 0, 4], ["speech-s2", 3.5, 1, 3], ["speech-s3", 7.5, 0, 4]]);
  assert.deepEqual(said([heard("s2", {}), heard("s3", {})]), [["voice", 0, 0, 4]]); // speech the takes don't carry
  entries[1].item.volume = 0; // a muted take says nothing
  assert.deepEqual(said([]).length, 2);
});

test("the storyboard plays every shot in story order, with something in place of the ones not filmed", () => {
  const doc = film([["a", "s1", "s2", "s3"], ["b", "s4", "s5"]], ["s4"]); // the cut lists its one filmed shot, muted
  doc.cut!.items[0].volume = 0;
  const [s1, s2, s3, s4, s5] = doc.scenes.flatMap((sc) => sc.shots.map((s) => Object.assign(s, { transition: "cut" })));
  Object.assign(s1, { hero_asset_id: "open", end_asset_id: "close", duration: 4, continuity: "cut", lines: [{ who: "", text: " Hello? " }] });
  Object.assign(s2, { continuity: "continue", transition: "fade" }); // goes on from the first: holds its closing frame
  Object.assign(s3, { continuity: "continue", end_asset_id: null }); // and from there on
  Object.assign(s4, { take_asset_id: "take", trim_in: 1, trim_out: 3 });
  Object.assign(s5, { continuity: "continue", action: "x".repeat(300) }); // from a take, whose last frame isn't at hand
  const assets = new Map(Object.entries({ open: "image", close: "image", take: "video" })
    .map(([id, kind]) => [id, { id, kind, duration_ms: kind === "video" ? 5000 : null } as Asset]));
  const { entries, frames } = sequence(doc, assets, (s) => s.duration ?? 5);
  assert.deepEqual(entries.map((e) => [e.n, e.asset?.id ?? e.card?.text, e.frames / 24, e.item.volume]),
                   [[1, "open", 4, 1], [2, "close", 5, 1], [3, "close", 5, 1], [4, "take", 2, 0], [5, "Shot 05", 5, 1]]);
  assert.equal(entries[4].card!.subtext.length, 241); // cut to fit on the card
  assert.equal(frames, 21 * 24 - 12); // the fade into the second overlaps the first
  assert.deepEqual(linesOf(entries[0]), [{ start: 0, length: 4, trim_in: 0, lines: ["Hello?"], take_length: null }]); // as long as the shot
  assert.deepEqual(sequence(doc, assets).entries.map((e) => e.n), [4]); // the cut still has filmed shots only
});
