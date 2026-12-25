"use client";

import { useQuery } from "@tanstack/react-query";
import { Box, Check, Circle, LoaderCircle, Minus, X } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { api, ApiError, type Asset, mediaUrl, unwrap } from "@/lib/api";
import { cn, usd } from "@/lib/cn";
import { useRegistry, useResolveUnknown } from "@/lib/queries";
import {
  RUN_STATUS_TEXT,
  type Run,
  type Step,
  useAnswerCheckpoint,
  useCancelRun,
  useRetryRun,
  useRun,
} from "@/lib/runs";
import { Research } from "@/components/faceless/Research";
import { ScriptReview, WrittenParts } from "@/components/faceless/ScriptReview";
import { CheckAgain } from "@/components/takes/CheckAgain";
import { Button, LoadFailed } from "@/components/ui/controls";
import { Viewers } from "@/components/youtube/Viewers";
import { ChangeVideo } from "./ChangeVideo";
import { Files, Posting } from "./Finished";
import { PicturesReview } from "./PicturesReview";
import { canRedo, Redo } from "./Redo";
import { asQuote, type Quote, quotePrice, quoteText } from "./RunQuote";
import { statusTone, WHEN } from "./Runs";
import { Media, plays, StepAsset } from "./StepAsset";

const OUTPUT_TEXT: Record<string, string> = {
  sequence: "The joined cut.",
  compare: "The take you kept.",
  keyframe: "The animated shot; its opening frame is in the library too.",
  object_swap: "The take you kept. The other takes and the tracked mask are in the library too.",
  character_figure: "The 3D figure, with its skeleton when it could be rigged.",
};

const KIND_TEXT: Record<string, string> = {
  generate: "Generation",
  local: "Local step",
  llm: "Claude",
  checkpoint: "Your call",
};

/** What a run waits for an answer to, the question about most of its steps on top (the pictures, then the thumbnail
 * pick, which holds nothing up). */
const questions = (run: Run) => run.steps.filter((s) => s.kind === "checkpoint" && s.status === "waiting")
  .sort((a, b) => b.depends_on.length - a.depends_on.length);

/** Those questions on their own, to answer where the run was started. */
export function RunAsks({ id }: { id: string }) {
  const { data: run } = useRun(id);
  return run && <ol className="mt-2 flex flex-col gap-2">{questions(run).map((s) => <StepRow key={s.key} run={run} step={s} />)}</ol>;
}

export function RunDetail({ id }: { id: string }) {
  const { data: run, isLoading, error, refetch } = useRun(id);
  if (isLoading) return null;
  if (!run && !(error instanceof ApiError && error.status === 404)) {
    return <div className="p-6"><LoadFailed what="this run" error={error} retry={refetch} /></div>;
  }
  if (!run) return <div className="p-6 text-sm text-muted">This run doesn&rsquo;t exist or was removed.</div>;
  const asking = questions(run); // first, above the steps they ask about
  const list = (steps: Step[], className: string) => steps.length > 0 && (
    <ol className={cn("flex max-w-3xl flex-col gap-2", className)}>
      {steps.map((s) => <StepRow key={s.key} run={run} step={s} />)}
    </ol>
  );
  return (
    <div className="grid h-full grid-cols-1 max-lg:overflow-y-auto lg:grid-cols-[1fr_380px]">
      <div className="p-6 scrollbar-quiet lg:min-h-0 lg:overflow-y-auto">
        <RunHeader run={run} />
        <Output run={run} />
        {list(asking, "mt-4")}
        {run.output_asset?.kind === "video" && <Viewers run={run} video={run.output_asset} />}
        <Posting run={run} />
        <ChangeVideo run={run} />
        {list(run.steps.filter((s) => !asking.includes(s)), asking.length > 0 && !run.output_asset ? "mt-2" : "mt-8")}
      </div>
      <aside className="border-t border-line-soft p-5 text-xs lg:border-t-0 lg:border-l">
        <dl className="tabular grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
          <dt className="text-faint">Recipe</dt>
          <dd>{run.recipe_name}</dd>
          <dt className="text-faint">Started</dt>
          <dd>{WHEN.format(new Date(run.created_at))}</dd>
          {run.finished_at && (
            <>
              <dt className="text-faint">Finished</dt>
              <dd>{WHEN.format(new Date(run.finished_at))}</dd>
            </>
          )}
          <dt className="text-faint">Spent</dt>
          <dd>{usd(run.spent_usd, { free: "Nothing (free routes)" })}</dd>
          <dt className="text-faint">Estimate</dt>
          <dd>{usd(run.estimate_usd, { free: "Free" })}</dd>
          <dt className="text-faint">Run cap</dt>
          <dd>{usd(run.cap_usd)}</dd>
        </dl>
        <p className="mt-4 leading-relaxed text-faint">
          Every take in this run is also in your library and in Create, where you can retry or animate it further.
        </p>
      </aside>
    </div>
  );
}

