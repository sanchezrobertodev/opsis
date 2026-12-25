"use client";

import type { PlayerRef } from "@remotion/player";
import { Link2 } from "lucide-react";
import { useRef, useState } from "react";
import type { Asset } from "@/lib/api";
import { cn } from "@/lib/cn";
import { type AudioClip, audioSeconds, type Entry, FPS, type placeTexts, timecode, toFrames, TRACKS } from "@/lib/cut";
import { usePlayhead } from "./FilmPlayer";

export type Selection = { kind: "item" | "sound" | "text"; id: string } | null;
export type PlacedText = ReturnType<typeof placeTexts>[number];

const TRACK_TONE: Record<string, string> = {
  dialogue: "bg-[#3b5a4a] border-[#5f8a72]", music: "bg-[#4a4060] border-[#7468a0]", sfx: "bg-[#5a4630] border-[#9a7a4c]",
};

/** Words that show at the same time go on rows of their own. */
function rowsOf(texts: PlacedText[]): PlacedText[][] {
  const rows: PlacedText[][] = [[]];
  for (const t of [...texts].sort((a, b) => a.from - b.from)) {
    const free = rows.find((r) => !r.length || r[r.length - 1].from + r[r.length - 1].frames <= t.from);
    if (free) free.push(t); else rows.push([t]);
  }
  return rows;
}

/**
 * The cut laid out in time: the words over the picture, the picture track (takes and cards, overlapping where they join
 * with a transition) and the dialogue, music and SFX tracks. Click the ruler to move the playhead; drag words or a sound
 * sideways to move them.
 */
export function CutTimeline({ entries, texts, sounds, assets, frames, player, selected, onSelect, onSeek, onMoveText,
                              onMoveSound }: {
  entries: Entry[]; texts: PlacedText[]; sounds: AudioClip[]; assets: Map<string, Asset>; frames: number;
  player: PlayerRef | null;
  selected: Selection; onSelect: (s: Selection) => void; onSeek: (frame: number) => void;
  onMoveText: (id: string, start: number) => void; onMoveSound: (id: string, start: number) => void;
}) {
  const lanes = useRef<HTMLDivElement>(null);
  const span = Math.max(frames, FPS * 5);
  const pct = (f: number) => `${(f / span) * 100}%`;
  const seconds = span / FPS;
  const tick = seconds > 60 ? 10 : seconds > 20 ? 5 : seconds > 8 ? 2 : 1;

  const frameAt = (clientX: number) => {
    const box = lanes.current?.getBoundingClientRect();
    return box ? Math.max(0, Math.min(span, ((clientX - box.left) / box.width) * span)) : 0;
  };
  const along = { span, frameAt };
  const picking = (kind: "sound" | "text", id: string) => (
    { on: selected?.kind === kind && selected.id === id, onSelect: () => onSelect({ kind, id }) });

  return (
    <div className="flex select-none flex-col gap-1.5" aria-label="Timeline">
      <div className="flex">
        <span className="w-24 shrink-0" />
        <Ruler player={player} frames={frames} frameAt={frameAt} onSeek={onSeek}>
          {Array.from({ length: Math.floor(seconds / tick) + 1 }, (_, i) => i * tick).map((t) => (
            <span key={t} className="tabular absolute top-0 -translate-x-1/2 text-[10px] text-faint" style={{ left: pct(t * FPS) }}>
              {t}s
            </span>
          ))}
        </Ruler>
      </div>

      <div className="relative flex flex-col gap-1.5 overflow-hidden">
        {rowsOf(texts).map((row, i) => (
          <Lane key={i} label={i ? "" : "Text"}>
            {row.map(({ text: t, from, frames: length }) => (
              <Block key={t.id} name={`Text “${t.text}” at ${timecode(from / FPS)}`} words={t.text} from={from} frames={length}
                     tone="border-[#8a8170] bg-[#4d4639]" tied={Boolean(t.shot_id)} {...along} {...picking("text", t.id)}
                     onMove={(seconds) => onMoveText(t.id, seconds)} />
            ))}
          </Lane>
        ))}
        <Lane label="Picture">
          {entries.map((e) => {
            const on = selected?.kind === "item" && selected.id === e.item.id;
            return (
              <button key={e.item.id} type="button" onClick={() => onSelect({ kind: "item", id: e.item.id })}
                      aria-pressed={on} title={e.card ? e.card.text : e.shot?.action}
                      className={cn("absolute inset-y-0 overflow-hidden rounded-[3px] border text-left text-[10px] leading-tight",
                                    e.card ? "border-line bg-raised" : "border-[#55647a] bg-[#2c3646]",
                                    on && "ring-2 ring-tungsten")}
                      style={{ left: pct(e.start), width: pct(e.frames), zIndex: on ? 2 : 1 }}>
                {e.overlap > 0 && <span className="absolute inset-y-0 left-0 bg-gradient-to-r from-black/50 to-transparent"
                                        style={{ width: `${(e.overlap / e.frames) * 100}%` }} aria-hidden />}
                <span className="relative block truncate px-1.5 pt-1 text-chalk">
                  {e.card ? `“${e.card.text}”` : `${String(e.n).padStart(2, "0")} ${e.shot?.action ?? ""}`}
                </span>
              </button>
            );
          })}
        </Lane>
        <div ref={lanes} className="pointer-events-none absolute inset-y-0 left-24 right-0" aria-hidden />
        {TRACKS.map((t) => (
          <Lane key={t.id} label={t.label}>
            {sounds.filter((s) => s.track === t.id).map((s) => {
              const name = s.label || assets.get(s.asset_id)?.title || "Sound";
              return (
                <Block key={s.id} name={`${name} at ${timecode(s.start)}`} words={name} from={toFrames(s.start)}
                       frames={toFrames(audioSeconds(s, assets.get(s.asset_id)))} tone={TRACK_TONE[s.track]} tied={Boolean(s.shot_id)}
                       fixed={Boolean(s.shot_id)} {...along} {...picking("sound", s.id)}
                       onMove={(seconds) => onMoveSound(s.id, seconds)} />
              );
            })}
          </Lane>
        ))}
        <Line player={player} span={span} />
      </div>
    </div>
  );
}

