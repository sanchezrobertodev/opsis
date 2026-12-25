"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { ApiError, type MediaSlot } from "@/lib/api";
import { cn, usd } from "@/lib/cn";
import type { SlotAsset } from "@/lib/draft";
import { useDebounced } from "@/lib/hooks";
import { useKept } from "@/lib/kept";
import { useAsset, useGeneration, useRegistry } from "@/lib/queries";
import { modelFor } from "@/lib/studioKinds";
import { type RunCreate, useEstimateRun, useStartRun } from "@/lib/runs";
import { MediaSlotField } from "@/components/create/MediaSlots";
import { defaultModel } from "@/components/create/ModelPicker";
import { Button, Field, Segmented, Slider, Switch } from "@/components/ui/controls";
import { MaskEditor, NOTHING, type Selection } from "./MaskEditor";

const CLIP: MediaSlot = { role: "input_video", kinds: ["video"], label: "Clip", min: 1, max: 1, required: true, auto: false };
const REFS: MediaSlot = { role: "image_references", kinds: ["image"], label: "What it becomes (optional images)",
                          min: 0, max: 4, required: false, auto: false };
const MAX_MODELS = 3;

/** What's kept when you leave: the clip, the selection (its mask is paid for) and what to do with it. */
export type SwapForm = { clip: SlotAsset[]; selection: Selection; action: "swap" | "remove"; prompt: string; refs: SlotAsset[];
              models: string[] | null; keepBackground: boolean; reviewMask: boolean; feather: number };
const EMPTY: SwapForm = { clip: [], selection: NOTHING, action: "swap", prompt: "", refs: [], models: null,
                      keepBackground: true, reviewMask: false, feather: 4 };