const AND = new Intl.ListFormat("en", { type: "conjunction" });

/** What "Retry what failed" makes again and costs (mock mode: what it would cost live), as a run's quote. */
function useRetryQuote(run: Run): { quote: Quote; models: string[]; cap: number | null } {
  const mock = useRegistry().data?.provider_mode === "mock";
  const retryable = run.status === "failed" || run.status === "canceled";
  const est = useQuery({
    queryKey: ["run-retry-estimate", run.id, run.finished_at], // a new failure is a new set of steps
    queryFn: () => unwrap(api.GET("/pipelines/{run_id}/retry/estimate", { params: { path: { run_id: run.id } } })),
    enabled: retryable,
    retry: false,
  });
  const d = retryable ? est.data : undefined;
  return {
    quote: { ...asQuote(d, mock, retryable && est.error), claude: null },
    models: d?.models ?? [],
    cap: d?.cap_usd ?? null,
  };
}

function RunHeader({ run }: { run: Run }) {
  const cancel = useCancelRun();
  const retry = useRetryRun();
  const redo = useRetryQuote(run);
  const active = run.status === "running" || run.status === "waiting";
  return (
    <div className="mb-6 flex max-w-3xl flex-wrap items-start gap-4">
      <div className="min-w-0 flex-1">
        <h2 className="type-title text-xl">{run.title}</h2>
        <p className={cn("mt-1 text-sm", statusTone(run.status))}>
          {RUN_STATUS_TEXT[run.status] ?? run.status}
          <span className="tabular text-faint">
            , {run.steps_done} of {run.steps_total} steps
          </span>
        </p>
        {run.error && <p className="mt-2 text-sm leading-relaxed text-fault">{run.error}</p>}
        {(run.status === "failed" || run.status === "canceled") && (
          <p className="mt-2 text-xs leading-relaxed text-muted">
            {redo.quote.error ? `Couldn't price the retry: ${redo.quote.error}`
              : redo.quote.count == null ? "Working out the cost…"
              : redo.quote.count === 0 ? "Retrying makes no new takes."
              : `Retrying makes ${quoteText(redo.quote, ["take", "takes"])}, on ${AND.format(redo.models)}.`}
            {redo.cap != null && ` Later steps stay within the run's ${usd(redo.cap)} cap.`}
          </p>
        )}
      </div>
      {active && (
        <Button size="sm" tone="danger" onClick={() => cancel.mutate(run.id)} disabled={cancel.isPending}>
          Cancel run
        </Button>
      )}
      {(run.status === "failed" || run.status === "canceled") && (
        <Button
          size="sm"
          tone="primary"
          onClick={() => retry.mutate(run.id, { onSuccess: () => toast("Retrying the steps that didn't finish") })}
          disabled={retry.isPending}
        >
          Retry what failed{quotePrice(redo.quote) && ` · ${quotePrice(redo.quote)}`}
        </Button>
      )}
    </div>
  );
}

