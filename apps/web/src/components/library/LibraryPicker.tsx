"use client";

import { AudioLines, LoaderCircle, Upload } from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { type Asset, ASSET_KIND, pictureOf } from "@/lib/api";
import { cn, seconds } from "@/lib/cn";
import { type AssetFilter, useAssets, useUploads } from "@/lib/queries";
import { Button, type ButtonProps, Dialog, LoadFailed, LoadMore, SearchBox, Segmented } from "@/components/ui/controls";

/** What the file chooser offers for each kind of file the library takes. */
const FILES: Record<string, string> = {
  image: "image/*", video: "video/*", audio: "audio/*", model3d: ".glb", splat: ".spz,.ply",
};

/** Picks files on this device to send to the library, and says how far they are. */
export function UploadButton({ uploads: { left, fraction }, kinds = Object.keys(FILES), multiple, onFiles, ...button }: ButtonProps & {
  uploads: Pick<ReturnType<typeof useUploads>, "left" | "fraction">; kinds?: string[]; multiple?: boolean;
  onFiles: (files: File[]) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <Button type="button" size="sm" {...button} disabled={left > 0} onClick={() => input.current?.click()}>
        {left > 0 ? <LoaderCircle className="size-4 animate-spin" aria-hidden /> : <Upload className="size-4" aria-hidden />}
        <span className="tabular">
          {left > 0 ? `Uploading${left > 1 ? ` ${left} files` : ""}, ${Math.round(fraction * 100)}%` : "Upload"}
        </span>
      </Button>
      <input ref={input} type="file" hidden multiple={multiple} aria-label="Files to upload"
             accept={kinds.map((k) => FILES[k]).join(",")}
             onChange={(e) => {
               const files = [...(e.target.files ?? [])];
               e.target.value = "";
               if (files.length) onFiles(files);
             }} />
    </>
  );
}

type ListProps = {
  kinds: string[];
  tag?: string;
  /** Where several can be chosen: the ones that are. */
  picked?: string[];
  hide?: (a: Asset) => boolean;
  /** Offers to send a file from this device too, which picks it. */
  upload?: boolean;
  empty?: ReactNode;
  disabled?: boolean;
  onPick: (a: Asset) => void;
};