/** Select one object in a clip, then replace or remove it while everything else stays as filmed. */
export function Swap() {
  const router = useRouter();
  const { data: registry } = useRegistry();
  const startRun = useStartRun();
  // opened from a Cinema shot: it changes that take, and the result becomes a new take of the shot
  const search = useSearchParams();
  const [take, project, shot] = ["video", "project", "shot"].map((k) => search.get(k));
  const film = take && project && shot ? { take, project, shot } : null;
  const [kept, setKept] = useKept<SwapForm>(film ? `swap.${film.take}` : "swap", EMPTY);
  const { clip: picked, selection, action, prompt, refs, models: chosen, keepBackground, reviewMask, feather } = { ...EMPTY, ...kept };
  const set = (patch: Partial<SwapForm>) => setKept((f) => ({ ...f, ...patch }));
  const { data: video, isError: gone } = useAsset(film?.take ?? picked[0]?.id);
  const { data: segment } = useGeneration(selection.jobId);
  const maskId = segment?.status === "succeeded" ? segment.assets?.[0]?.id : undefined;
  // the clicks that made the mask: the tracker starts from them as well as the mask
  const clicks = (segment?.request as { params?: { points?: number[][] } } | undefined)?.params?.points ?? [];
  const [confirm, setConfirm] = useState<number | null>(null);

  // models that change one object in a clip, by instruction or inside the mask
  const editors = (registry?.models ?? []).filter((m) => m.output_type === "video"
    && m.modes.some((x) => x.ops.includes("object_replace")));
  const first = defaultModel(editors, "kling-4-flash");
  // kept from another day: one replaced since is its successor, and one that's gone is left out
  const models = chosen ? [...new Set(chosen.flatMap((id) => modelFor(editors, id)?.id ?? []))] : first ? [first] : [];

  const ready = video && maskId && selection.frame && models.length > 0 && (action === "remove" || prompt.trim());
  const body: RunCreate | null = ready
    ? {
        recipe: "object_swap",
        input: {
          video_asset_id: video.id, mask_asset_id: maskId, frame_index: Math.round(selection.frame!.at * (video.fps ?? 24)), action,
          points: clicks,
          prompt: prompt.trim(), reference_asset_ids: action === "swap" ? refs.map((r) => r.id) : [],
          models: models.map((model_id) => ({ model_id })), keep_background: keepBackground, feather,
          review_mask: reviewMask, ...(film ? { project_id: film.project, shot_key: film.shot } : {}),
        },
      }
    : null;
  const estimate = useEstimateRun(useDebounced(body, 300));
  const problem = estimate.error instanceof ApiError
    ? ((estimate.error.body as { errors?: string[] })?.errors ?? [estimate.error.message]).join(" ")
    : null;

  async function go(confirmCost?: number) {
    if (!body) return;
    try {
      const run = await startRun.mutateAsync({ ...body, confirm_cost_usd: confirmCost ?? null });
      if (film) {
        setKept(undefined); // the shot goes on from the new take
        toast.success("Started. The changed take lands on the shot when it's done.");
        router.push(`/cinema/${film.project}`);
      } else {
        router.push(`/runs/${run.id}`);
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setConfirm((err.body as { estimate_usd: number }).estimate_usd);
        return;
      }
      toast.error(err instanceof Error ? err.message : "Could not start the swap");
    }
  }

  function toggle(id: string) {
    const next = models.includes(id) ? models.filter((m) => m !== id) : [...models, id].slice(-MAX_MODELS);
    set({ models: next });
  }

  return (
    <div className="grid h-full grid-cols-1 max-lg:overflow-y-auto lg:grid-cols-[minmax(0,1fr)_360px]">
      <div className="p-6 scrollbar-quiet lg:min-h-0 lg:overflow-y-auto">
        <div className="flex max-w-3xl flex-col gap-5">
          {film ? (
            <p className="text-xs text-muted">
              {gone ? "That take couldn\u2019t be loaded: it may have been deleted."
                : "Changing one object in a take from your film. The result becomes a new take of that shot."}{" "}
              <Link href={`/cinema/${film.project}`} className="text-chalk underline-offset-2 hover:underline">Back to the film</Link>
            </p>
          ) : (
            <MediaSlotField slot={CLIP} value={picked} onAdd={(a) => set({ clip: [a], selection: NOTHING })}
                            onRemove={() => set({ clip: [], selection: NOTHING })} />
          )}
          {video ? (
            <MaskEditor key={video.id} video={video} value={selection}
                        // a frame or a selection that comes after another clip was picked isn't that one's
                        onChange={(change) => setKept((f) => (film || f.clip[0]?.id === video.id
                          ? { ...f, selection: change(f.selection) } : f))} />
          ) : !film && (
            <p className="text-sm text-muted">
              Add a clip. Edit models take 15 to 30 seconds depending on the model; the cost line says if it&rsquo;s
              too long. You&rsquo;ll click the object on one frame and it&rsquo;s followed through the clip.
            </p>
          )}
        </div>
      </div>

      <aside className="flex flex-col gap-5 border-t border-line-soft p-5 scrollbar-quiet lg:min-h-0 lg:overflow-y-auto lg:border-t-0 lg:border-l">
        <Field label="Do what">
          <Segmented label="Do what" value={action} options={["swap", "remove"] as const}
                     render={(v) => (v === "swap" ? "Replace it" : "Remove it")} onChange={(v) => set({ action: v })} />
        </Field>
        <Field label={action === "swap" ? "Replace it with" : "What it is (optional)"} htmlFor="swap-prompt">
          <textarea id="swap-prompt" value={prompt} onChange={(e) => set({ prompt: e.target.value })} rows={3}
                    placeholder={action === "swap" ? "Replace the mug with a small potted cactus" : "the mug on the desk"}
                    className="resize-y rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 py-2 text-sm leading-relaxed outline-none placeholder:text-faint focus:border-tungsten/60" />
        </Field>
        {action === "swap" && (
          <MediaSlotField slot={REFS} value={refs} onAdd={(a) => setKept((f) => ({ ...f, refs: [...f.refs, a] }))}
                          onRemove={(id) => setKept((f) => ({ ...f, refs: f.refs.filter((x) => x.id !== id) }))} />
        )}
        <Field label={`Models (up to ${MAX_MODELS}, compared side by side)`}>
          <ul className="flex flex-col gap-1">
            {editors.map((m) => (
              <li key={m.id}>
                <label className={cn("flex cursor-pointer items-center gap-3 rounded-[var(--radius-control)] px-2 py-1.5 text-sm",
                                     models.includes(m.id) ? "bg-raised text-chalk" : "text-muted hover:text-chalk")}>
                  <input type="checkbox" checked={models.includes(m.id)} onChange={() => toggle(m.id)}
                         className="accent-tungsten" />
                  <span className="flex-1">{m.name}</span>
                  {m.from_price_usd != null && <span className="tabular text-2xs text-faint">from {usd(m.from_price_usd)}</span>}
                </label>
              </li>
            ))}
          </ul>
        </Field>
        <label className="flex items-center justify-between gap-4 text-sm">
          <span>
            Keep the rest exactly as filmed
            <span className="block text-2xs text-faint">Only pixels inside the selection can change.</span>
          </span>
          <Switch label="Keep the rest exactly as filmed" checked={keepBackground} onChange={(v) => set({ keepBackground: v })} />
        </label>
        {keepBackground && (
          <Field label="Edge softness">
            <Slider value={feather} min={0} max={12} step={1} onChange={(v) => set({ feather: v })} format={(v) => `${v} px`} />
          </Field>
        )}
        <label className="flex items-center justify-between gap-4 text-sm">
          <span>
            Check the tracking first
            <span className="block text-2xs text-faint">Stop after the selection is followed through the clip.</span>
          </span>
          <Switch label="Check the tracking first" checked={reviewMask} onChange={(v) => set({ reviewMask: v })} />
        </label>

        <div className="mt-auto space-y-3">
          <p className="text-xs leading-relaxed text-muted">
            {problem ? (
              <span className="text-fault">{problem}</span>
            ) : !video ? (film ? "" : "Add a clip to start.")
              : !maskId ? "Select the object on a frame."
                : action === "swap" && !prompt.trim() ? "Say what it should become."
                : !models.length ? "Tick at least one model."
                  : estimate.data ? (
                    <>
                      {estimate.data.generations} takes
                      {estimate.data.estimate_usd === 0 ? ", free on mock routes." : `, about ${usd(estimate.data.estimate_usd)}.`}
                      {estimate.data.live_estimate_usd != null && estimate.data.estimate_usd === 0 &&
                        ` Live it would cost about ${usd(estimate.data.live_estimate_usd)}.`}
                    </>
                  ) : "Estimating…"}
          </p>
          {confirm != null ? (
            <div className="flex gap-2">
              <Button tone="ghost" onClick={() => setConfirm(null)}>Cancel</Button>
              <Button tone="primary" className="flex-1" onClick={() => void go(confirm)} disabled={startRun.isPending}>
                Start for {usd(confirm)}
              </Button>
            </div>
          ) : (
            <Button tone="primary" size="lg" className="w-full" onClick={() => void go()}
                    disabled={!body || Boolean(problem) || startRun.isPending}>
              {action === "swap" ? "Swap it" : "Remove it"}
            </Button>
          )}
        </div>
      </aside>
    </div>
  );
}
