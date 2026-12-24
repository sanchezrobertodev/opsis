"use client";

import type { Asset, Param } from "./api";
import type { CinemaDoc, Scene, Shot, Take } from "./cinema";

/** Mirrors studio/cinema/document.py (Cut) and the frame plan in studio/media/timeline.py. */
export const FPS = 24;
const MIN_FRAMES = 5;
const MIN_SECONDS = 0.2;

export type TitleCard = { text: string; subtext: string; duration: number; background: string; color: string;
                          transition: "cut" | "fade" };
export type CutItem = { id: string; shot_id?: string | null; card?: TitleCard | null; volume: number };
export type Track = "dialogue" | "music" | "sfx";
export type AudioClip = { id: string; track: Track; asset_id: string; label: string; start: number; trim_in: number;
                          length: number | null; volume: number; fade_in: number; fade_out: number;
                          shot_id?: string | null };
export type Cut = { items: CutItem[]; audio: AudioClip[]; duck_music: boolean; fade_seconds: number };

export const EMPTY_CUT: Cut = { items: [], audio: [], duck_music: true, fade_seconds: 0.5 };
export const TRACKS: { id: Track; label: string }[] = [
  { id: "dialogue", label: "Dialogue" }, { id: "music", label: "Music" }, { id: "sfx", label: "Sound effects" },
];
export const DEFAULT_CARD: TitleCard = { text: "Title", subtext: "", duration: 3, background: "#0d0e10",
                                         color: "#f2efe8", transition: "fade" };

export function cutOf(doc: CinemaDoc): Cut {
  return { ...EMPTY_CUT, ...(doc.cut ?? {}) };
}