/** The library to pick from, searched, newest first: a grid with names, or a list where only sounds will do. */
export function LibraryList({ kinds, tag, picked, hide, upload, empty, disabled, onPick }: ListProps) {
  const [q, setQ] = useState("");
  const uploads = useUploads();
  const query = useAssets({ kind: only(kinds), tag, q: q || undefined });
  const items = (query.data?.items ?? []).filter((a) => kinds.includes(a.kind) && !hide?.(a));
  const shown = useRef(false); // a file that arrives after the list was closed is only kept, not picked
  useEffect(() => {
    shown.current = true;
    return () => { shown.current = false; };
  }, []);

  async function send(files: File[]) {
    const [asset] = await uploads.send(files);
    if (!asset || !shown.current) return;
    if (kinds.includes(asset.kind)) onPick(asset);
    else toast.error(`It's in your library now, but this takes ${kinds.map((k) => (ASSET_KIND[k] ?? k).toLowerCase()).join(" or ")} files.`);
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="flex gap-2">
        <SearchBox label="Search your library" placeholder="Search by name, character, prompt or tag" value={q} onSearch={setQ} className="flex-1" />
        {upload && <UploadButton uploads={uploads} kinds={kinds} onFiles={(files) => void send(files)} className="h-9" />}
      </div>
      {query.isLoading ? <p>Loading your library…</p>
        : query.error && !query.data ? <LoadFailed what="your library" error={query.error} retry={query.refetch} className="mt-2" />
        : !items.length ? <p>{q ? `Nothing in your library matches “${q}”.` : empty ?? "Nothing here yet. Upload a file or generate one first."}</p>
        : only(kinds) === "audio" ? (
          <ul className="flex max-h-[50vh] flex-col gap-1 overflow-y-auto scrollbar-quiet">
            {items.map((a) => (
              <li key={a.id}>
                <button type="button" onClick={() => onPick(a)} disabled={disabled} aria-pressed={picked?.includes(a.id)}
                        className={cn("flex w-full items-center gap-2 rounded-[var(--radius-control)] px-2 py-1.5 text-left text-xs text-muted hover:bg-raised hover:text-chalk",
                                      picked?.includes(a.id) && "bg-select text-chalk")}>
                  <AudioLines className="size-3.5 shrink-0" aria-hidden />
                  <span className="min-w-0 flex-1 truncate">{a.title || "Sound"}</span>
                  <span className="tabular text-2xs text-faint">{seconds(a.duration_ms)}</span>
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <ul className="grid max-h-[50vh] grid-cols-3 gap-2 overflow-y-auto p-1 scrollbar-quiet sm:grid-cols-4">
            {items.map((a) => (
              <li key={a.id}>
                <button type="button" onClick={() => onPick(a)} disabled={disabled} aria-pressed={picked?.includes(a.id)}
                        title={a.title ?? undefined} className="group flex w-full flex-col gap-1 text-left disabled:opacity-45">
                  <span className={cn("relative grid aspect-square w-full place-items-center overflow-hidden rounded-[var(--radius-frame)] bg-raised text-2xs text-muted group-hover:opacity-85",
                                      picked?.includes(a.id) && "ring-2 ring-tungsten ring-offset-2 ring-offset-panel")}>
                    {pictureOf(a) ? (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img src={pictureOf(a)} alt="" loading="lazy" className="size-full object-cover" />
                    ) : ASSET_KIND[a.kind] ?? a.kind}
                    {a.duration_ms ? (
                      <span className="tabular absolute right-1 bottom-1 rounded-[3px] bg-black/70 px-1 text-chalk">{seconds(a.duration_ms)}</span>
                    ) : null}
                  </span>
                  <span className="line-clamp-2 text-2xs break-words text-muted group-hover:text-chalk">{a.title || "Untitled"}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      <LoadMore query={query} />
    </div>
  );
}

/** The one kind asked for, which the server can filter by; with several, the list leaves out the rest itself. */
const only = (kinds: string[]) => (kinds.length === 1 ? (kinds[0] as AssetFilter["kind"]) : undefined);

/** A list that starts on the files kept for this use (e.g. saved movement clips), when there are any. */
function TaggedFirst({ library, ...list }: ListProps & { library: { tag: string; label: string } }) {
  const [scope, setScope] = useState<"tagged" | "all">("tagged");
  const { data, isLoading } = useAssets({ kind: only(list.kinds), tag: library.tag });
  if (isLoading) return <p>Loading your library…</p>;
  if (!data?.items.length) return <LibraryList {...list} />;
  return (
    <div className="flex flex-col gap-3">
      <div className="max-w-xs">
        <Segmented label="Show" value={scope} options={["tagged", "all"] as const} onChange={setScope}
                   render={(v) => (v === "tagged" ? library.label : "Everything")} />
      </div>
      <LibraryList {...list} tag={scope === "tagged" ? library.tag : undefined} />
    </div>
  );
}

/** Picks a file from the library. Where several can be chosen (`picked`) it stays open and marks them. */
export function LibraryPicker({ open, onClose, library, ...list }: ListProps & {
  open: boolean; onClose: () => void;
  /** A tagged part of the library to show first. */
  library?: { tag: string; label: string };
}) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Choose from your library"
      wide
      footer={
        list.picked && (
          <Button type="button" tone="primary" onClick={onClose}>
            Done{list.picked.length ? `, ${list.picked.length} chosen` : ""}
          </Button>
        )
      }
    >
      {library ? <TaggedFirst library={library} {...list} /> : <LibraryList {...list} />}
    </Dialog>
  );
}
