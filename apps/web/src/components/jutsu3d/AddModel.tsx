"use client";

import { LoaderCircle, Upload } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, type Asset, isActive, unwrap } from "@/lib/api";
import { cn } from "@/lib/cn";
import { addObject, newObject } from "@/lib/jutsu3d";
import { useGeneration, useUploads } from "@/lib/queries";
import { ensureThumb } from "@/lib/thumbs";
import { worldObject } from "@/lib/worlds";
import { QuickGenerate } from "@/components/create/QuickGenerate";
import { LibraryList } from "@/components/library/LibraryPicker";
import { Button, Dialog, Segmented } from "@/components/ui/controls";

type Source = "library" | "file" | "generate";

function place(asset: Asset) {
  addObject(newObject("model", { asset_id: asset.id, name: asset.title || "Model" }));
}

/** Put a 3D model in the scene: one from the library, a GLB file, or one generated from a picture. */
export function AddModel({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [source, setSource] = useState<Source>("library");
  return (
    <Dialog open={open} onClose={onClose} title="Add a model" wide>
      <div className="flex flex-col gap-5">
        <Segmented label="From" value={source} options={["library", "file", "generate"] as const} onChange={setSource}
                   render={(s) => (s === "library" ? "Your models" : s === "file" ? "A GLB file" : "A picture")} />
        {source === "library" && (
          // colliders belong to their worlds; they aren't props
          <LibraryList kinds={["model3d"]} hide={(a) => a.metadata?.part === "collider"} onPick={(a) => { place(a); onClose(); }}
                       empty="No models yet. Import a GLB file or make one from a picture." />
        )}
        {source === "file" && <FromFile onPlaced={onClose} />}
        {source === "generate" && <FromPicture onPlaced={onClose} onCancel={onClose} />}
      </div>
    </Dialog>
  );
}

function FromFile({ onPlaced }: { onPlaced: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const { send, left, fraction } = useUploads();
  async function upload(file: File) {
    if (!/\.glb$/i.test(file.name)) {
      toast.error("Pick a .glb file (binary glTF). Export one from Blender, Mixamo or a 3D model site.");
      return;
    }
    const [asset] = await send([file]);
    if (!asset) return;
    place(asset);
    onPlaced();
  }
  return (
    <div className="flex flex-col items-start gap-3">
      <p className="text-sm text-muted">A GLB file (binary glTF) with its textures inside. Rigged characters keep their skeleton.</p>
      <input ref={input} type="file" accept=".glb,model/gltf-binary" className="sr-only" aria-label="GLB file"
             onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) void upload(f); }} />
      <Button tone="primary" onClick={() => input.current?.click()} disabled={left > 0}>
        {left > 0 ? <><LoaderCircle className="size-4 animate-spin" aria-hidden /> {Math.round(fraction * 100)}%</>
          : <><Upload className="size-4" aria-hidden /> Choose a GLB file</>}
      </Button>
    </div>
  );
}

function FromPicture({ onPlaced, onCancel }: { onPlaced: () => void; onCancel: () => void }) {
  const [genId, setGenId] = useState<string>();
  const { data: gen } = useGeneration(genId);
  const placed = useRef<string | null>(null);
  const model = gen?.assets?.find((a) => a.kind === "model3d");

  useEffect(() => {
    if (!model || placed.current === model.id) return;
    placed.current = model.id;
    void ensureThumb(model);
    place(model);
    toast(`${model.title || "The model"} is in the scene`);
    onPlaced();
  }, [model, onPlaced]);

  if (!genId) {
    return (
      <QuickGenerate op="to_3d" submitLabel="Make the model" onStarted={(g) => setGenId(g.id)} onCancel={onCancel}
                     promptPlaceholder="Optional: what the surface looks like (worn leather, brushed steel)" />
    );
  }
  const failed = gen && !isActive(gen.status) && gen.status !== "succeeded";
  return (
    <div className={cn("flex flex-col gap-2 text-sm", failed ? "text-fault" : "text-muted")} aria-live="polite">
      {failed ? <p>{gen?.error_message ?? "The model wasn't made."}</p> : (
        <p className="flex items-center gap-2">
          <LoaderCircle className="size-4 animate-spin text-tungsten" aria-hidden />
          Making the model{gen?.progress ? ` (${Math.round(gen.progress * 100)}%)` : ""}. It goes into the scene when
          it&apos;s ready; if you close this, it will be under Your models.
        </p>
      )}
    </div>
  );
}

/** Set the scene in one of your worlds (made in World Creation). */
export function AddWorld({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [busy, setBusy] = useState(false);
  async function pick(splat: Asset) {
    setBusy(true);
    try {
      let collider: Asset | null = null;
      if (splat.generation_id) {
        const gen = await unwrap(api.GET("/generations/{generation_id}", { params: { path: { generation_id: splat.generation_id } } }));
        collider = gen.assets.find((a) => a.kind === "model3d" && a.metadata?.part === "collider") ?? null;
      }
      addObject(worldObject(splat, collider));
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Couldn't add the world");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open={open} onClose={onClose} title="Set the scene in a world" wide>
      <LibraryList kinds={["splat"]} disabled={busy} onPick={(w) => void pick(w)}
                   empty={<>No worlds yet. <Link href="/worlds" className="text-chalk underline">Make one in Worlds</Link>.</>} />
    </Dialog>
  );
}
