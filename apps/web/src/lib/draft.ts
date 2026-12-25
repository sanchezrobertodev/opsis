"use client";

import { toast } from "sonner";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { Asset } from "./api";
import { tabStorage } from "./kept";
import type { StudioKind } from "./studioKinds";

export type SlotAsset = { id: string; kind: string; thumb?: string | null; url: string; title?: string | null };
/** A library file as a form's slot keeps it. */
export const slotOf = (a: Asset): SlotAsset => ({ id: a.id, kind: a.kind, thumb: a.thumb_url, url: a.url, title: a.title });

type Draft = {
  modelId?: string;
  mode?: string;
  prompt: string;
  negativePrompt: string;
  /** Params remembered per model, so switching models doesn't lose settings. */
  params: Record<string, Record<string, unknown>>;
  /** Media chosen per role. Roles the current mode lacks are kept but not sent. */
  media: Record<string, SlotAsset[]>;
  takes: number;
  /** Camera moves and cinema look (see DirectorPanel). */
  direction: Record<string, unknown>;
  /** The route each model is pinned to; none or "" picks the cheapest (see ProviderField). */
  routes?: Record<string, string>;
  /** Edit Video: the chosen operation (an op tag such as `restyle`). */
  op?: string;
};

type DraftState = Record<StudioKind, Draft> & {
  set: (studio: StudioKind, patch: Partial<Draft>) => void;
  setParam: (studio: StudioKind, modelId: string, name: string, value: unknown) => void;
  addMedia: (studio: StudioKind, role: string, asset: SlotAsset, max: number) => void;
  removeMedia: (studio: StudioKind, role: string, id: string) => void;
};

const KINDS: StudioKind[] = ["video", "image", "edit", "motion"];

const empty: Draft = { prompt: "", negativePrompt: "", params: {}, media: {}, takes: 1, direction: {} };

export const useDraft = create<DraftState>()(
  persist(
    (set) => ({
      video: empty,
      image: empty,
      edit: empty,
      motion: empty,
      set: (studio, patch) => set((s) => ({ [studio]: { ...s[studio], ...patch } }) as Partial<DraftState>),
      setParam: (studio, modelId, name, value) =>
        set((s) => {
          const d = s[studio];
          return {
            [studio]: { ...d, params: { ...d.params, [modelId]: { ...d.params[modelId], [name]: value } } },
          } as Partial<DraftState>;
        }),
      addMedia: (studio, role, asset, max) =>
        set((s) => {
          const d = s[studio];
          const current = (d.media[role] ?? []).filter((a) => a.id !== asset.id);
          const next = max <= 1 ? [asset] : [...current, asset].slice(-max);
          return { [studio]: { ...d, media: { ...d.media, [role]: next } } } as Partial<DraftState>;
        }),
      removeMedia: (studio, role, id) =>
        set((s) => {
          const d = s[studio];
          return {
            [studio]: { ...d, media: { ...d.media, [role]: (d.media[role] ?? []).filter((a) => a.id !== id) } },
          } as Partial<DraftState>;
        }),
    }),
    {
      name: "studio-drafts",
      version: 3,
      // v2 added `direction`; v3 added the edit and motion studios
      migrate: (persisted) => {
        const s = (persisted ?? {}) as Partial<Record<StudioKind, Partial<Draft>>>;
        return Object.fromEntries(
          KINDS.map((k) => [k, { ...empty, ...s[k], direction: s[k]?.direction ?? {} }]),
        ) as unknown as DraftState;
      },
      storage: tabStorage(),
      partialize: (s) => ({ video: s.video, image: s.image, edit: s.edit, motion: s.motion }),
    },
  ),
);

/** Fills a studio's form from somewhere else (a take, a template, a character), saying `note`. What was being written
 * there is one press away. */
export function fillDraft(studio: StudioKind, patch: Partial<Draft>, note: string) {
  const before = useDraft.getState()[studio];
  useDraft.getState().set(studio, patch);
  toast(note, { action: { label: "Undo", onClick: () => useDraft.setState({ [studio]: before }) }, duration: 10_000 });
}
