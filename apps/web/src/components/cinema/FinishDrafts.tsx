"use client";

import { LoaderCircle } from "lucide-react";
import type { CinemaDoc, Shot, Take } from "@/lib/cinema";
import { trimsFor } from "@/lib/cut";
import { inFull, untilDay } from "@/lib/drafts";
import { quotePrice, useRunQuote } from "@/components/runs/RunQuote";
import { Button } from "@/components/ui/controls";
import type { Launch } from "./Editor";

/** Shots whose picked takes are drafts: made in full as new takes, then put in the film on a press. They're the same
 * clips, so trims and cuts stay as they are. Nothing when no shot plays a draft. */
export function FinishDrafts({ projectId, shots, takes, update, launch }: {
  projectId: string; shots: Shot[]; takes: Take[]; update: (fn: (d: CinemaDoc) => CinemaDoc) => void; launch: Launch;
}) {
  const drafts = shots.flatMap((shot) => {
    const state = inFull(shot.take_asset_id, takes);
    return state ? [{ shot, ...state }] : [];
  });
  // the parts of a split shot play one take: it's finished once, for all of them
  const open = [...new Map(drafts.filter((d) => !d.made && !d.working).map((d) => [d.shot.take_asset_id, d])).values()];
  const made = new Map(drafts.flatMap((d) => (d.made ? [[d.shot.id, d.made] as const] : [])));
  const body = open.length ? { recipe: "cinema_finish", input: {
    project_id: projectId, takes: open.map((d) => ({ shot_key: d.shot.id, take_asset_id: d.shot.take_asset_id })) } } : null;
  const quote = useRunQuote(body);
  if (!drafts.length) return null;
  const one = shots.length === 1;
  const what = open.length === 1 ? "the draft" : `${open.length} drafts`;

  return (
    <section aria-label="Drafts" className="flex flex-col gap-2 rounded-[var(--radius-panel)] bg-panel p-3">
      <p className="text-xs text-muted">
        {one ? "The take in the cut is a draft." : drafts.length === 1 ? "One shot plays a draft." : `${drafts.length} shots play drafts.`}
      </p>
      {made.size > 0 && (
        <Button size="sm" tone="primary" onClick={() => update((d) => ({ ...d, scenes: d.scenes.map((sc) => ({
          ...sc, shots: sc.shots.map((s) => {
            const clip = made.get(s.id);
            return clip ? { ...s, take_asset_id: clip.id, ...trimsFor(s, clip) } : s;
          }) })) }))}>
          {made.size === 1 ? "Use the finished take" : `Use ${made.size} finished takes`}
        </Button>
      )}
      {drafts.some((d) => d.working) && (
        <p className="flex items-center gap-1.5 text-xs text-tungsten"><LoaderCircle className="size-3.5 animate-spin" aria-hidden /> Finishing…</p>
      )}
      {body && (
        <>
          <Button size="sm" disabled={quote.charged === null}
                  onClick={() => void launch({ ...body, confirm_cost_usd: quote.charged }, `Finishing ${what}`)}>
            Finish {what}{quotePrice(quote) && ` · ${quotePrice(quote)}`}
          </Button>
          <p className="text-2xs text-faint first-letter:uppercase">
            {quote.error ?? `The same ${open.length === 1 ? "clip" : "clips"} at full size. ${open.length === 1 ? "The draft is" : "Drafts are"} kept until ${untilDay(open.map((d) => d.until).sort()[0])}.`}
          </p>
        </>
      )}
    </section>
  );
}
