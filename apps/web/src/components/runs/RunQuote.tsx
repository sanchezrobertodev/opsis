"use client";

import type { Schemas } from "@opsis/api-client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { api, ApiError, type ModelSummary, noRouteReason, unwrap } from "@/lib/api";
import { usd } from "@/lib/cn";
import { useDebounced } from "@/lib/hooks";
import { refreshPrices, useRegistry } from "@/lib/queries";
import { type RedoBody, type Run, type RunCreate, type Step, useEstimateRun, useStartRun } from "@/lib/runs";
import { Field, Select } from "@/components/ui/controls";

export type Quote = {
  usd: number | null;
  claude: number | null;
  charged: number | null;
  count: number | null;
  mock: boolean;
  error: string | null;
};

/** An estimate as a quote: `d` is its answer while it's the one for what's on screen. */
export function asQuote(d: Schemas["RunEstimateOut"] | undefined, mock: boolean, error: unknown): Quote {
  return {
    usd: d ? ((mock ? d.live_estimate_usd : d.estimate_usd) ?? null) : null,
    claude: d ? (mock ? d.claude_live_usd : d.claude_usd) : null,
    charged: d?.estimate_usd ?? null,
    count: d?.generations ?? null,
    mock,
    error: error instanceof Error ? error.message : null,
  };
}

/** What a run goes on to make, and pay, once this waiting question is answered. */
export function useAnswerQuote(run: Run, step: Step, enabled = true): Quote {
  const mock = useRegistry().data?.provider_mode === "mock";
  const about = run.steps.filter((s) => step.depends_on.includes(s.key)).map((s) => s.finished_at);
  const est = useQuery({
    queryKey: ["run-answer-estimate", run.id, step.key, step.started_at, about], // asked again, it's about something new
    queryFn: () => unwrap(api.GET("/pipelines/{run_id}/checkpoints/{key}/estimate", {
      params: { path: { run_id: run.id, key: step.key } } })),
    enabled,
    retry: false,
  });
  return asQuote(est.data, mock, est.error);
}

/** What a change to a run makes again and costs, and the keys of those steps; null asks nothing. */
function useChangeQuote<B>(run: Run, what: string, body: B | null, ask: (body: B) => Promise<Schemas["RunEstimateOut"]>) {
  const mock = useRegistry().data?.provider_mode === "mock";
  const asked = useDebounced(body, 250);
  const est = useQuery({
    queryKey: ["run-change-estimate", run.id, what, run.status, run.steps_done, asked],
    queryFn: () => ask(asked!),
    enabled: asked !== null,
    retry: false,
  });
  const current = body !== null && sameRequest(asked, body);
  const d = current ? est.data : undefined;
  return { quote: asQuote(d, mock, current && est.error), makes: Object.keys(d?.by_key ?? {}) };
}

export function useRedoQuote(run: Run, step: Step, body: RedoBody | null) {
  return useChangeQuote(run, step.key, body, (b) => unwrap(api.POST("/pipelines/{run_id}/steps/{key}/redo/estimate", {
    params: { path: { run_id: run.id, key: step.key } }, body: b })));
}

export function useReviseQuote(run: Run, input: Record<string, unknown> | null) {
  return useChangeQuote(run, "", input, (b) => unwrap(api.POST("/pipelines/{run_id}/revise/estimate", {
    params: { path: { run_id: run.id } }, body: { input: b } })));
}

/** What a run will make and cost before it starts: the price where it would run now (a free route is free), or in
 * mock mode what it would cost live, and how many generations it makes; `claude` is the part of `usd` that is
 * Claude's writing. Start it with `confirm_cost_usd: charged`: the button showed the price, so pressing it confirms
 * the spend. */
export function useRunQuote(body: RunCreate | null): Quote {
  const mock = useRegistry().data?.provider_mode === "mock";
  const asked = useDebounced(body, 250);
  const estimate = useEstimateRun(asked);
  // only the answer for what's on screen now: not while a change waits to be asked or the old answer stands in
  const current = body !== null && sameRequest(asked, body) && !estimate.isPlaceholderData;
  return asQuote(current ? estimate.data : undefined, mock, current && estimate.error);
}

