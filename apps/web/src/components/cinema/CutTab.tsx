"use client";

import type { PlayerRef } from "@remotion/player";
import { Clapperboard } from "lucide-react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { type Asset, mediaUrl } from "@/lib/api";
import { addOwn, type CinemaDoc, type Shot, type Take, useDialogue, useSubtitles } from "@/lib/cinema";
import { type AudioClip, type Cut, cutOf, type CutText, DEFAULT_CARD, exportInput, FPS, itemsOf, newCutId, newSound,
         placeSounds, placeTexts, sequence, shotName, soundFrames, speechOf, textAt, timecode, toFrames, type Track } from "@/lib/cut";
import { gradeMatrix } from "@/lib/grade";
import { useAssetsById } from "@/lib/queries";
import { useProjectRuns } from "@/lib/runs";
import { Button, Field, LoadFailed, Segmented, Slider, Toggle } from "@/components/ui/controls";
import { GradeEditor } from "./CutColour";
import { AddButtons, AddClip, AddSound, ItemEditor, SoundEditor, TextEditor } from "./CutInspector";
import type { PreviewCue, PreviewItem, PreviewSound } from "./CutPreview";
import { CutTimeline, type Selection } from "./CutTimeline";
import type { Launch } from "./Editor";
import { FinishDrafts } from "./FinishDrafts";

// the player draws with the browser's media elements only
const CutPlayer = dynamic(() => import("./CutPreview").then((m) => m.CutPlayer), {
  ssr: false, loading: () => <div className="aspect-video w-full rounded-[var(--radius-frame)] bg-black" />,
});

const SIZE: Record<string, [number, number]> = { "16:9": [1280, 720], "9:16": [720, 1280], "1:1": [1024, 1024],
                                                 "21:9": [1344, 576], "4:3": [1024, 768] };

const SUBTITLES = {
  off: { label: "None", hint: undefined },
  burn: { label: "On the picture", hint: "The export also comes clean, and with a captions file." },
  file: { label: "In a file", hint: "The export comes with a captions file (.srt), to upload as subtitles." },
} as const;

/**
 * The cut: picked takes and title cards in order with cuts or transitions, words over them, and dialogue, music and SFX
 * tracks under them. The preview plays the same frames the export renders.
 */
