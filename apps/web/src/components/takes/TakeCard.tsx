"use client";

import { Clock3, Coins, Download, FolderOpen, Forward, ImageUp, RotateCcw, Star, StepForward, Trash2, UserRoundPlus, X } from "lucide-react";
import { memo, useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError, type Asset, downloadUrl, type Generation, isActive, mediaUrl, viaOf } from "@/lib/api";
import { cn, seconds, timecode, usd } from "@/lib/cn";
import { fillDraft } from "@/lib/draft";
import { retryMedia } from "@/lib/mentions";
import {
  useCancelGeneration,
  useContinueFromLastFrame,
  useCreateGeneration,
  useDeleteGeneration,
  useHealth,
  usePatchAsset,
  useRegistry,
  useResolveUnknown,
  useRevealAsset,
  useStartFrame,
} from "@/lib/queries";
import { EDIT_OPS, type StudioKind } from "@/lib/studioKinds";
import { LikenessChecks } from "@/components/characters/Likeness";
import { SaveAsElement } from "@/components/characters/SaveAsElement";
import { usable, UseIn } from "@/components/library/UseIn";
import { Button, Dialog } from "@/components/ui/controls";
import { SelectMark } from "@/components/ui/Selection";
import { CheckAgain } from "./CheckAgain";
import { FinishDraft } from "./FinishDraft";

const STATUS_TEXT: Record<string, string> = {
  queued: "Waiting for a worker",
  submitting: "Sending to the provider",
  in_progress: "Rendering",
  ingesting: "Saving to your library",
  blocked_budget: "Stopped by your spending limit",
  unknown: "Outcome unknown",
};

const MODEL_CHIP_TONES = [
  "border-sky-300/25 bg-sky-300/10 text-sky-200",
  "border-violet-300/25 bg-violet-300/10 text-violet-200",
  "border-teal-300/25 bg-teal-300/10 text-teal-200",
  "border-indigo-300/25 bg-indigo-300/10 text-indigo-200",
  "border-lime-300/25 bg-lime-300/10 text-lime-200",
];

/** Stable family colors, including models added to the registry later. */
function modelChipTone(family?: string) {
  if (!family) return "border-line bg-panel text-chalk";
  const hash = Array.from(family).reduce((value, char) => (value * 31 + char.charCodeAt(0)) >>> 0, 0);
  return MODEL_CHIP_TONES[hash % MODEL_CHIP_TONES.length];
}

function aspectOf(gen: Generation, asset?: Asset): string {
  if (asset?.width && asset.height) return `${asset.width} / ${asset.height}`;
  const ar = (gen.request.params as Record<string, unknown> | undefined)?.aspect_ratio;
  if (typeof ar === "string" && ar.includes(":")) return ar.replace(":", " / ");
  return "16 / 9";
}

/** Current time, refreshed every second while `active`; keeps render pure (no Date.now() in render). */
function useNow(active: boolean) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [active]);
  return now;
}

