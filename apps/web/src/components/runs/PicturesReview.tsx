"use client";

import { mediaUrl, pictureOf } from "@/lib/api";
import { type Run, type Step, useAnswerCheckpoint } from "@/lib/runs";
import { Button } from "@/components/ui/controls";
import { OpensFullSize } from "@/components/ui/PictureViewer";
import { quotePrice, quoteText, useAnswerQuote } from "./RunQuote";

/** A picture and the line said over it share what's in the brackets: `still[b03]`, `voice[b03]`. */
const shotOf = (key: string) => key.slice(key.indexOf("["));

/** The stop before a run films its pictures: each with the words said over it, and what the clips will cost. */
export function PicturesReview({ run, step }: { run: Run; step: Step }) {
  const answer = useAnswerCheckpoint();
  const price = useAnswerQuote(run, step);
  const made = run.steps.filter((s) => step.depends_on.includes(s.key));
  const pictures = made.filter((s) => s.assets?.[0]?.kind === "image");
  const lines = new Map(made.filter((s) => s.assets?.[0]?.kind === "audio").map((s) => [shotOf(s.key), s]));
  const spoken = [...lines.values()].reduce((total, s) => total + (s.assets![0].duration_ms ?? 0) / 1000, 0);
  return (
    <div className="mt-3 pl-6">
      <p className="text-xs leading-relaxed text-muted">
        Each picture is the first frame of its clip, and no clip is paid for yet. Look through them, then go on.
      </p>
      <ul className="mt-3 grid grid-cols-[repeat(auto-fill,minmax(132px,1fr))] gap-x-3 gap-y-5">
        {pictures.map((s) => {
          const picture = s.assets![0];
          const line = lines.get(shotOf(s.key));
          return (
            <li key={s.key} className="flex flex-col gap-2 text-xs leading-relaxed">
              <OpensFullSize src={mediaUrl(picture.url)!} title={s.label} className="w-full">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img src={pictureOf(picture) ?? mediaUrl(picture.url)} alt="" loading="lazy"
                     className="w-full rounded-[var(--radius-frame)] bg-bay" />
              </OpensFullSize>
              <span className="text-faint">{s.label}</span>
              {line ? (
                <>
                  <span className="text-chalk">{line.prompt}</span>
                  <audio src={mediaUrl(line.assets![0].url)} controls preload="none" aria-label={line.label} className="h-8 w-full" />
                </>
              ) : lines.size > 0 && <span className="text-muted">No narration.</span>}
            </li>
          );
        })}
      </ul>
      <div className="mt-5 flex flex-wrap items-center gap-3">
        <p className="tabular flex-1 text-xs text-muted" aria-live="polite">
          {pictures.length} pictures{spoken > 0 && `, ${Math.round(spoken)} s of narration`}. Going on makes{" "}
          {quoteText(price, ["take", "takes"])}.
        </p>
        <Button size="sm" tone="primary" disabled={answer.isPending}
                onClick={() => answer.mutate({ id: run.id, key: step.key, choice: "approve" })}>
          Make the clips{quotePrice(price) && ` · ${quotePrice(price)}`}
        </Button>
      </div>
    </div>
  );
}
