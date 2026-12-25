"use client";

import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ApiError, type Asset } from "@/lib/api";
import { usd } from "@/lib/cn";
import { draftOf, untilDay } from "@/lib/drafts";
import { refreshPrices, useCreateGeneration, useRegistry } from "@/lib/queries";
import { quotePrice, useTakeQuote } from "@/components/runs/RunQuote";
import { Button } from "@/components/ui/controls";

/** Makes a draft in full: the same clip, by the model that made it. Nothing for a file that isn't a draft. */
export function FinishDraft({ asset }: { asset: Asset }) {
  const { data: registry } = useRegistry();
  const qc = useQueryClient();
  const create = useCreateGeneration();
  const draft = draftOf(asset);
  const model = registry?.models.find((m) => m.id === (asset.metadata as { model_id?: string }).model_id);
  const mode = model?.modes.find((m) => m.ops.includes("finish"));
  const request = draft && model && mode
    ? { model_id: model.id, mode: mode.id, prompt: "", params: {}, media: [{ role: "draft", asset_id: asset.id }] } : null;
  const quote = useTakeQuote(request);
  if (!draft || !request) return null;

  const finish = () => create.mutate({ ...request, confirm_cost_usd: quote.charged }, {
    onSuccess: () => {
      toast.success("Finishing the draft. The clip goes to your library.");
      refreshPrices(qc); // a draft is finished once: the server says so now
    },
    onError: (e) => {
      refreshPrices(qc);
      toast.error(e instanceof ApiError && e.status === 409
        ? `The price changed to about ${usd((e.body as { estimate_usd: number }).estimate_usd)}. Check it and press again.`
        : e instanceof Error ? e.message : "Couldn’t finish the draft");
    },
  });

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      {!quote.error && (
        <Button size="sm" onClick={finish} disabled={create.isPending || quote.charged === null}>
          Finish the draft{quotePrice(quote) && ` · ${quotePrice(quote)}`}
        </Button>
      )}
      <p className="text-2xs text-faint first-letter:uppercase">
        {quote.error ?? `The same clip at full size. The draft is kept until ${untilDay(draft.until)}.`}
      </p>
    </div>
  );
}
