"use client";

import type { Schemas } from "@opsis/api-client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { toast } from "sonner";
import { api, type Asset, mediaUrl, unwrap } from "@/lib/api";
import { cn } from "@/lib/cn";
import { type EpisodeSettings, useChannels } from "@/lib/faceless";
import { keptNow, useKept } from "@/lib/kept";
import type { Run } from "@/lib/runs";
import { usePosts } from "@/lib/youtube";
import { useClaudeCost } from "@/components/llm/ClaudeCost";
import { Button, Field, LoadFailed } from "@/components/ui/controls";

type Shot = Schemas["ShotOut"];

const COUNT = new Intl.NumberFormat("en");
const DAY = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const percent = (share: number) => `${Math.round(share * 100)}%`;

/** How a run's video is watched on YouTube: which of its shots lose viewers, and what its channel can learn from that. */
export function Viewers({ run, video }: { run: Run; video: Asset }) {
  const id = useId();
  const posted = usePosts(video.id).data?.filter((p) => p.status === "posted");
  const post = posted?.find((p) => !p.mock) ?? posted?.at(0); // a stand-in made since has nothing to say of the real one
  const { data: seen, error, refetch } = useQuery({
    queryKey: ["posts", video.id, "viewers", post?.id],
    queryFn: () => unwrap(api.GET("/youtube/posts/{post_id}/viewers", { params: { path: { post_id: post!.id } } })),
    enabled: Boolean(post),
  });
  if (error) return <LoadFailed what="how it’s watched" error={error} retry={refetch} className="mt-4" />;
  if (!post || !seen) return null;
  const { curve = [], shots = [], worst } = seen;
  const bad = worst != null ? shots[worst] : null;
  const totals = seen.views == null ? [] : [
    ["Views", COUNT.format(seen.views)],
    ["Watched on average", `${clock(seen.average_seconds ?? 0)} of ${clock(seen.seconds)}`],
    ...(["likes", "comments", "shares"] as const).map((k) => [k[0].toUpperCase() + k.slice(1), COUNT.format(seen[k] ?? 0)]),
    ["New subscribers", COUNT.format(seen.subscribers ?? 0)],
  ];
  return (
    <section aria-labelledby={id} className="mt-4 max-w-3xl rounded-[var(--radius-panel)] bg-panel p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <h3 id={id} className="text-sm text-chalk">Where viewers leave</h3>
        <p className="text-2xs text-faint">
          {seen.mock ? "A stand-in: these numbers are made up" : seen.read_at && `From YouTube, ${DAY.format(new Date(seen.read_at))}`}
        </p>
      </div>
      {seen.note && <p className="mt-2 text-xs text-fault">YouTube couldn’t be asked since: {seen.note.replace(/\.?$/, ".")}</p>}
      {totals.length > 0 && (
        <dl className="mt-3 flex flex-wrap gap-x-6 gap-y-2">
          {totals.map(([name, value]) => (
            <div key={name} className="flex flex-col-reverse">
              <dt className="text-2xs text-faint">{name}</dt>
              <dd className="text-sm">{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {curve.length === 0 ? (
        <p className="mt-3 text-xs leading-relaxed text-muted">
          {seen.views == null ? "YouTube has no numbers yet: they come two or three days after a video is out."
            : "YouTube draws the curve of who stays once enough people have watched."} The studio asks once a day.
        </p>
      ) : (
        <>
          <Curve curve={curve} shots={shots} seconds={seen.seconds} worst={worst ?? null} />
          <p className="mt-3 text-sm leading-relaxed">
            {shots.length > 1 && <>{percent(shots[0].watching)} of the views are still on after the first shot. </>}
            {bad && <>After that, shot {worst! + 1} ({clock(bad.start)} to {clock(bad.end)}) loses the most, {percent(bad.left)}. </>}
            {seen.better_than != null && (
              <span className="text-muted">
                It keeps its viewers better than {percent(seen.better_than)} of the YouTube videos of its length.
              </span>
            )}
          </p>
          <p className="mt-1.5 text-2xs text-faint">
            The curve and the totals are YouTube’s. What each shot loses and how it compares, Opsis works out from them.
          </p>
          {shots.length > 0 && <Shots shots={shots} />}
          {shots.length > 0 && typeof run.input.channel_id === "string" && (
            <Lesson key={post.id} postId={post.id} channelId={run.input.channel_id} />
          )}
        </>
      )}
    </section>
  );
}

/** The share of the views still watching, over the shots they were watching. */
function Curve({ curve, shots, seconds, worst }: { curve: number[][]; shots: Shot[]; seconds: number; worst: number | null }) {
  const [at, setAt] = useState<number | null>(null); // the point under the pointer
  const top = Math.max(1, ...curve.map(([, share]) => share)); // over 100% where a part is watched again
  const y = (share: number) => 100 - (share / top) * 100;
  const line = [[0, curve[0][1]], ...curve].map(([x, share]) => `${x * 100},${y(share)}`).join(" ");
  const place = (s: Shot) => ({ left: `${(s.start / seconds) * 100}%`, width: `${((s.end - s.start) / seconds) * 100}%` });
  const [x, share] = at === null ? [0, 0] : curve[at];
  const under = at === null ? -1 : shots.findLastIndex((s) => s.start < x * seconds);
  const point = (e: React.PointerEvent) => {
    const box = e.currentTarget.getBoundingClientRect();
    const next = curve.findIndex(([part]) => part >= (e.clientX - box.left) / box.width);
    setAt(next < 0 ? curve.length - 1 : next);
  };
  return (
    <div className="mt-4 pl-9" role="img" aria-label={
      `The share of the views still watching, from ${percent(curve[0][1])} at the start to ${percent(curve.at(-1)![1])} at the end`}>
      <div className="relative touch-pan-y" onPointerDown={point} onPointerMove={point} onPointerLeave={() => setAt(null)}>
        <div className="relative h-40">
          {shots.map((s, i) => (
            <span key={i} style={place(s)}
                  className={cn("absolute inset-y-0", i === worst ? "bg-fault/15" : i % 2 === 0 && "bg-line-soft")} />
          ))}
          {[1, 0.5, 0].map((tick) => (
            <span key={tick} style={{ top: `${y(tick)}%` }} className="absolute inset-x-0 h-px bg-line">
              <span className="tabular absolute -left-9 -translate-y-1/2 text-2xs text-faint">{percent(tick)}</span>
            </span>
          ))}
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="absolute inset-0 size-full text-done">
            <polygon points={`0,100 ${line} 100,100`} fill="currentColor" opacity="0.1" />
            <polyline points={line} fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round"
                      vectorEffect="non-scaling-stroke" />
          </svg>
          {worst !== null && (
            <span style={{ left: `${((shots[worst].start + shots[worst].end) / 2 / seconds) * 100}%` }}
                  className="absolute top-1 -translate-x-1/2 text-2xs whitespace-nowrap text-chalk">
              Shot {worst + 1}
            </span>
          )}
          {at !== null && (
            <>
              <span style={{ left: `${x * 100}%` }} className="absolute inset-y-0 w-px bg-chalk/40" />
              <span style={{ left: `${x * 100}%`, top: `${y(share)}%` }}
                    className="absolute size-2 -translate-1/2 rounded-full bg-done ring-2 ring-sheet" />
              <div style={{ left: `${x * 100}%`, transform: `translateX(-${x * 100}%)` }}
                   className="pointer-events-none absolute bottom-full z-10 mb-1 w-max max-w-64 rounded-[var(--radius-control)] bg-sheet px-2.5 py-1.5 text-2xs shadow-lg">
                <p className="tabular text-chalk">{percent(share)} still watching at {clock(x * seconds)}</p>
                {under >= 0 && (
                  <p className="mt-0.5 line-clamp-3 text-muted">
                    Shot {under + 1}{shots[under].said && `: “${shots[under].said}”`}
                  </p>
                )}
              </div>
            </>
          )}
        </div>
        {shots.length > 0 && (
          <div className="relative mt-1 h-9">
            {shots.map((s, i) => (
              <span key={i} style={place(s)} className="absolute inset-y-0 pr-px">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                {s.picture ? <img src={mediaUrl(s.picture)} alt="" className={cn("size-full object-cover", worst !== null && i !== worst && "opacity-60")} />
                  : <span className="block size-full bg-raised" />}
              </span>
            ))}
          </div>
        )}
      </div>
      <p className="tabular mt-1 flex justify-between text-2xs text-faint"><span>0:00</span><span>{clock(seconds)}</span></p>
    </div>
  );
}

/** The same in words and numbers. */
function Shots({ shots }: { shots: Shot[] }) {
  return (
    <details className="mt-3 text-xs">
      <summary className="w-fit text-muted hover:text-chalk">Shot by shot</summary>
      <table className="mt-2 w-full text-left">
        <thead className="text-2xs text-faint">
          <tr>
            <th scope="col" className="pr-4 font-normal">Shot</th>
            <th scope="col" className="pr-4 font-normal">Its words</th>
            <th scope="col" className="pr-4 text-right font-normal">Lost</th>
            <th scope="col" className="text-right font-normal whitespace-nowrap">Still on</th>
          </tr>
        </thead>
        <tbody className="align-top">
          {shots.map((s, i) => (
            <tr key={i} className="border-t border-line-soft">
              <th scope="row" className="tabular py-1.5 pr-4 font-normal whitespace-nowrap">{i + 1}, {clock(s.start)}</th>
              <td className="py-1.5 pr-4 text-muted">{s.said}</td>
              <td className="tabular py-1.5 pr-4 text-right">{percent(Math.max(0, s.left))}</td>
              <td className="tabular py-1.5 text-right">{percent(s.watching)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}

const NOTES = 1000; // what a channel's notes hold

/** One lesson from Claude, kept in the channel's notes only once the user has read it and says so. */
function Lesson({ postId, channelId }: { postId: string; channelId: string }) {
  const id = useId();
  const qc = useQueryClient();
  const claude = useClaudeCost("faceless.lesson");
  const channel = useChannels().data?.find((c) => c.id === channelId);
  // it was paid for, so it stays until it's kept or left, whatever the user looks at meanwhile
  const [said, setSaid] = useKept<{ lesson: string; why: string } | null>(`youtube.lesson.${postId}`, null);
  const [, setForm] = useKept<Partial<EpisodeSettings>>("faceless.settings", {});
  const ask = useMutation({
    mutationFn: () => unwrap(api.POST("/youtube/posts/{post_id}/lesson", { params: { path: { post_id: postId } } })),
    onSuccess: setSaid,
    onError: (e) => toast.error(e instanceof Error ? e.message : "Claude couldn’t say"),
  });
  const keep = useMutation({
    mutationFn: async (lesson: string) => {
      const params = { path: { channel_id: channelId } };
      const { notes } = await unwrap(api.GET("/faceless/channels/{channel_id}", { params })); // this page may be hours old
      return unwrap(api.PATCH("/faceless/channels/{channel_id}", { params, body: { notes: withLesson(notes, lesson) } }));
    },
    onSuccess: (_, lesson) => {
      setSaid(undefined);
      // notes typed over in the next episode's form would be written without it, then saved over it
      if (keptNow("faceless.channel") === channelId) {
        setForm((s) => (s.notes === undefined ? s : { ...s, notes: withLesson(s.notes, lesson) }));
      }
      return qc.invalidateQueries({ queryKey: ["faceless", "channels"] });
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : "Couldn’t keep it"),
  });
  if (!channel) return null; // deleted since
  if (keep.isSuccess) {
    return <p role="status" className="mt-4 text-xs text-muted">It’s in {channel.name}’s notes now: its next episodes are written with it.</p>;
  }
  if (!said) {
    return (
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <Button size="sm" disabled={ask.isPending} onClick={() => ask.mutate()}>
          {ask.isPending ? "Asking Claude…" : "What can the next episode learn?"}
        </Button>
        <span className="text-2xs text-faint">Sends these numbers and each shot’s words to {claude.text}.</span>
      </div>
    );
  }
  const full = withLesson(channel.notes, said.lesson).length > NOTES;
  return (
    <form className="mt-4 flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); keep.mutate(said.lesson); }}>
      <Field label={`A lesson for ${channel.name}`} htmlFor={id} hint={said.why}>
        <textarea id={id} rows={2} value={said.lesson} onChange={(e) => setSaid({ ...said, lesson: e.target.value })}
                  className="w-full resize-y rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 py-2 text-sm leading-relaxed outline-none focus:border-tungsten/60" />
      </Field>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" size="sm" tone="primary" disabled={!said.lesson.trim() || full || keep.isPending}>Keep it for its next episodes</Button>
        <Button type="button" size="sm" tone="ghost" onClick={() => setSaid(undefined)}>Leave it</Button>
        <span className={cn("text-2xs", full ? "text-fault" : "text-faint")}>
          {full ? `${channel.name}’s notes have no room for it: shorten them in Faceless studio first.` : "It goes into the channel’s notes, which every script is written with."}
        </span>
      </div>
    </form>
  );
}

const withLesson = (notes: string, lesson: string) => [notes.trim(), lesson.trim()].filter(Boolean).join("\n");
