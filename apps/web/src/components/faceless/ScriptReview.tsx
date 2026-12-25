"use client";

import { useState } from "react";
import { toast } from "sonner";
import { cn } from "@/lib/cn";
import { type Run, type Step, useAnswerCheckpoint, useReviseRun } from "@/lib/runs";
import { quotePrice, quoteText, useAnswerQuote, useRunQuote } from "@/components/runs/RunQuote";
import { Button } from "@/components/ui/controls";

const WORDS_PER_MINUTE = 150;

type FacelessRunInput = { script?: string | null; title?: string | null };

/** The faceless `review` checkpoint: read the script, edit it if you like, then approve it. */
export function ScriptReview({ run, step }: { run: Run; step: Step }) {
  const revise = useReviseRun();
  const answer = useAnswerCheckpoint();
  const input = run.input as FacelessRunInput;
  const written = run.steps.find((s) => s.key === "script")?.output as
    { script?: string; title?: string; pace?: Pace } | undefined;
  const over = step.key === "length";
  const current = input.script ?? written?.script ?? "";
  const currentTitle = input.title ?? written?.title ?? "";
  // unsaved edits; null shows the run's current script
  const [draft, setDraft] = useState<{ text: string; title: string } | null>(null);
  const text = draft?.text ?? current;
  const title = draft?.title ?? currentTitle;
  const setText = (v: string) => setDraft({ text: v, title });
  const setTitle = (v: string) => setDraft({ text, title: v });

  const dirty = text.trim() !== current.trim() || title.trim() !== currentTitle.trim();
  const words = text.trim().split(/\s+/).filter(Boolean).length;
  const revised = { ...run.input, script: text.trim(), title: title.trim() || null };
  // past the length checkpoint the narration and pictures exist: saving pays for them again
  const quote = useRunQuote(over && dirty && words >= 5 ? { recipe: run.recipe, input: revised } : null);
  const next = useAnswerQuote(run, step, over); // the clips, unless it stops at the pictures first

  function save() {
    revise.mutate({ id: run.id, input: revised }, {
      onSuccess: () => {
        setDraft(null);
        toast("Script saved. Approve it when you're happy.");
      },
      onError: (err) => toast.error(err instanceof Error ? err.message : "Could not save the script"),
    });
  }

  return (
    <div className="mt-3 flex flex-col gap-3 pl-6">
      <p className="text-xs text-muted">
        {over
          ? `${step.label}. Shorten the script and save it to voice it again (its pictures are drawn again too), or make it anyway.`
          : "Read it through. Nothing is narrated or illustrated until you approve it."}
      </p>
      {over && dirty && words >= 5 && (
        <p className="text-xs text-tungsten" aria-live="polite">
          Saving voices the script and draws its pictures again, which is paid. The episode from here with this
          script: {quoteText(quote, ["generation", "generations"])}
        </p>
      )}
      <input
        value={title}
        onChange={(e) => setTitle(e.target.value)}
        aria-label="Title"
        className="type-title h-10 rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 text-base outline-none focus:border-tungsten/60"
      />
      <textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        rows={Math.min(18, Math.max(6, Math.ceil(text.length / 90)))}
        aria-label="Script"
        className="resize-y rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 py-2 text-sm leading-relaxed outline-none focus:border-tungsten/60"
      />
      <div className="flex flex-wrap items-center gap-3">
        <span className="tabular text-2xs text-faint">
          {words} words, {written?.pace ? `about ${duration(runtime(words, written.pace))} at the narrator's pace`
                                        : `about ${(words / WORDS_PER_MINUTE).toFixed(1)} min`}
        </span>
        <div className="ml-auto flex gap-2">
          {dirty && (
            <Button size="sm" onClick={save} disabled={revise.isPending || words < 5}>
              Save changes
            </Button>
          )}
          <Button
            size="sm"
            tone="primary"
            onClick={() => answer.mutate({ id: run.id, key: step.key, choice: "approve" })}
            disabled={dirty || answer.isPending}
            title={dirty ? "Save your changes first" : undefined}
          >
            {over ? `Make it anyway${next.count ? ` · ${quotePrice(next)}` : ""}` : "Use this script"}
          </Button>
        </div>
      </div>
    </div>
  );
}

/** The narrator's measured pace and the pauses the cut adds (the script step's `pace`). */
type Pace = { wpm: number; block_s: number; gap_s: number; tail_s: number; open_s?: number };

/** How long an episode of this many words runs, like the server's `writer.episode_seconds`. */
function runtime(words: number, pace: Pace): number {
  const speech = (words / pace.wpm) * 60;
  return (pace.open_s ?? 0) + speech + pace.gap_s * (Math.max(1, Math.ceil(speech / pace.block_s)) - 1) + pace.tail_s;
}

function duration(seconds: number): string {
  return seconds < 120 ? `${Math.round(seconds)} s` : `${(seconds / 60).toFixed(1)} min`;
}

type Shown = { visual: string; motion?: string };
type Written = {
  title?: string;
  summary?: string;
  world?: string;
  opening?: Shown;
  blocks?: ({ narration: string } & Shown)[];
  shots?: ({ line?: string } & Shown)[];
  song?: { sections: { name: string; lines: string[]; picture: string }[] };
};

/** What Claude wrote, part by part: an episode's blocks, a vlog's or music video's shots, a song's sections. Each
 * with the words heard and what's seen meanwhile. Open while a question asks about it. */
export function WrittenParts({ step, open }: { step: Step; open: boolean }) {
  const out = step.output as Written;
  const seen = (s: Shown) => (s.motion ? `${s.visual} Motion: ${s.motion}` : s.visual);
  const parts = out.blocks?.map((b) => ({ words: b.narration, seen: seen(b) }))
    ?? out.shots?.map((s) => ({ words: s.line, seen: seen(s) }))
    ?? out.song?.sections.map((s) => ({ words: [`[${s.name}]`, ...s.lines].join("\n"), seen: s.picture }))
    ?? [];
  if (!parts.length) return null;
  const about = out.title || out.summary || out.world;
  return (
    <details open={open} className={cn("mt-2 pl-6", open ? "text-sm leading-relaxed" : "text-xs")}>
      <summary className="cursor-pointer text-xs text-muted hover:text-chalk">
        {parts.length} {out.blocks ? "blocks" : out.shots ? "shots" : "sections"}{about ? `: ${about}` : ""}
      </summary>
      <ol className="mt-2 flex flex-col gap-2">
        {out.opening && (
          <li className="grid grid-cols-[2rem_1fr] gap-x-2">
            <span className="tabular text-faint">00</span>
            <span className="text-faint">Before the narration: {seen(out.opening)}</span>
          </li>
        )}
        {parts.map((p, i) => (
          <li key={i} className="grid grid-cols-[2rem_1fr] gap-x-2">
            <span className="tabular text-faint">{String(i + 1).padStart(2, "0")}</span>
            <span>
              {p.words && <span className="block whitespace-pre-line text-chalk">{p.words}</span>}
              <span className="block text-faint">{p.seen}</span>
            </span>
          </li>
        ))}
      </ol>
    </details>
  );
}
