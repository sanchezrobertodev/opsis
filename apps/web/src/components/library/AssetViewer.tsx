"use client";

import { useQuery } from "@tanstack/react-query";
import { Download, FolderOpen, ImageUp, PersonStanding, Star, StepForward, Trash2, UserRoundPlus, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, type Asset, ASSET_KIND, downloadUrl, mediaUrl, pictureOf, unwrap } from "@/lib/api";
import { cn, seconds } from "@/lib/cn";
import { slotOf, useDraft } from "@/lib/draft";
import {
  useAsset,
  useContinueFromLastFrame,
  useDeleteAsset,
  useHealth,
  useLineage,
  usePatchAsset,
  useRevealAsset,
} from "@/lib/queries";
import { Button } from "@/components/ui/controls";
import { LikenessChecks } from "@/components/characters/Likeness";
import { SaveAsElement } from "@/components/characters/SaveAsElement";

const RELATION_LABEL: Record<string, string> = {
  start_image: "Start frame",
  end_image: "End frame",
  middle_images: "Middle frame",
  image_references: "Reference",
  video_references: "Video reference",
  audio_references: "Audio reference",
  input_video: "Source video",
  input_image: "Source picture",
  input_audio: "Sound",
  input_model: "3D model",
  character_image: "Person",
  driving_video: "Movement",
  control_video: "Depth clip",
  mask: "Mask",
};

const ADDED = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const TAG_LABEL: Record<string, string> = { driving: "Movement clip" }; // the studio's own tag (see MediaSlots)