/** One take. Memoized: progress arrives every second or so and is about one card, not every card on the page. */
export const TakeCard = memo(function TakeCard({
  gen,
  studio,
  takeNumber,
  modelName,
  modelFamily,
  onOpen,
  selecting,
  selected = false,
  onToggle,
}: {
  gen: Generation;
  /** The studio it's shown in, whose form its prompt goes back into. */
  studio: StudioKind;
  takeNumber: number;
  modelName: string;
  modelFamily?: string;
  onOpen?: (asset: Asset) => void;
  /** picking takes to delete together: the whole card toggles it (a take still rendering can't be picked) */
  selecting?: boolean;
  selected?: boolean;
  onToggle?: (id: string) => void;
}) {
  const active = isActive(gen.status);
  const now = useNow(active);
  const assets = gen.assets ?? [];
  const prompt = String(gen.request.prompt ?? "");
  // the take's own picture, blurred under it as its light (a video's poster; none until it has one)
  const picture = assets[0] && (assets[0].kind === "image" ? assets[0].thumb_url ?? assets[0].url : assets[0].poster_url);

  return (
    <article
      className={cn(
        "glass relative flex flex-col gap-2.5 overflow-hidden rounded-2xl border border-line-soft p-2.5 pb-3",
        selected && "ring-2 ring-tungsten",
      )}
      aria-label={`Take ${takeNumber}, ${modelName}, ${gen.status.replace("_", " ")}`}
    >
      {selecting && (
        <button
          type="button"
          role="checkbox"
          aria-checked={selected}
          aria-label={`Select take ${takeNumber}`}
          title={active ? "Still rendering" : gen.held ? "Its money is held: mark it checked first" : undefined}
          disabled={active || gen.held}
          onClick={() => onToggle?.(gen.id)}
          className="absolute inset-0 z-10 flex items-start p-4 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-tungsten disabled:cursor-not-allowed"
        >
          {!active && !gen.held && <SelectMark selected={selected} />}
        </button>
      )}
      {gen.status === "succeeded" && assets.length > 0 ? (
        <div className={cn("lumen grid gap-1", assets.length > 1 && "grid-cols-2")}>
          {picture && <div aria-hidden className="lumen-glow" style={{ backgroundImage: `url("${mediaUrl(picture)}")` }} />}
          {assets.map((a) => (
            <Frame key={a.id} asset={a} aspect={aspectOf(gen, a)} onOpen={onOpen} />
          ))}
        </div>
      ) : active ? (
        <div className="lumen">
          <div aria-hidden className="lumen-glow lumen-glow-ring" />
          <Slate gen={gen} takeNumber={takeNumber} modelName={modelName} aspect={aspectOf(gen)} now={now} />
        </div>
      ) : (
        <Fault gen={gen} aspect={aspectOf(gen)} />
      )}
      <TakeFooter gen={gen} studio={studio} takeNumber={takeNumber} modelName={modelName} modelFamily={modelFamily} prompt={prompt} assets={assets} />
    </article>
  );
});

