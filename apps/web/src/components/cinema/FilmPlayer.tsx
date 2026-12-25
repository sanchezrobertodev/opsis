"use client";

import type { PlayerRef } from "@remotion/player";
import dynamic from "next/dynamic";
import { type Ref, useCallback, useMemo, useState, useSyncExternalStore } from "react";
import { mediaUrl } from "@/lib/api";
import type { CinemaDoc } from "@/lib/cinema";
import { type Cut, type Entry, isFilmed, placeSounds, placeTexts, soundFrames, toFrames } from "@/lib/cut";
import { gradeMatrix } from "@/lib/grade";
import { useAssetsById } from "@/lib/queries";
import type { PreviewCue, PreviewItem, PreviewSound } from "./CutPreview";

// the player draws with the browser's media elements only
const CutPlayer = dynamic(() => import("./CutPreview").then((m) => m.CutPlayer), {
  ssr: false, loading: () => <div className="aspect-video w-full rounded-[var(--radius-frame)] bg-black" />,
});

const SIZE: Record<string, [number, number]> = { "16:9": [1280, 720], "9:16": [720, 1280], "1:1": [1024, 1024],
                                                 "21:9": [1344, 576], "4:3": [1024, 768] };
export const filmSize = (doc: CinemaDoc) => SIZE[doc.settings.aspect_ratio] ?? SIZE["16:9"];

/** The player that gets `ref`: the frame it's on when asked, and ways to move and stop it. */
export function usePlayer() {
  const [player, ref] = useState<PlayerRef | null>(null);
  const frame = useCallback(() => player?.getCurrentFrame() ?? 0, [player]);
  const seek = useCallback((f: number) => player?.seekTo(f), [player]);
  const pause = useCallback(() => player?.pause(), [player]);
  return { ref, player, frame, seek, pause };
}

/** What `read` makes of the frame a player is on, as it plays. Whatever calls this is drawn again each time that
 * changes, so keep it to what shows it. */
export function usePlayhead(player: PlayerRef | null, read = (frame: number) => frame): number {
  const follow = useCallback((changed: () => void) => {
    player?.addEventListener("frameupdate", changed);
    return () => player?.removeEventListener("frameupdate", changed);
  }, [player]);
  return useSyncExternalStore(follow, () => read(player?.getCurrentFrame() ?? 0), () => read(0));
}

/** What the player shows of a film laid out by `sequence`, with its sounds and words where they play. `cues`: subtitles on
 * the picture, null for none. */
export function useFilm(cut: Cut, entries: Entry[], frames: number,
                        cues: { start: number; end: number; text: string }[] | null | undefined) {
  const sounds = useMemo(() => placeSounds(cut, entries), [cut, entries]);
  const texts = useMemo(() => placeTexts(cut, entries), [cut, entries]);
  const soundAssets = useAssetsById([...new Set(cut.audio.map((a) => a.asset_id))]);
  const film = useMemo(() => ({
    frames, duck: cut.duck_music,
    items: entries.map((e, i): PreviewItem => ({
      key: e.item.id, frames: e.frames, overlapIn: e.overlap, overlapOut: entries[i + 1]?.overlap ?? 0,
      card: e.card, transition: e.transition,
      ...(e.asset && (isFilmed(e) ? { take: {
        // the proxy where a take's codec won't play in a browser (HEVC, ProRes)
        src: mediaUrl(e.asset.proxy_url ?? e.asset.url) ?? e.asset.url, trimBefore: toFrames(e.trimFrom),
        volume: e.item.volume, grade: gradeMatrix(e.shot?.grade, cut.grade),
      } } : { still: mediaUrl(e.asset.url) })),
    })),
    sounds: sounds.flatMap((s): PreviewSound[] => {
      const asset = soundAssets.get(s.asset_id);
      const at = soundFrames(s, asset, frames);
      return asset && at.frames > 0 ? [{ key: s.id, track: s.track, src: mediaUrl(asset.url) ?? asset.url, volume: s.volume,
                                         ...at }] : [];
    }),
    texts: texts.map(({ text, from, frames }) => ({ ...text, key: text.id, from, frames })),
    cues: cues === null ? null : (cues ?? []).map((c): PreviewCue => {
      const from = toFrames(c.start);
      return { text: c.text, from, frames: Math.max(1, toFrames(c.end) - from) };
    }),
  }), [entries, sounds, soundAssets, frames, texts, cut.grade, cut.duck_music, cues]);
  return { film, sounds, texts, soundAssets };
}

/** The film in a player. An upright one is as tall as it can be with what's under it still in view. */
export function FilmPlayer({ ref, doc, film, autoPlay }: {
  ref: Ref<PlayerRef>; doc: CinemaDoc; film: ReturnType<typeof useFilm>["film"]; autoPlay?: boolean;
}) {
  const [w, h] = filmSize(doc);
  return (
    <div className="mx-auto w-full" style={{ maxWidth: `min(56rem, ${Math.round((60 * w) / h)}vh)` }}>
      <CutPlayer ref={ref} width={w} height={h} autoPlay={autoPlay} {...film} />
    </div>
  );
}
