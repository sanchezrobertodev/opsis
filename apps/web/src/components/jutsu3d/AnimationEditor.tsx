"use client";

import { useQueries } from "@tanstack/react-query";
import { LoaderCircle, PersonStanding } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { ApiError, type Asset, type Generation, isActive, mediaUrl } from "@/lib/api";
import { type Animation, patchObject, type SceneDoc, type SceneObject, useScene } from "@/lib/jutsu3d";
import { useKept } from "@/lib/kept";
import { useAsset, useGeneration } from "@/lib/queries";
import { QuickGenerate } from "@/components/create/QuickGenerate";
import { Button, Field, Select, Slider, Switch } from "@/components/ui/controls";

const SOURCE_LABEL: Record<string, string> = { walking: "Walking", running: "Running", library: "Library clip" };
type GlbClip = { name: string; seconds: number };

/** The GLBs a model can borrow clips from: its own, and the others its rigging job made on the same skeleton. */
function useClipSources(model: Asset | undefined) {
  const { data: gen } = useGeneration(model?.generation_id ?? undefined);
  const siblings = (gen?.assets ?? []).filter((a) => a.kind === "model3d" && a.id !== model?.id);
  const sources = model ? [model, ...siblings] : [];
  const clips = useQueries({
    queries: sources.map((a) => ({
      queryKey: ["glb-clips", mediaUrl(a.url)],
      queryFn: async (): Promise<GlbClip[]> => {
        const gltf = await new GLTFLoader().setWithCredentials(true).loadAsync(mediaUrl(a.url) ?? a.url);
        return gltf.animations.map((c) => ({ name: c.name, seconds: Math.round(c.duration * 100) / 100 }));
      },
      staleTime: Infinity,
    })),
  });
  const loading = clips.some((q) => q.isLoading);
  const failed = clips.filter((q) => q.isError);
  const options = sources.flatMap((a, i) => (clips[i]?.data ?? []).map((c) => {
    const from = a.id === model?.id ? "" : `${SOURCE_LABEL[String(a.metadata?.clip_source ?? "")] ?? a.title ?? "Clip"}: `;
    return { value: JSON.stringify([a.id, c.name]), label: `${from}${clipLabel(c.name)} (${c.seconds} s)` };
  }));
  return { options, loading, retry: failed.length ? () => failed.forEach((q) => void q.refetch()) : null };
}

/** Blender exports name clips "Armature|walking_man|baselayer": the action's own name is the middle part. */
function clipLabel(name: string): string {
  const parts = name.split("|");
  return (parts.length === 3 ? parts[1] : name).replaceAll("_", " ") || "Clip";
}

/** A model's clip on the timeline, or a way to rig it when it has none. */
export function AnimationEditor({ o, projectId }: { o: SceneObject; projectId: string }) {
  const { data: model } = useAsset(o.asset_id ?? undefined);
  const { options, loading, retry } = useClipSources(model);
  const a = o.animation ?? null;
  const set = (patch: Partial<Animation>) => a && patchObject(o.id, { animation: { ...a, ...patch } });
  const current = a ? JSON.stringify([a.source_asset_id ?? o.asset_id, a.clip]) : "";

  if (loading) return <p className="flex items-center gap-2 text-2xs text-faint"><LoaderCircle className="size-3 animate-spin" aria-hidden /> Reading its clips…</p>;
  if (!options.length && retry) return (
    <div className="flex flex-col gap-2">
      <p className="text-2xs text-fault">Its file couldn&rsquo;t be read, so its clips aren&rsquo;t known.</p>
      <Button size="sm" onClick={retry}>Try again</Button>
    </div>
  );
  if (!options.length) return model ? <RigIt o={o} model={model} projectId={projectId} /> : null;
  return (
    <div className="flex flex-col gap-3">
      <Field label="Animation" htmlFor="clip">
        <Select id="clip" value={current}
                options={[{ value: "", label: "None (stands still)" }, ...options]}
                onChange={(v) => {
                  if (!v) return patchObject(o.id, { animation: null });
                  const [source, clip] = JSON.parse(v) as [string, string];
                  patchObject(o.id, { animation: { clip, source_asset_id: source === o.asset_id ? null : source,
                                                   start: a?.start ?? 0, offset: a?.offset ?? 0, speed: a?.speed ?? 1,
                                                   loop: a?.loop ?? true } });
                }} />
      </Field>
      {a && (
        <>
          <Field label="Starts at" hint="Seconds into the timeline; it holds its first pose until then.">
            <Slider value={a.start} min={0} max={60} step={0.1} format={(v) => `${v.toFixed(1)} s`} onChange={(start) => set({ start })} />
          </Field>
          <Field label="Speed">
            <Slider value={a.speed} min={0.25} max={3} step={0.05} format={(v) => `${v.toFixed(2)}×`} onChange={(speed) => set({ speed })} />
          </Field>
          <Field label="From" hint="Seconds into the clip it begins at.">
            <Slider value={a.offset} min={0} max={10} step={0.1} format={(v) => `${v.toFixed(1)} s`} onChange={(offset) => set({ offset })} />
          </Field>
          <label className="flex items-center justify-between gap-4 text-sm">
            <span>
              Loop
              <span className="block text-2xs text-faint">Off: it holds its last pose once it ends.</span>
            </span>
            <Switch label="Loop" checked={a.loop} onChange={(loop) => set({ loop })} />
          </label>
        </>
      )}
    </div>
  );
}