/** In-progress take, drawn as a clapperboard slate. */
function Slate({
  gen,
  takeNumber,
  modelName,
  aspect,
  now,
}: {
  gen: Generation;
  takeNumber: number;
  modelName: string;
  aspect: string;
  now: number;
}) {
  const cancel = useCancelGeneration();
  const resolve = useResolveUnknown();
  const pct = Math.round((gen.progress ?? 0) * 100);
  const routing = gen.routing as { chosen?: string; candidates?: { route_id: string; eta_seconds?: number | null; provider_kind?: string | null }[] };
  const chosen = routing.candidates?.find((c) => c.route_id === routing.chosen);
  const local = chosen?.provider_kind === "local";
  const remaining =
    chosen?.eta_seconds && gen.started_at
      ? chosen.eta_seconds - (now - new Date(gen.started_at).getTime()) / 1000
      : null;
  const waiting = gen.status_reason === "provider_queue" || gen.status === "queued";
  const statusText =
    gen.status === "in_progress" && !waiting
      ? local
        ? `Working on this computer${
            !gen.progress_is_estimated && pct > 0
              ? `, ${pct}%`
              : remaining != null && remaining > 5
                ? `, about ${remainingText(remaining)} left`
                : ""
          }`
        : `${STATUS_TEXT.in_progress}${pct > 0 ? ` ${pct}%` : ""}`
      : gen.status_reason === "provider_concurrency"
        ? "Waiting for a free provider slot"
        : gen.status_reason === "route_resting"
          ? "Waiting for the provider to recover"
        : waiting && gen.status === "in_progress"
          ? local
            ? "Waiting for this computer"
            : "In the provider's queue"
          : (STATUS_TEXT[gen.status] ?? gen.status);

  return (
    <div
      className="relative flex flex-col justify-between overflow-hidden rounded-[var(--radius-frame)] bg-panel p-4"
      style={{ aspectRatio: aspect, minHeight: 180 }}
    >
      {gen.preview_url && (
        <>
          {/* the sampler's latest frame (local ComfyUI), dimmed so the slate stays readable */}
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={mediaUrl(gen.preview_url)} alt="" aria-hidden className="absolute inset-0 size-full object-cover" />
          <div aria-hidden className="absolute inset-0 bg-gradient-to-t from-panel via-panel/60 to-panel/30" />
        </>
      )}
      {/* clapper stripes */}
      <div aria-hidden className="absolute inset-x-0 top-0 h-2.5 bg-[repeating-linear-gradient(115deg,var(--color-chalk)_0_14px,var(--color-bay)_14px_28px)] opacity-80" />
      <div className="relative mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
        <span className="text-faint">Take</span>
        <span className="readout text-chalk">{String(takeNumber).padStart(2, "0")}</span>
        <span className="text-faint">Model</span>
        <span className="type-title truncate text-chalk">{modelName}</span>
        <span className="text-faint">Mode</span>
        <span className="truncate text-muted">{gen.mode}</span>
      </div>

      <div className="relative flex items-end justify-between gap-3">
        <div className="min-w-0">
          <p className="truncate text-xs text-muted" aria-live="polite">
            {statusText}
          </p>
          <p className="readout text-3xl leading-none tracking-tight text-chalk">{timecode(gen.created_at, now)}</p>
        </div>
        {gen.status === "unknown" ? (
          <div className="flex shrink-0 gap-2">
            <CheckAgain id={gen.id} />
            <button
              type="button"
              disabled={resolve.isPending}
              onClick={() => resolve.mutate(gen.id, { onError: (e) => toast.error(e instanceof Error ? e.message : "Couldn't mark it failed") })}
              className="rounded-[var(--radius-control)] bg-raised px-3 py-1.5 text-xs hover:bg-line"
              title="The provider may still be working on this. Check its dashboard first; marking it failed releases the reserved budget."
            >
              Mark failed
            </button>
          </div>
        ) : (
          gen.status !== "ingesting" && (
            <button
              type="button"
              onClick={() =>
                cancel.mutate(gen.id, { onError: (e) => toast.error(e instanceof Error ? e.message : "Cancel failed") })
              }
              aria-label="Cancel this take"
              className="grid size-8 shrink-0 place-items-center rounded-full bg-raised text-muted hover:text-chalk"
            >
              <X className="size-4" aria-hidden />
            </button>
          )
        )}
      </div>

      <div aria-hidden className="absolute inset-x-0 bottom-0 h-0.5 bg-line-soft">
        <div
          className={cn("h-full bg-tungsten transition-[width] duration-700", waiting && "animate-pulse")}
          style={{ width: `${Math.max(waiting ? 4 : pct, 2)}%` }}
        />
      </div>
    </div>
  );
}

function remainingText(seconds: number) {
  return seconds < 90 ? `${Math.max(5, Math.round(seconds / 5) * 5)} s` : `${Math.round(seconds / 60)} min`;
}

function Fault({ gen, aspect }: { gen: Generation; aspect: string }) {
  const canceled = gen.status === "canceled";
  const resolve = useResolveUnknown();
  return (
    <div
      className="flex flex-col justify-end gap-1 rounded-[var(--radius-frame)] border border-line-soft p-4"
      style={{ aspectRatio: aspect, minHeight: 140 }}
    >
      <p className={cn("text-sm", canceled ? "text-muted" : "text-fault")}>
        {canceled ? "Canceled" : gen.error_code === "moderation" ? "Blocked by the provider's content rules" : "Failed"}
      </p>
      {(!canceled || gen.held) && gen.error_message && (
        <p className="line-clamp-3 text-xs text-muted">{gen.error_message}</p>
      )}
      {gen.held && (
        <button
          type="button"
          disabled={resolve.isPending}
          onClick={() =>
            resolve.mutate(gen.id, { onError: (e) => toast.error(e instanceof Error ? e.message : "Couldn't mark it checked") })
          }
          className="mt-1 self-start rounded-[var(--radius-control)] bg-raised px-3 py-1.5 text-xs hover:bg-line"
          title="Its send may have reached the provider, so its money is held. Check the provider's dashboard first; this releases it."
        >
          Mark checked
        </button>
      )}
    </div>
  );
}