/** What one take of a generation request costs where it would run now (mock mode: what it would cost live), as a
 * run's quote: a preset's take, or a character placed somewhere. */
export function useTakeQuote(req: Schemas["PresetRenderOut"] | null): Quote {
  const est = useQuery({
    queryKey: ["estimate", req],
    queryFn: () => unwrap(api.POST("/registry/estimate", {
      body: { ...req!, direction: req!.direction ?? null, route_policy: "cheapest_healthy" } })),
    enabled: Boolean(req),
    retry: false,
  });
  const d = req ? est.data : undefined;
  const chosen = d?.candidates.find((c) => c.route_id === d.chosen_route_id);
  const noRoute = d && !chosen ? noRouteReason(d.candidates) : null;
  const error = !req ? null : est.error instanceof Error ? est.error.message : noRoute;
  const mock = chosen?.is_mock ?? false;
  return { usd: chosen ? ((mock ? d?.live_reference?.estimate_usd : d?.estimate_usd) ?? null) : null,
           claude: null, charged: d?.estimate_usd ?? null, count: chosen ? 1 : null, mock, error };
}

/** Whether two requests are the same, field for field (they're rebuilt on every render). */
export const sameRequest = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** "8 pictures, about $1.20" (", $0.10 of it Claude's writing" when a run has some); `noun` is [one, many]. With
 * generation on mock and Claude live, what Claude charges now is said apart from what the rest would cost. */
export function quoteText(q: Quote, noun: [string, string]): string {
  if (q.error) return q.error;
  if (q.count == null || q.usd == null) return "Working out the cost…";
  if (!q.count && q.usd) return `Claude’s writing, about ${usd(q.usd)}${q.mock && !q.charged ? " when live" : ""}`;
  const what = `${q.count} ${q.count === 1 ? noun[0] : noun[1]}`;
  if (!q.usd) return `${what}, free on this route`;
  const writing = q.mock && q.charged ? `; Claude’s writing (${usd(q.charged)}) is billed now`
    : q.claude ? `, ${usd(q.claude)} of it Claude’s writing` : "";
  return `${what}, about ${usd(q.usd)}${q.mock ? " when live" : ""}${writing}`;
}

/** The price for a button's label: "$1.20", "free", or "" until it's known. */
export function quotePrice(q: Quote): string {
  if (q.usd == null || q.error) return "";
  return q.usd ? usd(q.usd) : "free";
}

/** The model a button makes things with: the recommended one first and marked, and what picking another gives up. */
export function ModelSelect({ id, label = "Model", models, recommended, value, onChange, tradeoff }: {
  id: string;
  label?: string;
  models: ModelSummary[];
  recommended: string;
  value: string;
  onChange: (id: string) => void;
  tradeoff?: string;
}) {
  const options = models
    .map((m) => ({ value: m.id, label: m.id === recommended ? `${m.name} (recommended)` : m.name }))
    .sort((a, b) => Number(b.value === recommended) - Number(a.value === recommended));
  return (
    <Field label={label} htmlFor={id} hint={value !== recommended ? tradeoff : undefined}>
      <Select id={id} value={value} onChange={onChange} options={options} />
    </Field>
  );
}

/** Starts a run whose price the button showed, so pressing it confirms that spend, then opens the run, or gives it to
 * `then`. */
export function useStartQuoted(started: string, then?: (run: Run) => void) {
  const router = useRouter();
  const qc = useQueryClient();
  const start = useStartRun();
  async function go(body: RunCreate, quote: Quote) {
    try {
      const run = await start.mutateAsync({ ...body, confirm_cost_usd: quote.charged });
      toast.success(started);
      if (then) then(run);
      else router.push(`/runs/${run.id}`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        const now = (err.body as { estimate_usd: number }).estimate_usd;
        toast.error(`The price changed to about ${usd(now)}. Check it and press again.`);
        // ask again, so the button shows (and the next press confirms) the new price instead of the old one
        refreshPrices(qc);
        return;
      }
      toast.error(err instanceof Error ? err.message : "Couldn't start it");
    }
  }
  return { go, pending: start.isPending };
}
