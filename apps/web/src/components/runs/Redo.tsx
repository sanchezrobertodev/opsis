"use client";

import { useId, useState } from "react";
import { type Run, type Step, useRedoStep } from "@/lib/runs";
import { Button, Dialog, Field } from "@/components/ui/controls";
import { quotePrice, quoteText, useRedoQuote } from "./RunQuote";
import { StepAsset } from "./StepAsset";

const AND = new Intl.ListFormat("en", { type: "conjunction" });

/** A line of narration: it's read, where everything else is made. */
export const isLine = (step: Step) => step.key.startsWith("voice");

const verb = (step: Step) => (isLine(step) ? "Read" : step.kind === "llm" ? "Write" : "Make");

/** Whether a take, or the posting texts, can be made again: finished or failed, and not in a canceled run (a retry
 * brings that back first). */
export const canRedo = (run: Run, step: Step) =>
  (step.kind === "generate" || step.key === "post") && run.status !== "canceled" && ["succeeded", "failed"].includes(step.status)
  && step.assets[0]?.kind !== "subtitle";

/** Makes one take of a run again, with the same words or others, or goes back to the one before it. */
export function Redo({ run, step }: { run: Run; step: Step }) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<string | null>(null); // kept when a stray click closes the dialog
  return (
    <>
      <Button type="button" size="sm" tone="ghost" className="shrink-0 whitespace-nowrap"
              aria-label={`${verb(step)} ${step.label} again`} onClick={() => setOpen(true)}>
        {verb(step)} again
      </Button>
      <Dialog open={open} onClose={() => setOpen(false)} title={`${verb(step)} ${step.label} again`}>
        <RedoForm run={run} step={step} draft={draft} setDraft={setDraft} close={() => setOpen(false)} />
      </Dialog>
    </>
  );
}

function RedoForm({ run, step, draft, setDraft, close }: {
  run: Run; step: Step; draft: string | null; setDraft: (words: string | null) => void; close: () => void;
}) {
  const words = draft ?? step.prompt ?? "";
  const redo = useRedoStep();
  const id = useId();
  const body = { prompt: step.prompt ? words.trim() : null, earlier: false };
  const { quote, makes } = useRedoQuote(run, step, body.prompt === "" ? null : body);
  const back = { prompt: null, earlier: true };
  const { quote: backQuote } = useRedoQuote(run, step, step.earlier ? back : null);
  const send = (b: typeof body) => redo.mutate({ id: run.id, key: step.key, ...b }, {
    onSuccess: () => { setDraft(null); close(); } });

  const also = makes.filter((k) => k !== step.key).map((k) => run.steps.find((s) => s.key === k)?.label ?? k);
  const line = isLine(step);
  const shot = step.key.slice(step.key.indexOf("["));
  const asked = !line && run.steps.some((s) => s.key === "pictures" && s.depends_on.includes(step.key));
  const notes = [
    also.length > 0 && `${AND.format(also)} ${also.length === 1 ? "is made from it, so it’s" : "are made from it, so they’re"} made again too.`,
    asked && "You’ll see it before its clip is made.",
    line && !also.length && run.steps.some((s) => s.key === `clip${shot}`)
      && "Its clip stays, slowed or cut to the new reading.",
    step.status === "succeeded" && "If that doesn’t work out, what you have stays.",
  ].filter(Boolean);
  return (
    <div className="flex flex-col gap-4">
      {step.prompt && (
        <Field label={line ? "What’s said" : "What it’s made from"} htmlFor={id}>
          <textarea
            id={id}
            value={words}
            onChange={(e) => setDraft(e.target.value)}
            rows={Math.min(10, Math.max(3, Math.ceil(words.length / 48)))}
            className="resize-y rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 py-2 text-sm leading-relaxed text-chalk outline-none focus:border-tungsten/60"
          />
        </Field>
      )}
      <div className="flex flex-col gap-1 text-xs leading-relaxed" aria-live="polite">
        <p className="tabular text-chalk">{body.prompt === "" ? "Write what it should be." : quoteText(quote, ["take", "takes"])}</p>
        {notes.length > 0 && <p>{notes.join(" ")}</p>}
      </div>
      <div className="flex justify-end gap-2">
        <Button type="button" tone="ghost" onClick={close}>Cancel</Button>
        <Button type="button" tone="primary" onClick={() => send(body)}
                disabled={redo.isPending || body.prompt === "" || Boolean(quote.error)}>
          {verb(step)} again{quotePrice(quote) && ` · ${quotePrice(quote)}`}
        </Button>
      </div>
      {step.earlier && step.status === "succeeded" && (
        <div className="flex flex-wrap items-center gap-3 border-t border-line-soft pt-4">
          <StepAsset asset={step.earlier} />
          <div className="flex flex-col items-start gap-2 text-xs">
            <p>The one before this.</p>
            <Button type="button" size="sm" onClick={() => send(back)} disabled={redo.isPending || Boolean(backQuote.error)}>
              Go back to it{quotePrice(backQuote) && ` · ${quotePrice(backQuote)}`}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