function Frame({ asset, aspect, onOpen }: { asset: Asset; aspect: string; onOpen?: (a: Asset) => void }) {
  const src = mediaUrl(asset.proxy_url ?? asset.url);
  if (asset.kind === "video") {
    return (
      <video
        src={src}
        poster={mediaUrl(asset.poster_url)}
        controls
        playsInline
        preload={asset.poster_url ? "none" : "metadata"} // the poster shows it; fetch the clip on play
        className="w-full rounded-[var(--radius-frame)] bg-black"
        style={{ aspectRatio: aspect }}
      />
    );
  }
  return (
    <button
      type="button"
      onClick={() => onOpen?.(asset)}
      className="block overflow-hidden rounded-[var(--radius-frame)] bg-raised"
      style={{ aspectRatio: aspect }}
    >
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        src={src}
        // a card is about 300-450 px wide: the 480 px thumbnail, unless the screen's density needs the full picture
        srcSet={asset.thumb_url && asset.width ? `${mediaUrl(asset.thumb_url)} 480w, ${src} ${asset.width}w` : undefined}
        sizes="(max-width: 640px) 100vw, 450px"
        loading="lazy"
        decoding="async"
        alt={asset.title ?? "Generated image"}
        className="size-full object-cover"
      />
    </button>
  );
}

