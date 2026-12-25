"use client";

import { useQueryClient } from "@tanstack/react-query";
import { LoaderCircle } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { type DragEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ApiError, type Asset } from "@/lib/api";
import { cn } from "@/lib/cn";
import { type AssetFilter, type Removal, useAsset, useAssets, useDeleteAssets, useUploads } from "@/lib/queries";
import { Button, Dialog, LoadFailed, LoadMore, SearchBox, Segmented } from "@/components/ui/controls";
import { SelectButton, SelectionBar, useSelection } from "@/components/ui/Selection";
import { AssetTile, shapeOf } from "./AssetTile";
import { AssetViewer } from "./AssetViewer";
import { UploadButton } from "./LibraryPicker";

const FILTERS = {
  all: { label: "Everything", filter: {} },
  video: { label: "Videos", filter: { kind: "video" } },
  image: { label: "Images", filter: { kind: "image" } },
  audio: { label: "Sounds", filter: { kind: "audio" } },
  models: { label: "3D models", filter: { kind: "model3d" } },
  worlds: { label: "Worlds", filter: { kind: "splat" } },
  uploads: { label: "Uploads", filter: { source: "upload" } },
  favorites: { label: "Favorites", filter: { favorite: true } },
} satisfies Record<string, { label: string; filter: AssetFilter }>;
type FilterKey = keyof typeof FILTERS;
const ROW = 200; // px: how high a picture is before its row is stretched to fill the page

/** Changes the page's address in place, so a reload or a link shows the same; what's empty is left out. */
function go(change: Record<string, string>) {
  const params = new URLSearchParams(window.location.search);
  for (const [key, value] of Object.entries(change)) {
    if (value) params.set(key, value);
    else params.delete(key);
  }
  window.history.replaceState(null, "", params.size ? `?${params}` : window.location.pathname);
}

const openFile = (file: Asset) => go({ asset: file.id });

/** Every file: filtered, searched, uploaded here or dropped on the page. `/library?asset=<id>` opens one. */
export function Library() {
  const params = useSearchParams();
  const show = params.get("show") ?? "";
  const key = Object.hasOwn(FILTERS, show) ? (show as FilterKey) : "all";
  const q = params.get("q") ?? "";
  const query = useAssets({ ...FILTERS[key].filter, q: q || undefined });
  const { data, isLoading, error, refetch, isPlaceholderData } = query;
  const items = data?.items ?? [];

  const openId = params.get("asset") ?? undefined;
  const linked = useAsset(openId);
  const open = openId ? items.find((a) => a.id === openId) ?? linked.data ?? null : null;
  const gone = linked.error instanceof ApiError && [404, 422].includes(linked.error.status);
  useEffect(() => {
    if (!gone) return;
    toast.error("That file isn't in your library any more.");
    go({ asset: "" });
  }, [gone]);

  const uploads = useUploads();
  async function add(files: File[]) {
    const sent = await uploads.send(files);
    if (sent.length) toast(`Added ${sent.length} file${sent.length === 1 ? "" : "s"} to your library`);
  }

  const selection = useSelection();
  const [confirming, setConfirming] = useState(false);
  const removal = useDeleteAssets();
  const picked = items.filter((a) => selection.picked.has(a.id)).map((a) => a.id);

  function removePicked() {
    removal.mutate(picked, {
      onSuccess: (r) => {
        setConfirming(false);
        selection.stop();
        report(r);
      },
      onError: (e) => toast.error(e instanceof Error ? e.message : "Could not delete the files"),
    });
  }

  return (
    <DropArea onFiles={(files) => void add(files)}>
      <div className="mb-6 flex flex-wrap items-center gap-3">
        <SearchBox label="Search your library" placeholder="Search by name, character, prompt or tag" value={q}
                   onSearch={(text) => go({ q: text })} className="w-full sm:w-72" />
        <UploadButton uploads={uploads} multiple onFiles={(files) => void add(files)} className="h-9" />
        <div className="w-full max-w-3xl">
          <Segmented
            label="Show"
            value={key}
            options={Object.keys(FILTERS) as FilterKey[]}
            render={(k) => FILTERS[k].label}
            onChange={(k) => go({ show: k === "all" ? "" : k })}
          />
        </div>
        {key === "models" && items.length > 0 && <RedrawModels />}
        {items.length > 0 && !selection.selecting && (
          <div className="ml-auto">
            <SelectButton onClick={selection.start} />
          </div>
        )}
      </div>
      {selection.selecting && items.length > 0 && (
        <SelectionBar
          count={picked.length}
          selectable={items.length}
          more={!!data?.next_cursor}
          onAll={() => selection.set(items.map((a) => a.id))}
          onNone={() => selection.set([])}
          onDelete={() => setConfirming(true)}
          onDone={selection.stop}
        />
      )}

      {isLoading ? null : error && !data ? <LoadFailed what="your library" error={error} retry={refetch} /> : items.length === 0 ? (
        <div className="mt-20 max-w-sm">
          <p className="type-title text-xl">{q ? "Nothing found" : "Nothing here yet"}</p>
          <p className="mt-2 text-sm leading-relaxed text-muted">
            {q ? `No ${key === "all" ? "file" : "file under " + FILTERS[key].label} has “${q}” in its name, prompt or tags.`
              : key === "favorites"
              ? "Star a take to keep it here."
              : "Generated takes and uploaded files collect here automatically. You can drop files anywhere on this page."}
          </p>
        </div>
      ) : (
        // rows of one height, newest first: each tile takes width by its shape, and the last row keeps its size
        <ul className={cn("flex flex-wrap gap-3 after:grow-[999999] after:content-['']", isPlaceholderData && "opacity-50")}>
          {items.map((a) => (
            <li key={a.id} style={{ flexGrow: shapeOf(a), flexBasis: `${shapeOf(a) * ROW + 12}px` }}>
              <AssetTile
                asset={a}
                onOpen={openFile}
                selecting={selection.selecting}
                selected={selection.picked.has(a.id)}
                onToggle={selection.toggle}
              />
            </li>
          ))}
        </ul>
      )}
      <LoadMore query={query} />

      <AssetViewer asset={open} onClose={() => go({ asset: "" })} onOpen={openFile} />
      <Dialog
        open={confirming}
        onClose={() => setConfirming(false)}
        title={`Delete ${picked.length} file${picked.length === 1 ? "" : "s"}?`}
        footer={
          <>
            <Button tone="ghost" onClick={() => setConfirming(false)}>
              Keep them
            </Button>
            <Button tone="danger" onClick={removePicked} disabled={removal.isPending || picked.length === 0}>
              {removal.isPending ? "Deleting…" : `Delete ${picked.length}`}
            </Button>
          </>
        }
      >
        They leave your library and are deleted from disk. This can&apos;t be undone. Files a character, a film or a
        take still rendering uses are kept.
      </Dialog>
    </DropArea>
  );
}

