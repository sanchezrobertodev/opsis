"use client";

import { LoaderCircle } from "lucide-react";
import { mediaUrl, pictureOf } from "@/lib/api";
import { cn } from "@/lib/cn";
import { type Run, type Step, useAnswerCheckpoint } from "@/lib/runs";
import { Button } from "@/components/ui/controls";
import { OpensFullSize } from "@/components/ui/PictureViewer";
import { canRedo, isLine, Redo } from "./Redo";
import { quotePrice, quoteText, useAnswerQuote } from "./RunQuote";

/** A picture and the line said over it share what's in the brackets: `still[b03]`, `voice[b03]`. */
const shotOf = (key: string) => key.slice(key.indexOf("["));

/** The stop before a run films its pictures: each with the words said over it, either made again on its own, and what
 * the clips will cost. */
export function PicturesReview({ run, step }: { run: Run; step: Step }) {
  const answer = useAnswerCheckpoint();
  const made = run.steps.filter((s) => s.kind === "generate" && step.depends_on.includes(s.key));
  const pictures = made.filter((s) => !isLine(s));
  const lines = new Map(made.filter(isLine).map((s) => [shotOf(s.key), s]));
  const spoken = [...lines.values()].reduce((total, s) => total + (s.assets?.[0]?.duration_ms ?? 0) / 1000, 0);
  const again = made.find((s) => s.status === "pending" || s.status === "running");
  const price = useAnswerQuote(run, step, !again);
  return (
    <div className="mt-3 pl-6">
      <p className="text-xs leading-relaxed text-muted">
        {run.recipe === "cinema_edit"
          ? "The take will follow this frame, and isn’t paid for yet. Have it drawn again until it’s right, then go on."
          : run.output_asset
          ? "Each picture is the first frame of its clip. Going on makes the clips of the new ones; the others stay."
          : "Each picture is the first frame of its clip, and no clip is paid for yet. Look through them, then go on."}
      </p>
      <ul className={cn("mt-3 grid gap-x-3 gap-y-5", pictures.length === 1 ? "max-w-md" // one alone is shown big enough to judge
        : "grid-cols-[repeat(auto-fill,minmax(132px,1fr))]")}>
        {pictures.map((s) => {
          const picture = s.assets?.[0];
          const shown = picture ?? s.earlier; // the one it replaces, while it's drawn again
          const line = lines.get(shotOf(s.key));
          const spokenLine = line?.assets?.[0];
          return (
            <li key={s.key} className="flex flex-col gap-2 text-xs leading-relaxed">
              {picture ? (
                <OpensFullSize src={mediaUrl(picture.url)!} title={s.label} className="w-full">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={pictureOf(picture) ?? mediaUrl(picture.url)} alt="" loading="lazy"
                       className="w-full rounded-[var(--radius-frame)] bg-bay" />
                </OpensFullSize>
              ) : (
                <span className="relative grid min-h-24 place-items-center overflow-hidden rounded-[var(--radius-frame)] bg-bay">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  {shown && <img src={pictureOf(shown) ?? mediaUrl(shown.url)} alt="" className="w-full opacity-30" />}
                  <LoaderCircle className="absolute size-5 animate-spin text-tungsten" aria-hidden />
                </span>
              )}
              <span className="flex items-center justify-between gap-1">
                <span className="text-faint">{picture ? s.label : `${s.label}, drawing it again`}</span>
                {canRedo(run, s) && <Redo run={run} step={s} />}
              </span>
              {picture && s.error && <span className="text-tungsten">{s.error}</span>}
              {line ? (
                <>
                  <span className="text-chalk">{line.prompt}</span>
                  {spokenLine ? (
                    <audio src={mediaUrl(spokenLine.url)} controls preload="none" aria-label={line.label} className="h-8 w-full" />
                  ) : <span className="text-faint">Reading it again</span>}
                  {spokenLine && line.error && <span className="text-tungsten">{line.error}</span>}
                  {canRedo(run, line) && <span className="-ml-3"><Redo run={run} step={line} /></span>}
                </>
              ) : lines.size > 0 && <span className="text-muted">No narration.</span>}
            </li>
          );
        })}
      </ul>
      <div className="mt-5 flex flex-wrap items-center gap-3">
        <p className="tabular flex-1 text-xs text-muted" aria-live="polite">
          {pictures.length === 1 ? "1 picture" : `${pictures.length} pictures`}{spoken > 0 && `, ${Math.round(spoken)} s of narration`}.{" "}
          {again ? `Waiting for ${again.label}.` : `Going on makes ${quoteText(price, ["take", "takes"])}.`}
        </p>
        <Button size="sm" tone="primary" disabled={answer.isPending || Boolean(again)}
                onClick={() => answer.mutate({ id: run.id, key: step.key, choice: "approve" })}>
          {String(step.options?.[0]?.label)}{quotePrice(price) && ` · ${quotePrice(price)}`}
        </Button>
      </div>
    </div>
  );
}