function TakeFooter({
  gen,
  studio,
  takeNumber,
  modelName,
  modelFamily,
  prompt,
  assets,
}: {
  gen: Generation;
  studio: StudioKind;
  takeNumber: number;
  modelName: string;
  modelFamily?: string;
  prompt: string;
  assets: Asset[];
}) {
  const { data: registry } = useRegistry();
  const startFrame = useStartFrame();
  const create = useCreateGeneration();
  const patch = usePatchAsset();
  const [saving, setSaving] = useState(false);
  const [using, setUsing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const removal = useDeleteGeneration();
  const reveal = useRevealAsset();
  const { data: health } = useHealth();
  const continueShot = useContinueFromLastFrame();
  const first = assets[0];
  const cost = gen.actual_cost_usd ?? gen.estimated_cost_usd;
  const duration = first?.duration_ms ? seconds(first.duration_ms) : null;
  // a finished draft comes out the same every time
  const once = gen.status === "succeeded" && (gen.request.media as { role: string }[] | undefined)?.some((m) => m.role === "draft");

  // priced like this take; pressing confirms that price, and a higher one over the threshold asks again
  function retry(confirmCost = gen.estimated_cost_usd) {
    const r = gen.request as {
      model_id: string;
      mode: string;
      prompt: string;
      negative_prompt?: string | null;
      params: Record<string, unknown>;
      media: { role: string; asset_id: string }[];
      route_policy?: string;
      direction?: Record<string, unknown> | null;
      compiled_prompt?: string;
      mentions?: { attached?: string[] }[];
    };
    // a fresh seed per take, so "another take" actually varies
    const params = Object.fromEntries(Object.entries(r.params ?? {}).filter(([k]) => k !== "seed"));
    // a multi-shot take (its mode takes no prompt, so compiled_prompt is empty) stored its shots already compiled
    // with the direction: sending it again would add it twice; other modes without a prompt ignore it
    const compiled = r.compiled_prompt === "";
    const direction = compiled ? null : (r.direction ?? null);
    // what @mentions (and a saved style) attached comes back when the prompt is resolved again: sent as well, it
    // would go twice. A multi-shot take's shots were stored resolved, so it keeps them.
    const media = compiled ? (r.media ?? []) : retryMedia(r.media ?? [], r.mentions ?? []);
    create.mutate(
      { model_id: r.model_id, mode: r.mode, prompt: r.prompt, negative_prompt: r.negative_prompt, params,
        media: media.map((m) => ({ role: m.role, asset_id: m.asset_id })),
        confirm_cost_usd: confirmCost,
        direction, route_policy: r.route_policy }, // a pinned provider stays pinned
      { onError: (e) => {
        if (e instanceof ApiError && e.status === 409) {
          const now = (e.body as { estimate_usd: number }).estimate_usd;
          toast(`Another take now costs about ${usd(now)}.`, { action: { label: "Start it", onClick: () => retry(now) } });
          return;
        }
        toast.error(e instanceof Error ? e.message : "Could not start the take");
      } },
    );
  }

  function remove() {
    removal.mutate(gen.id, {
      onSuccess: (r) => {
        setDeleting(false);
        toast(r.kept.length ? `Take deleted. Kept what ${r.kept.join(", ")} uses.` : "Take deleted");
      },
      onError: (e) => toast.error(e instanceof Error ? e.message : "Could not delete the take"),
    });
  }

  return (
    <div className="flex flex-col gap-2 px-0.5">
      <div className="flex flex-wrap gap-0.5">
        {gen.status === "succeeded" && first && (
          <>
            <IconButton
              label={first.favorite ? "Remove from favorites" : "Add to favorites"}
              onClick={() => patch.mutate({ id: first.id, favorite: !first.favorite })}
            >
              <Star className={cn("size-4", first.favorite && "fill-tungsten text-tungsten")} aria-hidden />
            </IconButton>
            {first.kind === "image" && (
              <IconButton
                label="Use as start frame for a video"
                onClick={() => {
                  startFrame(first);
                  toast("Added as the start frame in Create video");
                }}
              >
                <ImageUp className="size-4" aria-hidden />
              </IconButton>
            )}
            {first.kind === "video" && (
              <IconButton
                label="Continue from the last frame"
                onClick={() =>
                  void continueShot
                    .run(first.id)
                    .then(() => toast("Last frame set as the start frame. Describe what happens next."))
                    .catch((e: unknown) => toast.error(e instanceof Error ? e.message : "Could not grab the frame"))
                }
              >
                <StepForward className="size-4" aria-hidden />
              </IconButton>
            )}
            {first.kind === "image" && (
              <IconButton label="Save to Characters" onClick={() => setSaving(true)}>
                <UserRoundPlus className="size-4" aria-hidden />
              </IconButton>
            )}
            {usable(first) && (
              <IconButton label="Use in…" onClick={() => setUsing(true)}>
                <Forward className="size-4" aria-hidden />
              </IconButton>
            )}
            <a
              href={downloadUrl(first)}
              aria-label="Download"
              title="Download"
              className="grid size-8 place-items-center rounded-full text-muted hover:bg-raised hover:text-chalk"
            >
              <Download className="size-4" aria-hidden />
            </a>
            {health?.reveal_files && (
              <IconButton label="Show in folder" onClick={() => reveal.mutate(first.id, { onError: (e) => toast.error(e instanceof Error ? e.message : "Could not show the file") })}>
                <FolderOpen className="size-4" aria-hidden />
              </IconButton>
            )}
          </>
        )}
        {!isActive(gen.status) && !once && (
          <IconButton label="Generate another take with the same settings" onClick={() => retry()} disabled={create.isPending}>
            <RotateCcw className="size-4" aria-hidden />
          </IconButton>
        )}
        <IconButton
          label="Reuse this prompt"
          onClick={() => {
            const modelId = viaOf(gen)?.model_id ?? gen.model_id, mode = viaOf(gen)?.mode ?? gen.mode;
            const ops = registry?.models.find((m) => m.id === modelId)?.modes.find((m) => m.id === mode)?.ops ?? [];
            const op = EDIT_OPS.find((o) => ops.includes(o.op))?.op;
            fillDraft(studio, { prompt, modelId, mode, ...(studio === "edit" && op ? { op } : {}),
                                // only what this studio's form shows and can clear: no lines (a Cinema
                                // take's), and a style only where Create image's picker is
                                direction: Object.fromEntries(Object.entries((gen.request.direction ?? {}) as Record<string, unknown>)
                                  .filter(([k]) => k !== "dialogue" && (studio === "image" || k !== "style"))) },
                      "This take's prompt is in the form");
          }}
        >
          <span className="text-2xs">Aa</span>
        </IconButton>
        {!isActive(gen.status) && !gen.held && (
          <IconButton label="Delete this take" onClick={() => setDeleting(true)}>
            <Trash2 className="size-4" aria-hidden />
          </IconButton>
        )}
      </div>
      <p className="line-clamp-2 text-xs leading-relaxed text-chalk" title={prompt}>
        {prompt || <span className="text-faint">No prompt</span>}
      </p>
      <dl className="flex flex-wrap items-center gap-1.5 text-2xs">
        <div className="mr-0.5 text-muted">
          <dt className="sr-only">Take</dt>
          <dd className="readout">Take {String(takeNumber).padStart(2, "0")}</dd>
        </div>
        <div className={cn("inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-full border px-2 py-1 font-medium", modelChipTone(modelFamily))}>
          <dt className="sr-only">Model</dt>
          <dd className="flex min-w-0 items-center gap-1.5" title={modelName}>
            <span className="size-1.5 shrink-0 rounded-full bg-current" aria-hidden />
            <span className="truncate">{modelName}</span>
          </dd>
        </div>
        {duration && (
          <div className="inline-flex items-center gap-1 rounded-full border border-line bg-panel px-2 py-1 text-chalk">
            <dt className="sr-only">Duration</dt>
            <dd className="readout flex items-center gap-1">
              <Clock3 className="size-3 shrink-0 text-muted" aria-hidden />
              {duration}
            </dd>
          </div>
        )}
        {cost != null && gen.status !== "canceled" && (
          <div className="inline-flex items-center gap-1 rounded-full border border-done/25 bg-done/10 px-2 py-1 text-done">
            <dt className="sr-only">{gen.actual_cost_usd != null ? "Cost" : "Estimated cost"}</dt>
            <dd className="readout flex items-center gap-1">
              <Coins className="size-3 shrink-0" aria-hidden />
              {gen.actual_cost_usd == null && <span>Est.</span>}
              {usd(cost, { free: "free" })}
            </dd>
          </div>
        )}
      </dl>
      {first && <FinishDraft asset={first} />}
      {/* one picture or clip: a badge under several would read as covering them all; each is checked in the viewer */}
      {gen.status === "succeeded" && assets.length === 1 && <LikenessChecks asset={first} mentions={gen.request.mentions} />}
      {first?.kind === "image" && (
        <SaveAsElement asset={first} prompt={prompt} open={saving} onClose={() => setSaving(false)} />
      )}
      {first && <UseIn asset={first} open={using} onClose={() => setUsing(false)} />}
      <Dialog
        open={deleting}
        onClose={() => setDeleting(false)}
        title={`Delete take ${String(takeNumber).padStart(2, "0")}?`}
        footer={
          <>
            <Button tone="ghost" onClick={() => setDeleting(false)}>
              Keep it
            </Button>
            <Button tone="danger" onClick={remove} disabled={removal.isPending}>
              {removal.isPending ? "Deleting…" : "Delete"}
            </Button>
          </>
        }
      >
        {assets.length > 0
          ? "It leaves your history and its files are deleted from disk. This can't be undone. What it cost stays in your spending records."
          : "It leaves your history. What it cost stays in your spending records."}
      </Dialog>
    </div>
  );
}

function IconButton({ label, onClick, disabled, children }: {
  label: string; onClick: () => void; disabled?: boolean; children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      title={label}
      className="grid size-8 place-items-center rounded-full text-muted hover:bg-raised hover:text-chalk disabled:opacity-40"
    >
      {children}
    </button>
  );
}