/** The page, taking files dropped anywhere on it. */
function DropArea({ onFiles, children }: { onFiles: (files: File[]) => void; children: ReactNode }) {
  const [dropping, setDropping] = useState(false);
  const mine = useRef(false); // a drag that began on this page: the browser offers its picture as a file too
  const incoming = (e: DragEvent) => !mine.current && e.dataTransfer.types.includes("Files");
  return (
    <div
      className="relative h-full"
      onDragStart={() => { mine.current = true; }}
      onDragEnd={() => { mine.current = false; }}
      onDragOver={(e) => {
        if (!incoming(e)) return;
        e.preventDefault();
        setDropping(true);
      }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDropping(false); }}
      onDrop={(e) => {
        if (!incoming(e)) return;
        e.preventDefault();
        setDropping(false);
        onFiles([...e.dataTransfer.files]);
      }}
    >
      <div className="h-full overflow-y-auto p-6 scrollbar-quiet">{children}</div>
      {dropping && (
        <p className="type-title pointer-events-none absolute inset-3 z-10 grid place-items-center rounded-[var(--radius-panel)] border-2 border-dashed border-tungsten bg-bay/80 text-xl">
          Drop to add to your library
        </p>
      )}
    </div>
  );
}

function report(r: Removal) {
  if (r.deleted) toast(`Deleted ${r.deleted} file${r.deleted === 1 ? "" : "s"}`);
  if (r.kept.length) toast(`${r.kept.length === 1 ? "One was" : "Some were"} kept: ${r.kept.join(" ")}`);
  if (r.failed.length) toast.error(`${r.failed.length} couldn't be deleted: ${r.failed[0]}`);
}

/** The library can't draw 3D files, so the browser redraws their pictures, e.g. after the lighting changed. */
function RedrawModels() {
  const qc = useQueryClient();
  const [progress, setProgress] = useState<[number, number] | null>(null);
  async function redraw() {
    setProgress([0, 0]);
    try {
      const { redrawModelThumbnails } = await import("@/lib/thumbs"); // three.js loads only for this button
      const { redrawn, failed } = await redrawModelThumbnails((done, total) => setProgress([done, total]));
      if (failed) toast.error(`Redrew ${redrawn} pictures; ${failed} model${failed > 1 ? "s" : ""} wouldn't load`);
      else toast.success(`Redrew ${redrawn} picture${redrawn === 1 ? "" : "s"}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Couldn't list your models");
    } finally {
      setProgress(null);
      void qc.invalidateQueries({ queryKey: ["assets"] });
    }
  }
  return (
    <Button size="sm" onClick={() => void redraw()} disabled={progress !== null}
            title="Draw every model's picture again with the current lighting">
      {progress ? <><LoaderCircle className="size-4 animate-spin" aria-hidden /> {progress[0]} of {progress[1] || "…"}</>
        : "Redraw pictures"}
    </Button>
  );
}