/** Full view of one asset: player, its name and tags, the settings that made it, and what it was made from. */
export function AssetViewer({ asset: initial, onClose, onOpen }: {
  asset: Asset | null; onClose: () => void; onOpen: (asset: Asset) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const { data: fresh } = useAsset(initial?.id);
  const asset = fresh ?? initial;
  const { data: lineage } = useLineage(asset?.id);
  // which characters the take that made it mentioned: asked once (useGeneration polls until it has an answer, which a
  // deleted take never gives)
  const madeBy = asset?.generation_id;
  const { data: made } = useQuery({
    queryKey: ["generation-request", madeBy],
    queryFn: () => unwrap(api.GET("/generations/{generation_id}", { params: { path: { generation_id: madeBy! } } })),
    enabled: Boolean(madeBy),
    staleTime: Infinity,
    retry: false,
  });
  const patch = usePatchAsset();
  const remove = useDeleteAsset();
  const reveal = useRevealAsset();
  const { data: health } = useHealth();
  const addMedia = useDraft((s) => s.addMedia);
  const setDraft = useDraft((s) => s.set);
  const router = useRouter();
  const [saving, setSaving] = useState(false);
  // deleting removes the file from disk, so the first press only asks
  const [confirmFor, setConfirmFor] = useState<string | null>(null);
  const confirming = !!asset && confirmFor === asset.id;
  const continueShot = useContinueFromLastFrame();

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (initial && !el.open) {
      el.showModal(); // it focuses the first control: the player, or without one the name, as if to rename it
      el.querySelector<HTMLElement>("[data-autofocus]")?.focus();
    }
    if (!initial && el.open) el.close();
  }, [initial]);

  const meta = (asset?.metadata ?? {}) as {
    prompt?: string;
    model_id?: string;
    mode?: string;
    params?: Record<string, unknown>;
    original_filename?: string;
  };

  const playable = asset?.kind === "video" || asset?.kind === "mask_video" || asset?.kind === "audio";

  return (
    <dialog
      ref={ref}
      onClose={(e) => e.target === e.currentTarget && onClose()}
      onClick={(e) => e.target === ref.current && onClose()}
      aria-label={asset?.title ?? "Asset"}
      className="m-auto h-[min(90dvh,860px)] w-[min(96vw,1280px)] max-w-none overflow-hidden rounded-[var(--radius-panel)] border border-line bg-sheet p-0 text-chalk backdrop:bg-black/70"
    >
      {asset && (
        <div className="grid h-full grid-cols-1 md:grid-cols-[1fr_340px]">
          <div className="flex min-h-0 items-center justify-center bg-black">
            {asset.kind === "video" || asset.kind === "mask_video" ? (
              <video
                key={asset.id}
                src={mediaUrl(asset.proxy_url ?? asset.url)}
                poster={mediaUrl(asset.poster_url)}
                controls
                autoPlay
                playsInline
                className="max-h-full max-w-full"
              />
            ) : asset.kind === "audio" ? (
              <audio src={mediaUrl(asset.url)} controls className="w-4/5" />
            ) : pictureOf(asset) ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={asset.kind === "image" || asset.kind === "mask" ? mediaUrl(asset.url) : pictureOf(asset)}
                   alt={asset.title ?? ""} className="max-h-full max-w-full object-contain" />
            ) : (
              <p className="p-6 text-center text-sm text-muted">{ASSET_KIND[asset.kind] ?? asset.kind}. It has no picture; download it to open it.</p>
            )}
          </div>

          <aside className="flex min-h-0 flex-col border-l border-line-soft">
            <div className="flex items-start gap-3 border-b border-line-soft p-5">
              <Name key={asset.id} asset={asset} />
              <button
                type="button"
                onClick={onClose}
                aria-label="Close"
                data-autofocus={playable ? undefined : true}
                className="grid size-8 shrink-0 place-items-center rounded-full text-muted hover:bg-raised hover:text-chalk"
              >
                <X className="size-4" aria-hidden />
              </button>
            </div>

            <div className="flex-1 space-y-6 overflow-y-auto p-5 text-sm scrollbar-quiet">
              {meta.prompt && (
                <section>
                  <h3 className="mb-1.5 text-xs text-muted">Prompt</h3>
                  <p className="leading-relaxed">{meta.prompt}</p>
                </section>
              )}

              <section>
                <h3 className="mb-1.5 text-xs text-muted">Details</h3>
                <dl className="tabular grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
                  {meta.model_id && (
                    <>
                      <dt className="text-faint">Model</dt>
                      <dd>{meta.model_id}</dd>
                    </>
                  )}
                  {meta.mode && (
                    <>
                      <dt className="text-faint">Mode</dt>
                      <dd>{meta.mode}</dd>
                    </>
                  )}
                  {asset.width && (
                    <>
                      <dt className="text-faint">Size</dt>
                      <dd>
                        {asset.width} × {asset.height}
                      </dd>
                    </>
                  )}
                  {asset.duration_ms ? (
                    <>
                      <dt className="text-faint">Length</dt>
                      <dd>
                        {seconds(asset.duration_ms)}
                        {asset.fps ? ` at ${asset.fps} fps` : ""}
                        {asset.has_audio ? ", with sound" : ""}
                      </dd>
                    </>
                  ) : null}
                  {Object.entries(meta.params ?? {}).map(([k, v]) => (
                    <FragmentRow key={k} label={k.replace(/_/g, " ")} value={String(v)} />
                  ))}
                  {meta.original_filename && <FragmentRow label="File" value={meta.original_filename} />}
                  <FragmentRow label="Added" value={ADDED.format(new Date(asset.created_at))} />
                </dl>
              </section>

              <Tags key={asset.id} asset={asset} />

              <LikenessChecks asset={asset} mentions={made?.request.mentions} title="Likeness" />

              {lineage && lineage.parents.length > 0 && (
                <section>
                  <h3 className="mb-1.5 text-xs text-muted">Made from</h3>
                  <ul className="flex flex-wrap gap-2">
                    {lineage.parents.map((e) => (
                      <LineageThumb key={`${e.parent_asset_id}-${e.relation}`} id={e.parent_asset_id} relation={e.relation} onOpen={onOpen} />
                    ))}
                  </ul>
                </section>
              )}
              {lineage && lineage.children.length > 0 && (
                <section>
                  <h3 className="mb-1.5 text-xs text-muted">Used in</h3>
                  <ul className="flex flex-wrap gap-2">
                    {lineage.children.map((e) => (
                      <LineageThumb key={`${e.child_asset_id}-${e.relation}`} id={e.child_asset_id} relation={e.relation} onOpen={onOpen} />
                    ))}
                  </ul>
                </section>
              )}
            </div>

            <div className="flex flex-wrap gap-2 border-t border-line-soft p-4">
              {asset.kind === "image" && (
                <Button
                  tone="primary"
                  size="sm"
                  onClick={() => {
                    addMedia("video", "start_image", slotOf(asset), 1);
                    setDraft("video", { mode: "i2v" });
                    onClose();
                    router.push("/create/video");
                  }}
                >
                  <ImageUp className="size-4" aria-hidden />
                  Animate this image
                </Button>
              )}
              {asset.kind === "video" && (
                <Button
                  tone="primary"
                  size="sm"
                  disabled={continueShot.isPending}
                  onClick={() =>
                    void continueShot
                      .run(asset.id)
                      .then(() => {
                        onClose();
                        router.push("/create/video");
                      })
                      .catch((e: unknown) => toast.error(e instanceof Error ? e.message : "Could not grab the frame"))
                  }
                >
                  <StepForward className="size-4" aria-hidden />
                  Continue from the last frame
                </Button>
              )}
              {asset.kind === "video" && (
                <Button
                  size="sm"
                  onClick={() => {
                    patch.mutate({ id: asset.id, add_tags: ["driving"] });
                    addMedia("motion", "driving_video", slotOf(asset), 1);
                    onClose();
                    router.push("/motion-transfer");
                  }}
                >
                  <PersonStanding className="size-4" aria-hidden />
                  Copy this movement
                </Button>
              )}
              {asset.kind === "image" && (
                <Button size="sm" onClick={() => setSaving(true)}>
                  <UserRoundPlus className="size-4" aria-hidden />
                  Save to Characters
                </Button>
              )}
              <Button size="sm" onClick={() => patch.mutate({ id: asset.id, favorite: !asset.favorite })}>
                <Star className={cn("size-4", asset.favorite && "fill-tungsten text-tungsten")} aria-hidden />
                {asset.favorite ? "Favorited" : "Favorite"}
              </Button>
              <a
                href={downloadUrl(asset)}
                className="inline-flex h-8 items-center gap-2 rounded-[var(--radius-control)] bg-raised px-3 text-xs font-medium hover:bg-line"
              >
                <Download className="size-4" aria-hidden />
                Download
              </a>
              {health?.reveal_files && (
                <Button size="sm" onClick={() => reveal.mutate(asset.id, { onError: (e) => toast.error(e instanceof Error ? e.message : "Could not show the file") })}>
                  <FolderOpen className="size-4" aria-hidden />
                  Show in folder
                </Button>
              )}
              {confirming && (
                <Button size="sm" tone="ghost" className="ml-auto" onClick={() => setConfirmFor(null)}>
                  Keep it
                </Button>
              )}
              <Button
                size="sm"
                tone="danger"
                className={confirming ? undefined : "ml-auto"}
                disabled={remove.isPending}
                onClick={() =>
                  confirming
                    ? remove.mutate(asset.id, {
                        onSuccess: () => {
                          toast("Deleted from your library and disk");
                          onClose();
                        },
                        onError: (e) => {
                          setConfirmFor(null);
                          toast.error(e instanceof Error ? e.message : "Could not delete it");
                        },
                      })
                    : setConfirmFor(asset.id)
                }
              >
                <Trash2 className="size-4" aria-hidden />
                {confirming ? "Delete from disk" : "Delete"}
              </Button>
            </div>
          </aside>
          {asset.kind === "image" && (
            <SaveAsElement asset={asset} prompt={meta.prompt} open={saving} onClose={() => setSaving(false)} />
          )}
        </div>
      )}
    </dialog>
  );
}

