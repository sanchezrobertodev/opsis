"use client";

import { useMemo } from "react";
import type { Asset } from "@/lib/api";
import { type CinemaDoc, type Shot, useSubtitles } from "@/lib/cinema";
import { cn } from "@/lib/cn";
import { cutOf, FPS, isFilmed, linesOf, sequence, shotName, timecode } from "@/lib/cut";
import { Button, Dialog, Select } from "@/components/ui/controls";
import { FilmPlayer, filmSize, useFilm, usePlayer, usePlayhead } from "./FilmPlayer";

/**
 * The storyboard played as a film, to judge its order and lengths while changing them costs nothing: picked takes as they
 * are, and for the other shots what stands in for them, as long as they'll be filmed, with their lines as captions.
 */
export function StoryboardPlayer({ projectId, doc, assets, lengths, lengthOf, onLength, onEdit, onClose }: {
  projectId: string; doc: CinemaDoc; assets: Map<string, Asset>; lengths: number[]; lengthOf: (shot: Shot) => number;
  onLength: (shotId: string, seconds: number) => void; onEdit: (shotId: string) => void; onClose: () => void;
}) {
  const { entries, frames } = useMemo(() => sequence(doc, assets, lengthOf), [doc, assets, lengthOf]);
  const cut = useMemo(() => {
    const c = cutOf(doc); // its loose words and effects are timed to the cut, where other shots play
    return { ...c, audio: c.audio.filter((a) => a.shot_id || a.track === "music"), texts: c.texts.filter((t) => t.shot_id) };
  }, [doc]);
  const unsaid = useMemo(() => entries.filter((e) => !isFilmed(e)).flatMap(linesOf), [entries]);
  const [w, h] = filmSize(doc);
  const captions = useSubtitles(projectId, unsaid.length ? unsaid : null, h > w).data?.cues;
  const { film } = useFilm(cut, entries, frames, unsaid.length ? captions : null);
  const { ref, player, seek, pause } = usePlayer();
  const now = entries[usePlayhead(player, (frame) => entries.findLastIndex((e) => e.start <= frame))] ?? entries[0];
  const shot = now.shot!;
  const unfilmed = entries.filter((e) => !isFilmed(e)).length;

  return (
    <Dialog open onClose={onClose} title="Storyboard" wide>
      <div className="flex flex-col gap-3">
        <FilmPlayer ref={ref} doc={doc} film={film} autoPlay />
        <ol className="flex gap-0.5" aria-label="Shots">
          {entries.map((e) => (
            <li key={e.item.id} className="min-w-0" style={{ flex: `${e.frames} 1 0` }}>
              <button type="button" onClick={() => seek(e.start + e.overlap)} aria-current={e === now ? "true" : undefined}
                      aria-label={`${shotName(e)}, ${(e.frames / FPS).toFixed(1)} s`} title={e.shot?.action}
                      className={cn("tabular h-7 w-full truncate rounded-[3px] border text-2xs",
                                    e === now ? "border-tungsten text-chalk" : "border-line-soft text-faint hover:text-chalk")}>
                {e.n}
              </button>
            </li>
          ))}
        </ol>
        {/* it stops while you change the shot, so the next one doesn't take its place under your hand */}
        <div key={shot.id} className="flex min-h-10 flex-wrap items-center gap-3" onPointerDown={pause} onFocus={pause}>
          <p className="line-clamp-2 min-w-56 flex-1 text-xs"><span className="text-chalk">{shotName(now)}</span> {shot.action}</p>
          {!isFilmed(now) && lengths.length > 0 && (
            <label className="flex items-center gap-2 text-xs">Length
              <Select value={String(lengthOf(shot))} onChange={(v) => onLength(shot.id, Number(v))}
                      options={lengths.map((d) => ({ value: String(d), label: `${d} s` }))} />
            </label>
          )}
          <Button size="sm" onClick={() => onEdit(shot.id)}>Edit the shot</Button>
        </div>
        <p className="tabular text-2xs text-faint">
          {timecode(frames / FPS)} in {entries.length} shot{entries.length === 1 ? "" : "s"}.
          {unfilmed > 0 && ` ${unfilmed} ${unfilmed === 1 ? "isn’t" : "aren’t"} filmed yet: you see the opening frame or the description, and the lines as captions.`}
        </p>
      </div>
    </Dialog>
  );
}