function Output({ run }: { run: Run }) {
  const out = run.output_asset;
  if (!out) return null;
  // a tall video shows whole, with its downloads in sight
  const fits = out.width && out.height ? { maxWidth: `${Math.round((75 * out.width) / out.height)}dvh` } : undefined;
  // a GLB (a character's 3D figure): its library picture once one is drawn, and where to use it
  const model = out.kind === "model3d";
  return (
    <section className="max-w-3xl">
      {model ? (
        <span className="grid aspect-video w-full max-w-sm place-items-center overflow-hidden rounded-[var(--radius-frame)] bg-bay">
          {out.thumb_url
            // eslint-disable-next-line @next/next/no-img-element
            ? <img src={mediaUrl(out.thumb_url)} alt="" className="size-full object-cover" />
            : <Box className="size-8 text-faint" aria-hidden />}
        </span>
      ) : (
        <>
          <div style={fits}><Media asset={out} className="w-full rounded-[var(--radius-frame)]" /></div>
          <Files run={run} asset={out} />
        </>
      )}
      <p className="mt-2 text-xs text-muted">
        {OUTPUT_TEXT[run.recipe] ?? "The result."}{" "}
        {model && (
          <>
            <Link href="/jutsu3d" className="text-chalk underline">Open 3D blocking</Link>, then in a scene Add a model,
            Your models, to place it.{" "}
          </>
        )}
        <Link href={`/library?asset=${out.id}`} className="text-chalk underline">See it in the library</Link>
      </p>
      {!run.output_current && (
        <p className="mt-1 text-xs text-tungsten">
          This is how it was before the change. {run.status === "failed" ? "The new version didn’t work out."
            : run.status === "canceled" ? "The new version was stopped." : "The new version takes its place once it’s done."}
        </p>
      )}
    </section>
  );
}

function StatusIcon({ step }: { step: Step }) {
  const cls = "size-3.5 shrink-0";
  switch (step.status) {
    case "succeeded":
      return <Check className={cn(cls, "text-done")} aria-hidden />;
    case "failed":
      return <X className={cn(cls, "text-fault")} aria-hidden />;
    case "running":
      return <LoaderCircle className={cn(cls, "animate-spin text-tungsten")} aria-hidden />;
    case "waiting":
      return <Circle className={cn(cls, "fill-tungsten text-tungsten")} aria-hidden />;
    case "canceled":
      return <Minus className={cn(cls, "text-faint")} aria-hidden />;
    default:
      return <Circle className={cn(cls, "text-line")} aria-hidden />;
  }
}

