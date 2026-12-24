"use client";

import { BookOpen, Clapperboard, Film, type LucideIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import type { Asset } from "@/lib/api";
import { useAddToFilm, useProjects } from "@/lib/cinema";
import { trackOf, TRACKS } from "@/lib/cut";
import { slotOf, useDraft } from "@/lib/draft";
import { useKept } from "@/lib/kept";
import { useTemplates, useTemplateStart } from "@/lib/presets";
import { useContinueFromLastFrame, useModel, usePatchAsset } from "@/lib/queries";
import { STUDIOS } from "@/lib/studios";
import { useReferenceShot } from "@/components/characters/MakePanels";
import type { LipsyncForm } from "@/components/lipsync/Lipsync";
import { NOTHING } from "@/components/swap/MaskEditor";
import type { SwapForm } from "@/components/swap/Swap";
import { Dialog } from "@/components/ui/controls";

type Place = { id: string; icon: LucideIcon; name: string; hint: string; go: () => unknown };

/** What can be used somewhere else: a picture, a clip or a sound. */
export const usable = (asset: Asset) => ["image", "video", "audio"].includes(asset.kind);

/** Everywhere a picture, clip or sound can go next: a studio's form or a template's, which opens with it, or a film, which
 * is saved with it. `onUsed` closes what this was opened from. */
export function UseIn({ asset, open, onClose, onUsed }: {
  asset: Asset; open: boolean; onClose: () => void; onUsed?: () => void;
}) {
  return (
    <Dialog open={open} onClose={onClose} title={`Use this ${{ image: "picture", video: "clip" }[asset.kind as string] ?? "sound"} in…`} wide>
      <Places asset={asset} onUsed={() => { onClose(); onUsed?.(); }} />
    </Dialog>
  );
}

function Places({ asset, onUsed }: { asset: Asset; onUsed: () => void }) {
  const router = useRouter();
  const { addMedia, set: setDraft } = useDraft.getState();
  const reference = useReferenceShot();
  const { data: drawing } = useModel(reference.model?.id);
  const lastFrame = useContinueFromLastFrame();
  const patch = usePatchAsset();
  const [, setSwap] = useKept<Partial<SwapForm>>("swap", {});
  const [, setLipsync] = useKept<Partial<LipsyncForm>>("lipsync", {});
  const { data: templates } = useTemplates();
  const [, setTemplate] = useTemplateStart();
  const { data: films } = useProjects();
  const add = useAddToFilm();
  const file = slotOf(asset);
  const wrong = (e: unknown) => toast.error(e instanceof Error ? e.message : "That didn't work");

  /** A studio whose form `put` fills. */
  function studio(slug: string, hint: string, put: () => unknown): Place {
    const { name, icon, href } = STUDIOS.find((s) => s.slug === slug)!;
    return { id: slug, name, icon, hint, go: () => { put(); onUsed(); router.push(href); } };
  }
  const speaks = (hint: string) => studio("lipsync", hint, () =>
    setLipsync((f) => ({ ...f, who: [file], character: null, voice: f.character ? undefined : f.voice, models: null, runId: null })));

  const studios: Place[] = asset.kind === "image" ? [
    studio("create-video", "The clip starts on it", () => {
      addMedia("video", "start_image", file, 1);
      setDraft("video", { mode: "i2v" });
    }),
    ...(reference.model && reference.mode ? [studio("create-image", "A reference for new pictures", () => {
      const slot = drawing?.modes.find((m) => m.id === reference.mode!.id)?.medias.find((m) => m.role === "image_references");
      addMedia("image", "image_references", file, slot?.max ?? 1);
      setDraft("image", { modelId: reference.model!.id, mode: reference.mode!.id });
    })] : []),
    studio("motion-transfer", "Who’s in it moves like someone in a clip", () => addMedia("motion", "character_image", file, 1)),
    speaks("Who’s in it says your words"),
  ] : asset.kind === "video" ? [
    { id: "next", icon: Clapperboard, name: "Create video", hint: "What happens next, from its last frame",
      go: () => lastFrame.run(asset.id).then(() => { onUsed(); router.push("/create/video"); }, wrong) },
    studio("edit", "Restyle it, or change what’s in it", () => addMedia("edit", "input_video", file, 1)),
    studio("swap", "Replace or remove one thing in it", () => setSwap((f) => ({ ...f, clip: [file], selection: NOTHING }))),
    studio("motion-transfer", "Someone else moves like this", () => {
      patch.mutate({ id: asset.id, add_tags: ["driving"] });
      addMedia("motion", "driving_video", file, 1);
    }),
    speaks("The mouths in it follow new words"),
  ] : [
    studio("lipsync", "Someone says this recording", () => setLipsync((f) => ({ ...f, speech: "recording", recording: [file] }))),
  ];

  const stories = (templates ?? []).flatMap((t): Place[] => {
    const input = t.inputs.find((i) => i.kind === asset.kind);
    return input ? [{ id: t.id, icon: BookOpen, name: t.name, hint: input.label.replace(/^Or (.)/, (_, c: string) => c.toUpperCase()), go: () => {
      setTemplate({ id: t.id, key: input.key, asset: file });
      onUsed();
      router.push("/templates");
    } }] : [];
  });

  const track = TRACKS.find((t) => t.id === trackOf(asset))!.label.toLowerCase();
  const inFilms = (films ?? []).map((p): Place => ({
    id: p.id, icon: Film, name: p.title,
    hint: asset.kind === "audio" ? `On its ${track} track` : asset.kind === "video" ? "A new shot at the end" : "A new shot that opens on it",
    // it's done there, so you stay here: several can go into a film one after another
    go: () => add.mutateAsync({ id: p.id, asset }).then(() => {
      onUsed();
      toast.success(`Added to ${p.title}`, {
        action: { label: "Open the film", onClick: () => router.push(`/cinema/${p.id}`) }, duration: 10_000 });
    }, wrong),
  }));

  return (
    <div className="flex max-h-[65vh] flex-col gap-5 overflow-y-auto pr-1 scrollbar-quiet">
      {([["Studios", studios], ["Templates", stories], ["Films", inFilms]] as const).map(([title, places]) => places.length > 0 && (
        <section key={title} aria-label={title} className="flex flex-col gap-2">
          <h3 className="text-xs text-muted">{title}</h3>
          <ul className="grid gap-1.5 sm:grid-cols-2">
            {places.map((p) => (
              <li key={p.id}>
                <button type="button" onClick={() => void p.go()} disabled={add.isPending || lastFrame.isPending}
                        className="flex h-full w-full items-start gap-3 rounded-[var(--radius-control)] border border-line-soft px-3 py-2 text-left hover:border-tungsten/50 disabled:opacity-45">
                  <p.icon className="mt-0.5 size-4 shrink-0 text-tungsten" aria-hidden />
                  <span className="min-w-0">
                    <span className="block truncate text-sm text-chalk">{p.name}</span>
                    <span className="block text-2xs text-faint">{p.hint}</span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