const NO_JOBS: Record<string, string> = {};
/** The scene's rigging jobs by object. Kept, so a paid one lands whatever is selected (or open) when it's done. */
const useRigJobs = (projectId: string) => useKept(`rig.${projectId}`, NO_JOBS);
const without = (id: string) => (jobs: Record<string, string>) =>
  Object.fromEntries(Object.entries(jobs).filter(([o]) => o !== id));
const objectOf = (doc: SceneDoc | null, id: string) => doc?.objects.find((o) => o.id === id);
const riggedOf = (gen?: Generation) => gen?.assets?.find((x) => x.kind === "model3d" && !x.metadata?.clip_source);

/** Puts each rigged model in its plain one's place once its job is done, and forgets the job once the saved scene holds
 * it. Key it by the store's `loads`: a scene read again after another tab saved it gets its model again. */
export function RigJobs({ projectId, saved }: { projectId: string; saved: SceneDoc }) {
  const [jobs, setJobs] = useRigJobs(projectId);
  return Object.entries(jobs).map(([objectId, genId]) => (
    <RigJob key={genId} objectId={objectId} genId={genId} saved={saved} onEnd={() => setJobs(without(objectId))} />
  ));
}

function RigJob({ objectId, genId, saved, onEnd }: { objectId: string; genId: string; saved: SceneDoc; onEnd: () => void }) {
  const { data: gen, error } = useGeneration(genId);
  const current = useScene((s) => objectOf(s.doc, objectId)?.asset_id);
  const landed = useRef(false);
  const rigged = riggedOf(gen)?.id;
  const over = (Boolean(rigged) && objectOf(saved, objectId)?.asset_id === rigged) || (error instanceof ApiError && error.status === 404);
  useEffect(() => {
    if (over) return onEnd();
    const o = objectOf(useScene.getState().doc, objectId);
    if (!rigged || !o || o.asset_id === rigged) return; // still rigging, not in this scene, or waiting for the save
    if (landed.current) return onEnd(); // undone, or another model picked since
    landed.current = true;
    patchObject(objectId, { asset_id: rigged, animation: null });
    toast(`${o.name || "The model"} is rigged. Pick a clip under Animation.`);
  }, [over, rigged, current, objectId, onEnd]);
  return null;
}

/** Rig a model without clips (Meshy): when it's done, the rigged model takes its place, with its clips to pick. */
function RigIt({ o, model, projectId }: { o: SceneObject; model: Asset; projectId: string }) {
  const [open, setOpen] = useState(false);
  const [jobs, setJobs] = useRigJobs(projectId);
  const { data: gen } = useGeneration(jobs[o.id]);

  if (jobs[o.id]) {
    if (!gen || isActive(gen.status) || riggedOf(gen)) return (
      <p className="flex items-center gap-2 text-2xs text-muted" aria-live="polite">
        <LoaderCircle className="size-3 animate-spin text-tungsten" aria-hidden /> Rigging the character…
      </p>
    );
    return (
      <div className="flex flex-col gap-2">
        <p className="text-2xs text-fault" aria-live="polite">{gen.error_message ?? "It wasn't rigged."}</p>
        <Button size="sm" onClick={() => setJobs(without(o.id))}>Try again</Button>
      </div>
    );
  }
  if (!open) {
    return (
      <div className="flex flex-col gap-2">
        <p className="text-2xs text-faint">This model has no animation clips.</p>
        <Button size="sm" onClick={() => setOpen(true)}>
          <PersonStanding className="size-4" aria-hidden /> Rig it for animation
        </Button>
      </div>
    );
  }
  return (
    <div className="rounded-[var(--radius-panel)] bg-panel p-3">
      <QuickGenerate op="rig" submitLabel="Rig the character" onStarted={(g) => setJobs((all) => ({ ...all, [o.id]: g.id }))} onCancel={() => setOpen(false)}
                     media={{ input_model: [{ id: model.id, kind: model.kind, url: model.url, thumb: model.thumb_url, title: model.title }] }} />
    </div>
  );
}