export function newCutId(prefix: string) {
  const bytes = crypto.getRandomValues(new Uint8Array(3));
  return prefix + Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** Seconds to whole frames; halves round up (Python's side does the same). */
export function toFrames(seconds: number) {
  return Math.floor(seconds * FPS + 0.5);
}

/** [start, length] of a take's used part, given its full length in seconds. */
export function clipSeconds(full: number, trimIn: number, trimOut: number | null): [number, number] {
  const start = Math.min(trimIn, Math.max(0, full - MIN_SECONDS));
  const end = full ? Math.min(trimOut || full, full) : trimOut || 0;
  return [start, Math.max(MIN_SECONDS, end - start)];
}

/** The lengths a model films, shortest first: what its `duration` setting offers. */
export function lengthsOf(model: { parameters: Param[] } | undefined): number[] {
  const p = model?.parameters.find((x) => x.name === "duration");
  if (p?.type === "enum") return p.options.map(Number).filter((n) => !Number.isNaN(n)).sort((a, b) => a - b);
  if (p?.type !== "int") return [];
  return Array.from({ length: Math.floor((p.max - p.min) / (p.step ?? 1)) + 1 }, (_, i) => p.min + i * (p.step ?? 1));
}

/** The length filmed for `seconds`: the shortest offered that covers them, else the longest (the server's
 * `fit_duration`). A length picked for one model stays with the shot when the film moves to another. */
export function fitLength(offered: number[], seconds: number): number {
  return offered.find((d) => d >= seconds) ?? offered.at(-1) ?? seconds;
}

/** One place on the picture track, resolved: a picked take or a title card, with its frames on the film. */
export type Entry = {
  item: CutItem;
  shot?: Shot; n?: number; asset?: Asset; card?: TitleCard;
  transition: "cut" | "fade";
  trimFrom: number; // seconds into the take where it starts (0 for a card)
  frames: number; overlap: number; start: number; // where it sits, in frames
};

export function allShots(doc: CinemaDoc): { scene: Scene; shot: Shot; index: number }[] {
  let index = 0;
  return doc.scenes.flatMap((scene) => scene.shots.map((shot) => ({ scene, shot, index: ++index })));
}

/** `now` with `x` back where `before` had it: after the closest one ahead of it that's still there. */
function putBack<T extends { id: string }>(now: T[], before: T[], x: T): T[] {
  if (now.some((y) => y.id === x.id)) return now;
  const ahead = before.slice(0, before.findIndex((y) => y.id === x.id)).map((y) => y.id);
  const at = now.findLastIndex((y) => ahead.includes(y.id)) + 1;
  return [...now.slice(0, at), x, ...now.slice(at)];
}

/** Undoes a shot's deletion, given the film from before it: the shot goes back to its place in its scene, with its item
 * and tied sound in the cut (a save drops them with it). What was changed since stays. */
export function restoreShot(doc: CinemaDoc, before: CinemaDoc, shotId: string): CinemaDoc {
  const home = before.scenes.find((sc) => sc.shots.some((s) => s.id === shotId));
  const shot = home?.shots.find((s) => s.id === shotId);
  if (!home || !shot || allShots(doc).some((x) => x.shot.id === shotId)) return doc;
  const scenes = doc.scenes.some((sc) => sc.id === home.id)
    ? doc.scenes.map((sc) => (sc.id === home.id ? { ...sc, shots: putBack(sc.shots, home.shots, shot) } : sc))
    : [...doc.scenes, { ...home, shots: [shot] }];
  const [cut, was] = [cutOf(doc), cutOf(before)];
  return { ...doc, scenes, cut: {
    ...cut,
    items: was.items.filter((i) => i.shot_id === shotId).reduce((now, i) => putBack(now, was.items, i), cut.items),
    audio: was.audio.filter((a) => a.shot_id === shotId).reduce((now, a) => putBack(now, was.audio, a), cut.audio),
  } };
}

/** Undoes a scene's deletion the same way: it goes back to its place with the shots it had. */
export function restoreScene(doc: CinemaDoc, before: CinemaDoc, scene: Scene): CinemaDoc {
  return scene.shots.reduce((d, s) => restoreShot(d, before, s.id),
                            { ...doc, scenes: putBack(doc.scenes, before.scenes, { ...scene, shots: [] }) });
}

/** A film as it was with every shot of `gone` in it (the ones deleted so far, oldest first): what the next deletion
 * remembers, so shots undone in any order land where they were. */
export function withDeleted(doc: CinemaDoc, gone: { id: string; before: CinemaDoc }[]): CinemaDoc {
  return gone.reduceRight((d, g) => restoreShot(d, g.before, g.id), doc);
}

type Pick = { shot: Shot; id: string; output_type: "image" | "video"; frame: Take["frame"] };

/** What each shot has picked: its opening and closing frames and its take. */
function picksOf(doc: CinemaDoc): Pick[] {
  return allShots(doc).flatMap(({ shot }) => ([
    [shot.hero_asset_id, "image", "start"], [shot.end_asset_id, "image", "end"], [shot.take_asset_id, "video", null],
  ] as const).flatMap(([id, output_type, frame]) => (id ? [{ shot, id, output_type, frame }] : [])));
}

/** The picked files that no shot of the film made: chosen from the library. */
export function libraryPicks(doc: CinemaDoc, takes: Take[]): string[] {
  const made = new Set(takes.map((t) => t.asset?.id));
  return [...new Set(picksOf(doc).map((p) => p.id))].filter((id) => !made.has(id));
}

/**
 * The film's takes with what shots picked from elsewhere: a file of the library, or another shot's take (the parts of a
 * split shot share theirs). Each stands in as a take of the shot that picked it, ahead of its own, which keep their
 * numbers.
 */
export function withPicks(doc: CinemaDoc, takes: Take[], library: Map<string, Asset>): Take[] {
  const files = new Map([...takes.flatMap((t) => (t.asset ? [[t.asset.id, t.asset] as const] : [])), ...library]);
  const own = (p: Pick) => takes.some((t) => t.shot_key === p.shot.id && t.asset?.id === p.id
    && t.output_type === p.output_type && (t.frame === "end") === (p.frame === "end"));
  return [...picksOf(doc).flatMap((p): Take[] => {
    const asset = own(p) ? undefined : files.get(p.id);
    return asset ? [{ generation_id: null, shot_key: p.shot.id, frame: p.frame, output_type: p.output_type,
                      made_by: library.has(p.id) ? "library" : "shot", status: "succeeded", progress: null, error: null,
                      prompt: asset.title ?? "", asset, created_at: asset.created_at }] : [];
  }), ...takes];
}

/** The part of a take a shot plays once `asset` is its take: what it's trimmed to where that fits, else all of it. */
export function trimsFor(shot: Shot, asset: Asset | undefined): { trim_in: number; trim_out: number | null } {
  const full = (asset?.duration_ms ?? 0) / 1000;
  return full && Math.max(shot.trim_in + MIN_SECONDS, shot.trim_out ?? 0) > full ? { trim_in: 0, trim_out: null }
    : { trim_in: shot.trim_in, trim_out: shot.trim_out };
}

/**
 * The picture track: the cut's items whose shots have a picked take (cards always), then picked shots the cut
 * doesn't list yet, in story order. Timed in frames exactly as the export times them.
 */
export function sequence(doc: CinemaDoc, assets: Map<string, Asset>): { entries: Entry[]; frames: number } {
  const cut = cutOf(doc);
  const shots = allShots(doc);
  const byId = new Map(shots.map((s) => [s.shot.id, s]));
  const listed = new Set(cut.items.map((i) => i.shot_id).filter(Boolean));
  const items = [...cut.items, ...shots.filter((s) => !listed.has(s.shot.id))
    .map((s): CutItem => ({ id: autoId(s.shot.id), shot_id: s.shot.id, volume: 1 }))];
  const entries: Entry[] = [];
  let total = 0;
  for (const item of items) {
    let seconds: number, transition: "cut" | "fade", trimFrom = 0, rest: Partial<Entry>;
    if (item.card) {
      seconds = item.card.duration;
      transition = item.card.transition;
      rest = { card: item.card };
    } else {
      const s = item.shot_id ? byId.get(item.shot_id) : undefined;
      const asset = s?.shot.take_asset_id ? assets.get(s.shot.take_asset_id) : undefined;
      if (!s || !asset) continue;
      const [from, length] = clipSeconds((asset.duration_ms ?? 0) / 1000, s.shot.trim_in, s.shot.trim_out);
      seconds = length;
      trimFrom = from;
      transition = s.shot.transition;
      rest = { shot: s.shot, n: s.index, asset };
    }
    const frames = Math.max(MIN_FRAMES, toFrames(seconds));
    const prev = entries[entries.length - 1];
    const overlap = prev && transition === "fade"
      ? Math.min(toFrames(cut.fade_seconds), Math.floor(prev.frames / 2), Math.floor(frames / 2)) : 0;
    const start = total - overlap;
    entries.push({ item, transition: entries.length ? transition : "cut", trimFrom, frames, overlap, start, ...rest });
    total = start + frames;
  }
  return { entries, frames: total };
}

/** A shot's place in the cut before the cut lists it: a stable id, so it stays selected once the cut is saved. */
function autoId(shotId: string) {
  return `i${shotId}`.slice(0, 16);
}

/** The items as the cut stores them (the order the editor shows, including shots it added on its own). */
export function itemsOf(entries: Entry[]): CutItem[] {
  return entries.map((e) => e.item);
}

/** A sound put on a track from `start` seconds on; music sits lower than the rest and comes in and out softly. */
export function newSound(track: Track, asset: Asset, start: number): AudioClip {
  const music = track === "music";
  return { id: newCutId("a"), track, asset_id: asset.id, label: (asset.title ?? "").slice(0, 120), start, trim_in: 0, length: null,
           volume: music ? 0.6 : 1, fade_in: music ? 1 : 0, fade_out: music ? 2 : 0 };
}

/** The track a sound belongs on: made speech is dialogue, a made effect an effect, anything else music. */
export function trackOf(asset: Asset): Track {
  const mode = String((asset.metadata as { mode?: string } | null)?.mode);
  return ["tts", "clone", "change", "dub"].includes(mode) ? "dialogue" : mode === "sfx" ? "sfx" : "music";
}

/** Seconds of an audio clip the film uses (to its end when no length is set). */
export function audioSeconds(clip: AudioClip, asset: Asset | undefined) {
  if (!asset?.duration_ms) return clip.length ?? 0; // its length isn't known yet: take the clip's word for it
  const available = Math.max(0, asset.duration_ms / 1000 - clip.trim_in); // 0 when trimmed past its end, as the export
  return clip.length ? Math.min(clip.length, available) : available;
}

/** Where a sound plays in the preview, in frames. Fades are held to half of what plays, as the export does. */
export function soundFrames(clip: AudioClip, asset: Asset | undefined, total: number) {
  const from = toFrames(clip.start);
  const frames = asset ? Math.min(toFrames(audioSeconds(clip, asset)), Math.max(0, total - from)) : 0;
  const half = Math.floor(frames / 2);
  return { from, frames, trimBefore: toFrames(clip.trim_in), fadeIn: Math.min(toFrames(clip.fade_in), half),
           fadeOut: Math.min(toFrames(clip.fade_out), half) };
}

/**
 * The audio clips as they play: dialogue that belongs to a shot follows it (it starts where the shot starts, from
 * where the shot's take is trimmed, and lasts as long as the shot). Clips of shots that aren't in the cut drop out.
 */
export function placeSounds(cut: Cut, entries: Entry[]): AudioClip[] {
  const byShot = new Map(entries.filter((e) => e.shot).map((e) => [e.shot!.id, e]));
  return cut.audio.flatMap((clip) => {
    if (!clip.shot_id) return [clip];
    const e = byShot.get(clip.shot_id);
    return e ? [{ ...clip, start: e.start / FPS, trim_in: e.trimFrom, length: e.frames / FPS }] : [];
  });
}

/** What the export recipe takes. */
export function exportInput(projectId: string, title: string, doc: CinemaDoc, entries: Entry[]) {
  const cut = cutOf(doc);
  return {
    project_id: projectId, title, fade_seconds: cut.fade_seconds, duck_music: cut.duck_music,
    aspect_ratio: doc.settings.aspect_ratio, // as the preview shows it, whatever shape the first clip has
    items: entries.map((e, i) => (e.card
      ? { card: { ...e.card, transition: i === 0 ? "cut" : e.card.transition } }
      : { take: { asset_id: e.asset!.id, trim_in: e.shot!.trim_in, trim_out: e.shot!.trim_out,
                  transition: i === 0 ? "cut" : e.transition, volume: e.item.volume } })),
    audio: placeSounds(cut, entries).map(({ asset_id, track, start, trim_in, length, volume, fade_in, fade_out }) =>
      ({ asset_id, track, start, trim_in, length, volume, fade_in, fade_out })),
  };
}

export function timecode(seconds: number) {
  const m = Math.floor(seconds / 60);
  const s = seconds - m * 60;
  return `${m}:${s.toFixed(1).padStart(4, "0")}`;
}