export function CutTab({ projectId, title, doc, update, takes, launch }: {
  projectId: string; title: string; doc: CinemaDoc; update: (fn: (d: CinemaDoc) => CinemaDoc) => void; takes: Take[];
  launch: Launch;
}) {
  const takeAssets = useMemo(() => new Map<string, Asset>(takes.flatMap((t) => (t.asset ? [[t.asset.id, t.asset as Asset]] : []))),
                             [takes]);
  const { entries, frames } = useMemo(() => sequence(doc, takeAssets), [doc, takeAssets]);
  const cut = useMemo(() => cutOf(doc), [doc]);
  const sounds = useMemo(() => placeSounds(cut, entries), [cut, entries]);
  const texts = useMemo(() => placeTexts(cut, entries), [cut, entries]);
  const soundAssets = useAssetsById([...new Set(cut.audio.map((a) => a.asset_id))]);
  const dialogue = useDialogue(projectId);
  const player = useRef<PlayerRef>(null);
  const [playhead, setPlayhead] = useState(0);
  const [selected, setSelected] = useState<Selection>(null);
  const [adding, setAdding] = useState<Track | null>(null);
  const latest = useProjectRuns(projectId, "cinema_export").data?.[0]; // the film's last export, from any visit
  const [w, h] = SIZE[doc.settings.aspect_ratio] ?? SIZE["16:9"];
  const said = useMemo(() => (cut.subtitles !== "off" && dialogue.data ? speechOf(cut, entries, dialogue.data) : null),
                       [cut, entries, dialogue.data]);
  const subtitles = useSubtitles(projectId, said, h > w);

  // the player tells the timeline where it is
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const p = player.current;
    if (!p) return;
    const on = (e: { detail: { frame: number } }) => setPlayhead(e.detail.frame);
    p.addEventListener("frameupdate", on);
    return () => p.removeEventListener("frameupdate", on);
  }, [ready]);
  useEffect(() => {
    const t = setInterval(() => { if (player.current) { setReady(true); clearInterval(t); } }, 200);
    return () => clearInterval(t);
  }, []);
  const seek = useCallback((f: number) => { player.current?.seekTo(f); setPlayhead(f); }, []);

  const setCut = (fn: (c: Cut) => Cut) => update((d) => ({ ...d, cut: fn({ ...cutOf(d), items: itemsOf(sequence(d, takeAssets).entries) }) }));
  const patchShot = (id: string, p: Partial<Shot>) => update((d) => ({
    ...d, scenes: d.scenes.map((sc) => ({ ...sc, shots: sc.shots.map((s) => (s.id === id ? { ...s, ...p } : s)) })) }));
  const patchSound = (id: string, p: Partial<AudioClip>) => setCut((c) => ({ ...c, audio: c.audio.map((a) => (a.id === id ? { ...a, ...p } : a)) }));
  const patchText = (id: string, p: Partial<CutText>) => setCut((c) => ({ ...c, texts: c.texts.map((t) => (t.id === id ? { ...t, ...p } : t)) }));
  const addSound = useCallback((track: Track, asset: Asset) => {
    const clip = newSound(track, asset, playhead / FPS);
    update((d) => ({ ...d, cut: { ...cutOf(d), items: itemsOf(sequence(d, takeAssets).entries),
                                  audio: [...cutOf(d).audio, clip] } }));
    setSelected({ kind: "sound", id: clip.id });
  }, [playhead, update, takeAssets]);

  // each shot's own speech on the dialogue track, muting the take where it's the same speech
  const speech = (dialogue.data ?? []).filter((d) => !d.mixed && entries.some((e) => e.shot?.id === d.shot_key)
    && !cut.audio.some((a) => a.shot_id === d.shot_key && a.track === "dialogue"));
  const addDialogueTracks = () => setCut((c) => {
    const muted = new Set(speech.filter((d) => d.lip_synced).map((d) => d.shot_key));
    return {
      ...c,
      items: c.items.map((i) => (i.shot_id && muted.has(i.shot_id) ? { ...i, volume: 0 } : i)),
      audio: [...c.audio, ...speech.map((d): AudioClip => ({
        id: newCutId("a"), track: "dialogue", asset_id: d.asset.id, shot_id: d.shot_key, start: 0, trim_in: 0,
        length: null, volume: 1, fade_in: 0, fade_out: 0,
        label: `${shotName(entries.find((e) => e.shot?.id === d.shot_key)!)} dialogue` }))],
    };
  });

  const preview = useMemo(() => ({
    items: entries.map((e, i): PreviewItem => ({
      key: e.item.id, frames: e.frames, overlapIn: e.overlap, overlapOut: entries[i + 1]?.overlap ?? 0,
      // the proxy where a take's codec won't play in a browser (HEVC, ProRes)
      card: e.card, transition: e.transition,
      take: e.asset ? { src: mediaUrl(e.asset.proxy_url ?? e.asset.url) ?? e.asset.url, trimBefore: toFrames(e.trimFrom),
                        volume: e.item.volume, grade: gradeMatrix(e.shot?.grade, cut.grade) } : undefined,
    })),
    sounds: sounds.flatMap((s): PreviewSound[] => {
      const asset = soundAssets.get(s.asset_id);
      const at = soundFrames(s, asset, frames);
      return asset && at.frames > 0 ? [{ key: s.id, track: s.track, src: mediaUrl(asset.url) ?? asset.url, volume: s.volume,
                                         ...at }] : [];
    }),
    texts: texts.map(({ text, from, frames }) => ({ ...text, key: text.id, from, frames })),
    cues: cut.subtitles !== "burn" ? null : (subtitles.data?.cues ?? []).map((c): PreviewCue => {
      const from = toFrames(c.start);
      return { text: c.text, from, frames: Math.max(1, toFrames(c.end) - from) };
    }),
  }), [entries, sounds, soundAssets, frames, texts, cut.grade, cut.subtitles, subtitles.data]);

  if (!entries.length) {
    return (
      <div className="flex flex-col items-start gap-4 p-6 text-sm text-muted">
        Pick a take for at least one shot in the storyboard; picked takes line up here in story order.
        <AddClip onAdd={(a) => update((d) => addOwn(d, a))} />
      </div>
    );
  }
  const picked = selected?.kind === "item" ? entries.findIndex((e) => e.item.id === selected.id) : -1;
  const sound = selected?.kind === "sound" ? cut.audio.find((a) => a.id === selected.id) : undefined;
  const words = selected?.kind === "text" ? cut.texts.find((t) => t.id === selected.id) : undefined;
  const missing = doc.scenes.flatMap((s) => s.shots).filter((s) => !s.take_asset_id).length;

  const move = (from: number, to: number) => setCut((c) => {
    const items = [...c.items];
    const [it] = items.splice(from, 1);
    items.splice(to, 0, it);
    return { ...c, items };
  });

  /** Where words can be read: they fade in. */
  const readable = (from: number, length: number) => from + Math.min(FPS / 2, Math.floor(length / 2));
  // what's picked on the picture shows in the preview, so its colour or its words can be judged
  const select = (s: Selection) => {
    setSelected(s);
    const e = s?.kind === "item" ? entries.find((x) => x.item.id === s.id) : undefined;
    const t = s?.kind === "text" ? texts.find((x) => x.text.id === s.id) : undefined;
    if (e && (playhead < e.start || playhead >= e.start + e.frames)) seek(e.start + e.overlap);
    if (t && (playhead < t.from || playhead >= t.from + t.frames)) seek(readable(t.from, t.frames));
  };

  return (
    <div className="grid h-full grid-cols-1 lg:grid-cols-[minmax(0,1fr)_380px]">
      <div className="flex min-h-0 flex-col gap-4 overflow-y-auto p-6 scrollbar-quiet">
        {/* an upright film is as tall as it can be with the timeline still in view */}
        <div className="mx-auto w-full" style={{ maxWidth: `min(56rem, ${Math.round((60 * w) / h)}vh)` }}>
          <CutPlayer ref={player} frames={frames} width={w} height={h} duck={cut.duck_music} {...preview} />
        </div>
        <div className="flex flex-wrap items-center gap-3 text-2xs text-faint">
          <span className="tabular text-xs text-chalk" aria-label="Film length">{timecode(frames / FPS)}</span>
          <span>{entries.length} item{entries.length === 1 ? "" : "s"}{missing ? `; ${missing} shot${missing === 1 ? "" : "s"} without a picked take left out` : ""}</span>
        </div>
        <CutTimeline entries={entries} texts={texts} sounds={sounds} assets={soundAssets} frames={frames} playhead={playhead}
                     selected={selected} onSelect={select} onSeek={seek}
                     onMoveText={(id, start) => patchText(id, textAt(entries, start, Boolean(cut.texts.find((t) => t.id === id)?.shot_id)))}
                     onMoveSound={(id, start) => patchSound(id, { start })} />
        <AddButtons onClip={(a) => {
          const shown = entries.filter((e) => e.shot); // it goes after the shot at the playhead
          const at = shown.findLast((e) => e.start <= playhead) ?? shown[0];
          update((d) => addOwn(d, a, at?.shot?.id));
        }} onCard={() => {
          const at = entries.findIndex((e) => e.start + e.frames > playhead);
          const item = { id: newCutId("i"), card: { ...DEFAULT_CARD }, volume: 1 };
          setCut((c) => { const items = [...c.items]; items.splice(at < 0 ? items.length : at, 0, item); return { ...c, items }; });
          setSelected({ kind: "item", id: item.id });
        }} onText={() => {
          const from = Math.min(playhead, frames - 1);
          const text: CutText = { id: newCutId("t"), text: "Your words", length: 3, place: "bottom-left", size: "medium",
                                  color: "#ffffff", ...textAt(entries, from / FPS, true) };
          setCut((c) => ({ ...c, texts: [...c.texts, text] }));
          setSelected({ kind: "text", id: text.id });
          seek(readable(from, frames - from));
        }} onSound={setAdding} onDialogue={addDialogueTracks} dialogueReady={speech.length} />
      </div>

      <aside className="flex min-h-0 flex-col gap-5 overflow-y-auto border-t border-line-soft p-5 scrollbar-quiet lg:border-t-0 lg:border-l">
        {picked >= 0 ? (
          <ItemEditor entry={entries[picked]} index={picked} entries={entries}
                      onMove={(to) => { move(picked, to); }}
                      onShot={(p) => entries[picked].shot && patchShot(entries[picked].shot!.id, p)}
                      onItem={(p) => setCut((c) => ({ ...c, items: c.items.map((i) => (i.id === entries[picked].item.id
                        || (i.shot_id && i.shot_id === entries[picked].shot?.id) ? { ...i, ...p } : i)) }))}
                      onRemove={() => { setCut((c) => ({ ...c, items: c.items.filter((i) => i.id !== entries[picked].item.id) })); setSelected(null); }} />
        ) : sound ? (
          <SoundEditor clip={sounds.find((s) => s.id === sound.id) ?? sound} asset={soundAssets.get(sound.asset_id)}
                       onChange={(p) => patchSound(sound.id, p)}
                       onRemove={() => { setCut((c) => ({ ...c, audio: c.audio.filter((a) => a.id !== sound.id) })); setSelected(null); }} />
        ) : words ? (
          <TextEditor text={words} entries={entries} length={frames / FPS} onChange={(p) => patchText(words.id, p)}
                      onRemove={() => { setCut((c) => ({ ...c, texts: c.texts.filter((t) => t.id !== words.id) })); setSelected(null); }} />
        ) : (
          <p className="text-xs leading-relaxed text-muted">
            Select a shot, card, text or sound on the timeline to edit it. New ones go in at the playhead.
          </p>
        )}
        <div className="mt-auto flex flex-col gap-3 border-t border-line-soft pt-4">
          <FinishDrafts projectId={projectId} shots={entries.flatMap((e) => (e.shot ? [e.shot] : []))} takes={takes}
                        update={update} launch={launch} />
          {entries.some((e) => e.overlap > 0) && (
            <Field label="Transition length" htmlFor="transition-length">
              <Slider id="transition-length" value={cut.fade_seconds} min={0.1} max={2} step={0.1}
                      format={(v) => `${v.toFixed(1)} s`} onChange={(v) => setCut((c) => ({ ...c, fade_seconds: v }))} />
            </Field>
          )}
          <GradeEditor label="Colour of the whole film" value={cut.grade} onChange={(grade) => setCut((c) => ({ ...c, grade }))} />
          <Field label="Subtitles" hint={SUBTITLES[cut.subtitles].hint}>
            <Segmented label="Subtitles" value={cut.subtitles} options={["off", "burn", "file"] as const}
                       render={(v) => SUBTITLES[v].label} onChange={(v) => setCut((c) => ({ ...c, subtitles: v }))} />
          </Field>
          {cut.subtitles !== "off" && (dialogue.isError || subtitles.isError) && (
            <LoadFailed what="the film’s speech" error={dialogue.error ?? subtitles.error}
                        retry={() => void (dialogue.isError ? dialogue : subtitles).refetch()} />
          )}
          {said && Boolean(subtitles.data?.untimed) && (
            <p className="text-2xs text-faint">
              {subtitles.data!.untimed === 1 ? "One recording has" : `${subtitles.data!.untimed} recordings have`} no
              words with it, so what it says gets no subtitles.
            </p>
          )}
          {said?.length === 0 && (
            <p className="text-2xs text-faint">
              Nobody speaks in the cut yet: subtitles come from takes that say their lines and from the dialogue track.
            </p>
          )}
          <Toggle label="Lower the music under dialogue" hint="So the words stay clear" checked={cut.duck_music}
                  onChange={(v) => setCut((c) => ({ ...c, duck_music: v }))} />
          {latest && (
            <p className="text-xs text-muted">
              {latest.status === "succeeded"
                ? `Exported, ${timecode((latest.output_asset?.duration_ms ?? 0) / 1000)}. `
                : latest.status === "failed" ? <span className="text-fault">{latest.error} </span>
                : latest.status === "canceled" ? "Export canceled. " : "Exporting… "}
              <Link href={`/runs/${latest.id}`} className="text-chalk underline">Open the export</Link>
            </p>
          )}
          <Button tone="primary" size="lg" disabled={cut.subtitles !== "off" && !said}
                  onClick={() => void launch({ recipe: "cinema_export", input: exportInput(projectId, title, doc, entries, said ?? []) }, "Export")}>
            <Clapperboard className="size-4" aria-hidden />
            Export the film
          </Button>
        </div>
      </aside>
      {adding && <AddSound track={adding} open onClose={() => setAdding(null)} onAdd={(a) => addSound(adding, a)} />}
    </div>
  );
}
