"use client";

import { useMemo, useState } from "react";
import { toast } from "sonner";
import { type Asset, isActive, viaName } from "@/lib/api";
import { type Removal, useDeleteGenerations, useGenerations, useRegistry } from "@/lib/queries";
import { KINDS, modelFor, modelName, modelsFor, type StudioKind } from "@/lib/studioKinds";
import { AssetViewer } from "@/components/library/AssetViewer";
import { TakeCard } from "@/components/takes/TakeCard";
import { Button, Dialog, LoadFailed, LoadMore } from "@/components/ui/controls";
import { SelectButton, SelectionBar, useSelection } from "@/components/ui/Selection";
import { CreatePanel } from "./CreatePanel";

const EMPTY: Record<StudioKind, string> = {
  video: "Describe a shot on the left and press Generate. Each take lands here while it renders, then plays in place.",
  image: "Describe a frame on the left and press Generate. Use the results as start frames, references or characters.",
  edit: "Pick a clip and what to do with it on the left. The edited version lands here; the original stays untouched.",
  motion: "Add a character image and a clip whose movement it should copy. The result lands here.",
};

/**
 * A studio page: the Create form on the left, its takes on the right. `ops` narrows the models and modes
 * (Edit video passes the chosen operation); `header` opens the form and scrolls with it.
 */
export function CreateStudio({
  studio,
  ops,
  header,
}: {
  studio: StudioKind;
  ops?: string[];
  header?: React.ReactNode;
}) {
  const kind = KINDS[studio];
  const { data: registry, error, refetch } = useRegistry();
  // Create video/image list every take of their type; Edit and Motion only takes from their own ops.
  const takes = useGenerations(kind.output, studio === "video" || studio === "image" ? undefined : kind.ops);
  const { data: gens, isLoading } = takes;
  const [open, setOpen] = useState<Asset | null>(null);
  const selection = useSelection();
  const [confirming, setConfirming] = useState(false);
  const removal = useDeleteGenerations();

  const models = useMemo(() => modelsFor(registry?.models ?? [], studio, ops), [registry, studio, ops]);
  const registered = registry?.models ?? [];
  const items = gens?.items ?? [];
  // Take numbers count up from the oldest generation in view, like a shooting log.
  const total = items.length;
  // a take still rendering can't be deleted, so it can't be picked either
  const selectable = items.filter((g) => !isActive(g.status) && !g.held).map((g) => g.id);
  const picked = selectable.filter((id) => selection.picked.has(id));

  function removePicked() {
    removal.mutate(picked, {
      onSuccess: (r) => {
        setConfirming(false);
        selection.stop();
        report(r);
      },
      onError: (e) => toast.error(e instanceof Error ? e.message : "Could not delete the takes"),
    });
  }

  return (
    // a phone stacks the form over the takes and scrolls the page; wider screens scroll each side
    <div className="flex h-full min-h-0 flex-col max-md:overflow-y-auto md:flex-row">
      <aside className="m-3 flex shrink-0 flex-col overflow-hidden glass rounded-2xl border border-line-soft md:mr-0 md:w-[min(400px,calc(100%-1.5rem))]">
        <div className="min-h-0 flex-1">
          {error && !registry ? (
            <div className="p-5"><LoadFailed what="the models" error={error} retry={refetch} className="mt-0" /></div>
          ) : models.length === 0 && registry ? (
            <div className="p-5 text-sm text-muted">No model in the registry does this yet.</div>
          ) : (
            <CreatePanel studio={studio} models={models} ops={ops} header={header} />
          )}
        </div>
      </aside>

      <section aria-label="Takes" className="min-w-0 flex-1 p-6 scrollbar-quiet md:overflow-y-auto">
        {isLoading ? null : takes.error && !gens ? (
          <LoadFailed what="your takes" error={takes.error} retry={takes.refetch} className="mx-auto mt-24" />
        ) : items.length === 0 ? (
          <div className="mx-auto mt-24 max-w-sm text-center">
            <p className="type-title text-xl">No takes yet</p>
            <p className="mt-2 text-sm leading-relaxed text-muted">{EMPTY[studio]}</p>
          </div>
        ) : (
          <>
            {selection.selecting ? (
              <SelectionBar
                count={picked.length}
                selectable={selectable.length}
                more={!!gens?.next_cursor}
                onAll={() => selection.set(selectable)}
                onNone={() => selection.set([])}
                onDelete={() => setConfirming(true)}
                onDone={selection.stop}
              />
            ) : (
              <div className="mb-4 flex items-center justify-between gap-3">
                <p className="tabular text-xs text-muted">
                  {total}{gens?.next_cursor ? "+" : ""} take{total === 1 ? "" : "s"}
                </p>
                <SelectButton onClick={selection.start} />
              </div>
            )}
            <div className="grid grid-cols-[repeat(auto-fill,minmax(min(300px,100%),1fr))] items-start gap-4">
              {items.map((g, i) => (
                <TakeCard
                  key={g.id}
                  gen={g}
                  studio={studio}
                  takeNumber={total - i}
                  modelName={viaName(g, modelName(registered, g.model_id))}
                  modelFamily={modelFor(registered, g.model_id)?.family}
                  onOpen={setOpen}
                  selecting={selection.selecting}
                  selected={selection.picked.has(g.id)}
                  onToggle={() => selection.toggle(g.id)}
                />
              ))}
            </div>
            <LoadMore query={takes} />
          </>
        )}
      </section>

      <Dialog
        open={confirming}
        onClose={() => setConfirming(false)}
        title={`Delete ${picked.length} take${picked.length === 1 ? "" : "s"}?`}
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
        They leave your history and their files are deleted from disk. This can&apos;t be undone. What they cost stays
        in your spending records, and files a character or a film still uses are kept.
      </Dialog>

      <AssetViewer asset={open} onClose={() => setOpen(null)} onOpen={setOpen} />
    </div>
  );
}

function report(r: Removal) {
  if (r.deleted) {
    const kept = r.kept.length ? `. Kept what ${r.kept.join(", ")} uses.` : "";
    toast(`Deleted ${r.deleted} take${r.deleted === 1 ? "" : "s"}${kept}`);
  }
  if (r.failed.length) toast.error(`${r.failed.length} couldn't be deleted: ${r.failed[0]}`);
}