// the two that show the playhead, apart from the rest: a playing film draws them again on every frame

function Ruler({ player, frames, frameAt, onSeek, children }: {
  player: PlayerRef | null; frames: number; frameAt: (clientX: number) => number; onSeek: (frame: number) => void; children: React.ReactNode;
}) {
  const playhead = usePlayhead(player);
  return (
    <div className="relative h-5 flex-1 cursor-pointer touch-pan-y border-b border-line-soft" role="slider" tabIndex={0}
         aria-label="Playhead" aria-valuemin={0} aria-valuemax={frames} aria-valuenow={playhead}
         aria-valuetext={timecode(playhead / FPS)}
         onPointerDown={(e) => onSeek(Math.round(frameAt(e.clientX)))}
         onKeyDown={(e) => {
           if (e.key === "ArrowRight") onSeek(Math.min(frames, playhead + FPS));
           if (e.key === "ArrowLeft") onSeek(Math.max(0, playhead - FPS));
         }}>
      {children}
    </div>
  );
}

function Line({ player, span }: { player: PlayerRef | null; span: number }) {
  return (
    <span className="pointer-events-none absolute inset-y-0 w-px bg-tungsten" aria-hidden
          style={{ left: `calc(6rem + (100% - 6rem) * ${usePlayhead(player) / span})` }} />
  );
}

/** Something on a lane, dragged sideways to move it unless it's `fixed`; a `tied` one moves with its shot. */
function Block({ name, words, from, frames, tone, tied, fixed = false, on, span, frameAt, onSelect, onMove }: {
  name: string; words: string; from: number; frames: number; tone: string; tied: boolean; fixed?: boolean; on: boolean;
  span: number; frameAt: (clientX: number) => number; onSelect: () => void; onMove: (seconds: number) => void;
}) {
  const [dx, setDx] = useState(0);
  const at = Math.max(0, from + dx);
  const pct = (f: number) => `${(f / span) * 100}%`;
  return (
    <button type="button" aria-pressed={on} aria-label={name} onClick={onSelect}
            onPointerDown={(e) => {
              if (fixed) return;
              const [target, x] = [e.currentTarget, e.clientX];
              target.setPointerCapture(e.pointerId);
              const moved = (ev: PointerEvent) => frameAt(ev.clientX) - frameAt(x);
              const move = (ev: PointerEvent) => setDx(moved(ev));
              const up = (ev: PointerEvent) => {
                target.removeEventListener("pointermove", move);
                target.removeEventListener("pointerup", up);
                target.removeEventListener("pointercancel", up); // a finger that scrolls the page instead
                setDx(0);
                if (ev.type === "pointerup" && Math.abs(moved(ev)) >= 1) onMove(Math.max(0, Math.round((from + moved(ev)) / (FPS / 10)) / 10));
              };
              target.addEventListener("pointermove", move);
              target.addEventListener("pointerup", up);
              target.addEventListener("pointercancel", up);
            }}
            className={cn("absolute inset-y-0 flex items-center gap-1 overflow-hidden rounded-[3px] border px-1.5 text-[10px] text-chalk",
                          tone, fixed ? "cursor-default" : "cursor-grab touch-pan-y active:cursor-grabbing", on && "ring-2 ring-tungsten")}
            // what plays past the end of the film is cut, so the block stops there too
            style={{ left: pct(at), width: pct(Math.max(2, Math.min(frames, span - at))), zIndex: on ? 2 : 1 }}>
      {tied && <Link2 className="size-3 shrink-0" aria-label="Moves with its shot" />}
      <span className="truncate">{words}</span>
    </button>
  );
}

function Lane({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex h-9">
      <span className="w-24 shrink-0 self-center pr-2 text-2xs text-muted">{label}</span>
      <div className="relative flex-1 rounded-[3px] bg-bay/60">{children}</div>
    </div>
  );
}