/** The file's name, changed in place: Enter or leaving it saves, Escape puts the old one back. */
function Name({ asset }: { asset: Asset }) {
  const patch = usePatchAsset();
  const [text, setText] = useState(asset.title ?? "");
  function save() {
    const title = text.trim().replace(/\s+/g, " ");
    if (!title) setText(asset.title ?? "");
    else if (title !== asset.title) patch.mutate({ id: asset.id, title });
  }
  return (
    <textarea
      value={text}
      onChange={(e) => setText(e.target.value)}
      onBlur={save}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          e.currentTarget.blur();
        } else if (e.key === "Escape" && text !== (asset.title ?? "")) {
          e.preventDefault(); // or it closes the file
          setText(asset.title ?? "");
        }
      }}
      aria-label="Name"
      placeholder="Untitled"
      title="Change the name"
      maxLength={200}
      rows={2}
      className="type-title -m-1.5 max-h-28 min-w-0 flex-1 resize-none rounded-[var(--radius-control)] border border-transparent bg-transparent p-1.5 text-base outline-none [field-sizing:content] scrollbar-quiet placeholder:text-faint hover:border-line-soft focus:border-tungsten/60"
    />
  );
}

/** Words of your own to find the file by. */
function Tags({ asset }: { asset: Asset }) {
  const patch = usePatchAsset();
  const [text, setText] = useState("");
  return (
    <section>
      <h3 className="mb-1.5 text-xs text-muted">Tags</h3>
      <div className="flex flex-wrap items-center gap-1.5">
        {asset.tags.map((t) => (
          <span key={t} className="flex min-w-0 items-center gap-0.5 rounded-full bg-raised py-0.5 pr-0.5 pl-2.5 text-xs">
            <span className="truncate">{TAG_LABEL[t] ?? t}</span>
            <button type="button" aria-label={`Remove the tag ${TAG_LABEL[t] ?? t}`}
                    onClick={() => patch.mutate({ id: asset.id, tags: asset.tags.filter((x) => x !== t) })}
                    className="grid size-6 shrink-0 place-items-center rounded-full text-faint hover:bg-line hover:text-chalk">
              <X className="size-3" aria-hidden />
            </button>
          </span>
        ))}
        <form onSubmit={(e) => {
          e.preventDefault();
          if (text.trim()) patch.mutate({ id: asset.id, add_tags: [text.trim()] }, { onSuccess: () => setText("") });
        }}>
          <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Add a tag" aria-label="Add a tag"
                 maxLength={64} enterKeyHint="done"
                 className="h-7 w-28 rounded-full border border-line-soft bg-bay px-2.5 text-xs outline-none placeholder:text-faint focus:border-tungsten/60" />
        </form>
      </div>
    </section>
  );
}

function FragmentRow({ label, value }: { label: string; value: string }) {
  return (
    <>
      <dt className="text-faint">{label.charAt(0).toUpperCase() + label.slice(1)}</dt>
      <dd className="truncate">{value}</dd>
    </>
  );
}

function LineageThumb({ id, relation, onOpen }: { id: string; relation: string; onOpen: (asset: Asset) => void }) {
  const { data, isError } = useAsset(id);
  return (
    <li className="w-20">
      <button type="button" disabled={!data} onClick={() => data && onOpen(data)} aria-label={`Open ${data?.title ?? "the file"}`}
              title={data?.title ?? undefined}
              className="block aspect-square w-full overflow-hidden rounded-[var(--radius-frame)] bg-raised enabled:hover:opacity-85">
        {data && pictureOf(data) ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={pictureOf(data)} alt="" className="size-full object-cover" />
        ) : (
          <span className="grid size-full place-items-center text-2xs text-muted">
            {data ? ASSET_KIND[data.kind] ?? data.kind : isError ? "Deleted" : ""}
          </span>
        )}
      </button>
      <p className="mt-1 truncate text-2xs text-faint">{RELATION_LABEL[relation] ?? relation.replace(/_/g, " ")}</p>
    </li>
  );
}