function StepRow({ run, step }: { run: Run; step: Step }) {
  const answer = useAnswerCheckpoint();
  const resolve = useResolveUnknown();
  const running = step.status === "running" && step.kind === "generate";
  // unknown while it runs, or stopped (the run canceled) while its send may have gone through
  const held = (running && step.generation_status === "unknown") || step.held;
  // a question about what this step wrote is waiting
  const asked = run.steps.some((s) => s.kind === "checkpoint" && s.status === "waiting" && s.depends_on.includes(step.key));
  return (
    <li className="rounded-[var(--radius-panel)] bg-panel p-3">
      <div className="flex items-center gap-3">
        <StatusIcon step={step} />
        <span className="flex-1 text-sm text-chalk">{step.label}</span>
        <span className="text-2xs text-faint">
          {KIND_TEXT[step.kind] ?? step.kind}
          {running && step.progress != null && step.progress > 0 && `, ${Math.round(step.progress * 100)}%`}
          {running && step.generation_status === "queued" && ", waiting for a worker"}
          {held && ", held"}
        </span>
      </div>
      {step.error && ( // a finished step's says that a new take failed, so the one before it stayed
        <p className={cn("mt-2 pl-6 text-xs leading-relaxed", step.status === "succeeded" ? "text-tungsten" : "text-fault")}>
          {step.error}
        </p>
      )}
      {held && step.generation_id && (
        <div className="mt-2 flex flex-wrap items-center gap-3 pl-6">
          <p className="flex-1 text-xs leading-relaxed text-muted">
            {step.held ? (
              <>
                It was stopped while it was being sent, and the provider may have taken it, so its money is held. Check
                the provider&rsquo;s dashboard, then mark it checked to release it.
              </>
            ) : (
              <>
                The provider hasn&rsquo;t confirmed this take stopped (its answer couldn&rsquo;t be read, or it ran out
                of time), so it&rsquo;s held rather than tried again: a second try could be paid twice. Check again to
                fetch a finished result; if the provider shows it failed or stopped, mark it failed and the run goes on
                without it.
              </>
            )}
          </p>
          {!step.held && <CheckAgain id={step.generation_id} />}
          <Button type="button" size="sm" disabled={resolve.isPending}
                  onClick={() => resolve.mutate(step.generation_id!, {
                    onError: (e) => toast.error(e instanceof Error ? e.message : "Couldn't mark it failed") })}>
            {step.held ? "Mark checked" : "Mark failed"}
          </Button>
        </div>
      )}
      {(step.assets.length > 0 || canRedo(run, step)) && (
        <div className="mt-3 flex flex-wrap items-center gap-2 pl-6">
          {step.assets.slice(0, 4).map((a) => (
            <StepAsset key={a.id} asset={a} />
          ))}
          {canRedo(run, step) && <Redo run={run} step={step} />}
        </div>
      )}
      {step.kind === "llm" && step.status === "succeeded" && (
        step.key === "research" ? <Research step={step} open={asked} />
          : <WrittenParts step={step} open={asked && run.recipe !== "faceless"} /> // an episode's opens in its own editor
      )}
      {step.kind === "checkpoint" && step.status === "waiting" && !(step.options ?? []).some((o) => o.asset) && (
        run.recipe === "faceless" && (step.key === "review" || step.key === "length") ? (
          <ScriptReview run={run} step={step} />
        ) : step.key === "pictures" ? (
          <PicturesReview run={run} step={step} />
        ) : (
          <div className="mt-3 flex gap-2 pl-6">
            {(step.options ?? []).map((o) => (
              <Button key={String(o.value)} size="sm" tone="primary" disabled={answer.isPending}
                      onClick={() => answer.mutate({ id: run.id, key: step.key, choice: String(o.value) })}>
                {String(o.label)}
              </Button>
            ))}
          </div>
        )
      )}
      {step.kind === "checkpoint" && step.status === "waiting" && (step.options ?? []).some((o) => o.asset) && (
        <div className="mt-3 pl-6">
          <p className="mb-2 text-xs text-muted">Which one do you want to keep? It gets a star in your library.</p>
          {/* a clip needs room for its controls; pictures open full size */}
          <ul className={cn("grid gap-3", (step.options ?? []).some((o) => o.asset && plays(o.asset as Asset))
            ? "grid-cols-[repeat(auto-fill,minmax(200px,1fr))]" : "grid-cols-[repeat(auto-fill,minmax(132px,1fr))]")}>
            {(step.options ?? []).map((o) => {
              const asset = o.asset as Asset | null | undefined;
              return (
                <li key={String(o.value)} className="flex flex-col gap-2">
                  {/* each at its own shape, uncropped: square or tall pictures as much as wide clips */}
                  {asset && <Media asset={asset} className="w-full rounded-[var(--radius-frame)]" />}
                  <Button
                    size="sm"
                    className="mt-auto"
                    onClick={() => answer.mutate({ id: run.id, key: step.key, choice: String(o.value) })}
                    disabled={answer.isPending}
                  >
                    Keep {String(o.label)}
                  </Button>
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </li>
  );
}
