"use client";

import { useQuery } from "@tanstack/react-query";
import { Box, Check, Circle, LoaderCircle, Minus, X } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { api, ApiError, type Asset, ASSET_KIND, mediaUrl, pictureOf, unwrap } from "@/lib/api";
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
import { ScriptReview, WrittenParts } from "@/components/faceless/ScriptReview";
import { CheckAgain } from "@/components/takes/CheckAgain";
import { Button, LoadFailed } from "@/components/ui/controls";
import { PicturesReview } from "./PicturesReview";
import { asQuote, type Quote, quotePrice, quoteText } from "./RunQuote";
import { statusTone, WHEN } from "./Runs";
import { OpensFullSize } from "@/components/ui/PictureViewer";

const OUTPUT_TEXT: Record<string, string> = {
  sequence: "The joined cut.",
  compare: "The take you kept.",
  keyframe: "The animated shot; its opening frame is in the library too.",
  object_swap: "The take you kept. The other takes and the tracked mask are in the library too.",
  faceless: "The finished episode. The clean master, the captions file and the thumbnail are in the library too.",
  character_figure: "The 3D figure, with its skeleton when it could be rigged.",
};

const KIND_TEXT: Record<string, string> = {
  generate: "Generation",
  local: "Local step",
  llm: "Claude",
  checkpoint: "Your call",
};

export function RunDetail({ id }: { id: string }) {
  const { data: run, isLoading, error, refetch } = useRun(id);
  if (isLoading) return null;
  if (!run && !(error instanceof ApiError && error.status === 404)) {
    return <div className="p-6"><LoadFailed what="this run" error={error} retry={refetch} /></div>;
  }
  if (!run) return <div className="p-6 text-sm text-muted">This run doesn&rsquo;t exist or was removed.</div>;
  // what waits for an answer comes first, above the steps it asks about: the question about most of them on top (the
  // pictures, then the thumbnail pick, which holds nothing up)
  const asking = run.steps.filter((s) => s.kind === "checkpoint" && s.status === "waiting")
    .sort((a, b) => b.depends_on.length - a.depends_on.length);
  return (
    <div className="grid h-full grid-cols-1 lg:grid-cols-[1fr_380px]">
      <div className="min-h-0 overflow-y-auto p-6 scrollbar-quiet">
        <RunHeader run={run} />
        <Output run={run} />
        <ol className="mt-8 flex max-w-3xl flex-col gap-2">
          {[...asking, ...run.steps.filter((s) => !asking.includes(s))].map((s) => (
            <StepRow key={s.key} run={run} step={s} />
          ))}
        </ol>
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

const plays = (asset: Asset) => asset.kind === "video" || asset.kind === "mask_video";

function Media({ asset, className }: { asset: Asset; className?: string }) {
  return plays(asset) ? (
    <video
      src={mediaUrl(asset.proxy_url ?? asset.url)}
      poster={mediaUrl(asset.poster_url)}
      aria-label={asset.title ?? undefined}
      controls
      playsInline
      preload={asset.poster_url ? "none" : undefined} // a run can list dozens of clips
      className={cn("bg-black", className)}
    />
  ) : asset.kind === "audio" ? (
    <audio src={mediaUrl(asset.url)} controls className={cn("w-full", className)} />
  ) : (
    <OpensFullSize src={mediaUrl(asset.url)!} title={asset.title ?? "Picture"} className="w-full">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={mediaUrl(asset.url)} alt="" className={className} />
    </OpensFullSize>
  );
}

/** A step's result, small: a player for a clip or sound, a picture where there is one, else its name. */
function StepAsset({ asset }: { asset: Asset }) {
  if (plays(asset)) return <Media asset={asset} className="h-36 min-w-44 max-w-full rounded-[var(--radius-frame)]" />;
  const picture = pictureOf(asset);
  if (picture) {
    const still = asset.kind === "image" || asset.kind === "mask";
    const img = (
      // eslint-disable-next-line @next/next/no-img-element
      <img src={picture} alt={still ? "" : asset.title ?? ""} className="size-full object-cover" />
    );
    return (
      <span className="h-16 w-28 overflow-hidden rounded-[var(--radius-frame)] bg-bay">
        {still ? <OpensFullSize src={mediaUrl(asset.url)!} title={asset.title ?? "Picture"} className="size-full">{img}</OpensFullSize> : img}
      </span>
    );
  }
  if (asset.kind === "audio") {
    return <audio src={mediaUrl(asset.url)} controls aria-label={asset.title ?? "Sound"} className="h-10 w-64" />;
  }
  return (
    <span className="flex h-16 w-28 items-center justify-center rounded-[var(--radius-frame)] bg-bay px-2 text-center text-2xs text-muted">
      {asset.title ?? ASSET_KIND[asset.kind] ?? asset.kind}
    </span>
  );
}

function Output({ run }: { run: Run }) {
  const out = run.output_asset;
  if (!out) return null;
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
        <Media asset={out} className="w-full rounded-[var(--radius-frame)]" />
      )}
      <p className="mt-2 text-xs text-muted">
        {OUTPUT_TEXT[run.recipe] ?? "The result."}{" "}
        {model && (
          <>
            <Link href="/jutsu3d" className="text-chalk underline">Open 3D blocking</Link>, then in a scene Add a model,
            Your models, to place it.{" "}
          </>
        )}
        <Link href="/library" className="text-chalk underline">
          Open the library
        </Link>{" "}
        to download or reuse it.
      </p>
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
  // a question about what this step wrote is waiting (an episode's opens in its own editor)
  const asked = run.recipe !== "faceless" && run.steps.some(
    (s) => s.kind === "checkpoint" && s.status === "waiting" && s.depends_on.includes(step.key));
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
      {step.error && <p className="mt-2 pl-6 text-xs leading-relaxed text-fault">{step.error}</p>}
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
      {step.assets.length > 0 && (
        <div className="mt-3 flex flex-wrap items-center gap-2 pl-6">
          {step.assets.slice(0, 4).map((a) => (
            <StepAsset key={a.id} asset={a} />
          ))}
        </div>
      )}
      {step.kind === "llm" && step.status === "succeeded" && <WrittenParts step={step} open={asked} />}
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
