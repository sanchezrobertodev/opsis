"use client";

import { keepPreviousData, type QueryClient, useInfiniteQuery, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { engineOf, lengthsOf } from "./cut";
import { slotOf, useDraft } from "./draft";
import { useSteady } from "./hooks";
import { flat, type Paged, withTop } from "./paged";
import { api, API_URL, ApiError, isActive, refused, unwrap, type Asset, type Generation } from "./api";
import { modelFor, modelForPicture } from "./studioKinds";

export const keys = {
  registry: ["registry"] as const,
  model: (id: string) => ["model", id] as const,
  generations: (outputType: string) => ["generations", outputType] as const,
  assets: (filter: AssetFilter) => ["assets", filter] as const,
  asset: (id: string) => ["asset", id] as const,
  lineage: (id: string) => ["lineage", id] as const,
  budget: ["budget"] as const,
  health: ["health"] as const,
  auth: ["auth"] as const,
  claude: ["claude"] as const,
};

/** Asks for every price on screen again (their keys end in "estimate"): the models, the caps or the mode changed. */
export const refreshPrices = (qc: QueryClient) =>
  void qc.invalidateQueries({ predicate: (q) => String(q.queryKey[0]).endsWith("estimate") });

export type AssetFilter = {
  kind?: "video" | "image" | "audio" | "model3d" | "splat";
  source?: "upload" | "generation";
  favorite?: boolean;
  tag?: string;
  projection?: "equirectangular";
  /** Words to find in the name, the prompt, the uploaded file's name or the tags. */
  q?: string;
};

export function useRegistry() {
  return useQuery({
    queryKey: keys.registry,
    queryFn: () => unwrap(api.GET("/registry")),
    staleTime: 60_000,
  });
}

/** The Claude model each kind of call uses and a typical call's live price, for the buttons that make one. */
export function useClaudeCalls() {
  return useQuery({
    queryKey: keys.claude,
    queryFn: () => unwrap(api.GET("/llm/calls")),
    staleTime: 60_000,
  });
}

export function useModel(id: string | undefined) {
  return useQuery({
    queryKey: keys.model(id ?? ""),
    queryFn: () => unwrap(api.GET("/registry/models/{model_id}", { params: { path: { model_id: id! } } })),
    enabled: Boolean(id),
    staleTime: 60_000,
  });
}

/** The lengths a model films. A studio model (Cinema Studio) takes any length and its engine rounds that to one of its
 * own, so there they're the engine's. */
export function useLengths(modelId: string | undefined, params: Record<string, unknown> | undefined): number[] {
  const { data: model } = useModel(modelId);
  const engine = engineOf(model?.virtual, params);
  const { data: base } = useModel(engine && Object.values(engine.modes)[0]?.split("/")[0]);
  const films = engine ? base : model;
  return useMemo(() => lengthsOf(films), [films]);
}

// Lists load a page at a time (`fetchNextPage` for older ones); `data` is every page loaded so far, as one page.
const paged = {
  initialPageParam: null as string | null,
  getNextPageParam: (last: { next_cursor?: string | null }) => last.next_cursor ?? null,
};

export function useGenerations(outputType: "video" | "image", ops?: string[]) {
  const opsParam = ops?.length ? ops.join(",") : undefined;
  return useInfiniteQuery({
    queryKey: [...keys.generations(outputType), opsParam ?? ""],
    queryFn: ({ pageParam }) => unwrap(api.GET("/generations", {
      params: { query: { output_type: outputType, ops: opsParam, limit: 60, cursor: pageParam ?? undefined } } })),
    ...paged,
    select: flat,
  });
}

const rendering = (d: Paged<Generation>) => flat(d).items.filter((g) => isActive(g.status)).length;

const RENDERING = [...keys.generations("active"), ""];

/** How many takes are rendering now. */
export function useRendering(): number {
  const { data } = useInfiniteQuery({
    queryKey: RENDERING,
    queryFn: () => unwrap(api.GET("/generations", { params: { query: { status: "active", limit: 100 } } })),
    ...paged,
    select: rendering,
  });
  return data ?? 0;
}

export function useAssets(filter: AssetFilter) {
  return useInfiniteQuery({
    queryKey: keys.assets(filter),
    queryFn: ({ pageParam }) =>
      unwrap(api.GET("/assets", { params: { query: { ...filter, limit: 120, cursor: pageParam ?? undefined } } })),
    ...paged,
    select: flat,
    placeholderData: keepPreviousData, // another search or filter keeps the last answer up until its own is in
  });
}

export function useAsset(id: string | undefined) {
  return useQuery({
    queryKey: keys.asset(id ?? ""),
    queryFn: () => unwrap(api.GET("/assets/{asset_id}", { params: { path: { asset_id: id! } } })),
    enabled: Boolean(id),
  });
}

const byId = (results: { data?: Asset }[]) => new Map(results.flatMap((r) => (r.data ? [[r.data.id, r.data] as const] : [])));

/** Several files by id, each kept like any asset; one that isn't there is left out. */
export function useAssetsById(wanted: string[]) {
  const ids = useSteady(wanted);
  const queries = useMemo(() => ids.map((id) => ({
    queryKey: keys.asset(id),
    queryFn: () => unwrap(api.GET("/assets/{asset_id}", { params: { path: { asset_id: id } } })),
    staleTime: 60_000,
  })), [ids]);
  return useQueries({ queries, combine: byId }); // the same function each time, so the map changes only with its files
}

export function useLineage(id: string | undefined) {
  return useQuery({
    queryKey: keys.lineage(id ?? ""),
    queryFn: () => unwrap(api.GET("/assets/{asset_id}/lineage", { params: { path: { asset_id: id! } } })),
    enabled: Boolean(id),
  });
}

export function useBudget() {
  return useQuery({ queryKey: keys.budget, queryFn: () => unwrap(api.GET("/budget")) });
}

/** What's left on each provider account (the server keeps free reads for a minute). */
export function useBalances() {
  return useQuery({ queryKey: ["balances"], queryFn: () => unwrap(api.GET("/budget/balances")), staleTime: 60_000 });
}

export function useHealth() {
  return useQuery({
    queryKey: keys.health,
    queryFn: async () => {
      const health = await unwrap(api.GET("/health"));
      // without the access token it answers only whether the studio is up
      if (!("database" in health)) {
        refused(401);
        throw new ApiError(401, health);
      }
      return health;
    },
    refetchInterval: 30_000,
  });
}

export type CreateBody = {
  model_id: string;
  mode: string;
  prompt: string;
  negative_prompt?: string | null;
  params: Record<string, unknown>;
  media: { role: string; asset_id: string }[];
  route_policy?: string;
  direction?: Record<string, unknown> | null;
  confirm_cost_usd?: number | null;
  group_id?: string | null;
};

/** One generation, polled until it settles (for tools that wait on a single job, like a selection). */
export function useGeneration(id: string | undefined) {
  return useQuery({
    queryKey: ["generation", id],
    queryFn: () => unwrap(api.GET("/generations/{generation_id}", { params: { path: { generation_id: id! } } })),
    enabled: Boolean(id),
    refetchInterval: (q) => (q.state.data && !isActive(q.state.data.status) ? false : 1000),
  });
}

export function useCreateGeneration() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateBody) =>
      unwrap(
        api.POST("/generations", {
          body: { route_policy: "cheapest_healthy", ...body },
          headers: { "Idempotency-Key": crypto.randomUUID() },
        }),
      ),
    onSuccess: (gen) => {
      prependGeneration(qc, gen);
    },
  });
}

export function useCancelGeneration() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(api.POST("/generations/{generation_id}/cancel", { params: { path: { generation_id: id } } })),
    onSuccess: (gen) => patchGeneration(qc, gen.id, gen),
  });
}

/** Shows the file in this computer's file manager (only when `/health` says `reveal_files`). */
export function useRevealAsset() {
  return useMutation({
    mutationFn: (id: string) => unwrap(api.POST("/assets/{asset_id}/reveal", { params: { path: { asset_id: id } } })),
  });
}

/** Removes a take from history and its files from disk; the answer lists outputs kept because something uses them. */
export function useDeleteGeneration() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(api.DELETE("/generations/{generation_id}", { params: { path: { generation_id: id } } })),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["generations"] });
      qc.invalidateQueries({ queryKey: ["assets"] });
    },
  });
}

/** What deleting several at once did: how many went, what was kept and why, and what failed. */
export type Removal = { deleted: number; kept: string[]; failed: string[] };

function settle(results: PromiseSettledResult<string[]>[], keptOn409: boolean): Removal {
  const out: Removal = { deleted: 0, kept: [], failed: [] };
  for (const r of results) {
    if (r.status === "fulfilled") {
      out.deleted += 1;
      out.kept.push(...r.value);
    } else if (keptOn409 && r.reason instanceof ApiError && r.reason.status === 409) {
      out.kept.push(r.reason.message);
    } else {
      out.failed.push(r.reason instanceof Error ? r.reason.message : String(r.reason));
    }
  }
  return { ...out, kept: [...new Set(out.kept)] };
}

/** Deletes several takes; `kept` names what still uses outputs that stayed. */
export function useDeleteGenerations() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (ids: string[]) =>
      settle(await Promise.allSettled(ids.map((id) =>
        unwrap(api.DELETE("/generations/{generation_id}", { params: { path: { generation_id: id } } })).then((r) => r.kept),
      )), false),
    onSettled: () => {
      for (const key of ["generations", "assets", "takes"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
}

/** Deletes several library files; `kept` has the reason for each one something still uses. */
export function useDeleteAssets() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (ids: string[]) =>
      settle(await Promise.allSettled(ids.map((id) =>
        unwrap(api.DELETE("/assets/{asset_id}", { params: { path: { asset_id: id } } })).then(() => []),
      )), true),
    onSettled: () => {
      for (const key of ["generations", "assets", "takes"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
}

/** Deletes takes with their files, then single files, as one answer (leave out files of the takes given). */
export function useRemove() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ generations = [], assets = [] }: { generations?: string[]; assets?: string[] }) => {
      const takes = settle(await Promise.allSettled(generations.map((id) =>
        unwrap(api.DELETE("/generations/{generation_id}", { params: { path: { generation_id: id } } }))
          .then((r) => r.kept.map((what) => `Kept a file ${what} uses.`)),
      )), false);
      const files = settle(await Promise.allSettled(assets.map((id) =>
        unwrap(api.DELETE("/assets/{asset_id}", { params: { path: { asset_id: id } } })).then(() => []),
      )), true);
      return { deleted: takes.deleted + files.deleted, kept: [...takes.kept, ...files.kept],
               failed: [...takes.failed, ...files.failed] } satisfies Removal;
    },
    onSettled: () => {
      for (const key of ["generations", "assets", "takes"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
}

/** Deletes films or 3D scenes. Their takes and files stay in history and the library. */
export function useDeleteProjects() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (ids: string[]) =>
      settle(await Promise.allSettled(ids.map((id) =>
        unwrap(api.DELETE("/projects/{project_id}", { params: { path: { project_id: id } } })).then(() => []),
      )), false),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["projects"] }),
  });
}

export function useResolveUnknown() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(
        api.POST("/generations/{generation_id}/resolve-unknown", { params: { path: { generation_id: id } } }),
      ),
    onSuccess: (gen) => {
      patchGeneration(qc, gen.id, gen);
      // its hold is released, which a held take does without an event: the budget and its run move
      for (const key of ["budget", "run", "runs", "to-check"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
}

export function useCheckAgain() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(api.POST("/generations/{generation_id}/check-again", { params: { path: { generation_id: id } } })),
    onSuccess: (gen) => {
      patchGeneration(qc, gen.id, gen);
      for (const key of ["run", "runs", "to-check"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
}

export function usePatchAsset() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: { id: string; favorite?: boolean; title?: string; tags?: string[]; add_tags?: string[] }) =>
      unwrap(api.PATCH("/assets/{asset_id}", { params: { path: { asset_id: id } }, body })),
    onSuccess: (asset) => {
      qc.setQueryData(keys.asset(asset.id), asset);
      qc.invalidateQueries({ queryKey: ["assets"] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "Couldn't change it"),
  });
}

/** Save a frame of a video (default: the last one) as an image asset. Idempotent per clip and position. */
export function useGrabFrame() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, at = "last" }: { id: string; at?: "first" | "last" | number }) =>
      unwrap(api.POST("/assets/{asset_id}/frames", { params: { path: { asset_id: id } }, body: { at } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["assets"] }),
  });
}

/** Makes a picture the start frame in Create video. A model picked there that only takes words gives way to one that
 * can start from it: the picture would be left out without a word. */
export function useStartFrame() {
  const { data: registry } = useRegistry();
  return (picture: Asset) => {
    const { video, addMedia, set } = useDraft.getState();
    const models = registry?.models ?? [];
    const model = modelForPicture(models, video.modelId);
    const was = video.modelId ? modelFor(models, video.modelId) : undefined;
    addMedia("video", "start_image", slotOf(picture), 1);
    set("video", model ? { modelId: model.id, mode: model.modes.find((m) => m.animates)!.id } : { mode: "i2v" });
    if (was && model && was !== model) toast(`${was.name} can’t start from a picture, so Create video is on ${model.name}.`);
  };
}

/** Grab a clip's last frame and make it the start frame in Create video. */
export function useContinueFromLastFrame() {
  const grab = useGrabFrame();
  const startFrame = useStartFrame();
  return {
    isPending: grab.isPending,
    run: async (videoId: string) => {
      const f = await grab.mutateAsync({ id: videoId });
      startFrame(f);
      return f;
    },
  };
}

export function useDeleteAsset() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(api.DELETE("/assets/{asset_id}", { params: { path: { asset_id: id } } })),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["assets"] });
      qc.invalidateQueries({ queryKey: ["generations"] });
    },
  });
}

export function useUpdateBudget() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      daily_cap_usd?: number;
      monthly_cap_usd?: number;
      confirm_over_usd?: number;
      default_run_cap_usd?: number;
      live_enabled?: boolean;
      provider_mode?: "mock" | "mixed" | "live";
      llm_mode?: "mock" | "live";
      llm_smart_model?: string;
      llm_fast_model?: string;
    }) => unwrap(api.PATCH("/budget", { body })),
    onSuccess: (b, body) => {
      qc.setQueryData(keys.budget, b);
      // the mode switch changes which models can run and what the top bar says; both change what Claude costs
      if (body.provider_mode || body.llm_mode) {
        void qc.invalidateQueries({ queryKey: keys.registry });
        void qc.invalidateQueries({ queryKey: keys.health });
      }
      if (body.provider_mode || body.llm_mode || body.llm_smart_model || body.llm_fast_model) {
        void qc.invalidateQueries({ queryKey: keys.claude });
      }
      if (body.live_enabled == null) refreshPrices(qc); // and the cap a run is measured against
    },
    // the switch springs back to what's saved; say so, or turning paid generations off would seem to have worked
    onError: (e) => toast.error(`Couldn't save the setting${e instanceof Error ? `: ${e.message}` : ""}`),
  });
}

/** Multipart upload with progress (fetch has no upload progress, so this uses XHR), to `/uploads` or another route
 * that takes one file as `file`. */
export function uploadFile<T = Asset>(file: File, onProgress?: (fraction: number) => void, path = "/uploads"): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_URL}${path}`);
    xhr.withCredentials = true;
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress?.(e.loaded / e.total);
    };
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        /* non-JSON error page */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body as T);
      else {
        refused(xhr.status);
        reject(new ApiError(xhr.status, body));
      }
    };
    xhr.onerror = () => reject(new ApiError(0, { message: "Upload failed: the API is unreachable." }));
    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

/** Sends files to the library one after another: how many are left, and how far the one being sent is. `send` answers
 * with the ones that arrived; it says why the others didn't. */
export function useUploads() {
  const qc = useQueryClient();
  const [left, setLeft] = useState(0);
  const [fraction, setFraction] = useState(0);
  const line = useRef<Promise<unknown>>(Promise.resolve()); // files added meanwhile wait their turn
  function send(files: File[]): Promise<Asset[]> {
    setLeft((n) => n + files.length);
    const mine = line.current.then(async () => {
      const sent: Asset[] = [];
      for (const file of files) {
        setFraction(0);
        try {
          const asset = await uploadFile(file, setFraction);
          // three.js loads only for a model, whose picture the server can't draw
          if (asset.kind === "model3d") await import("./thumbs").then((m) => m.ensureThumb(asset));
          sent.push(asset);
        } catch (err) {
          toast.error(`${file.name}: ${err instanceof Error ? err.message : "it couldn't be uploaded"}`);
        }
        setLeft((n) => n - 1);
      }
      void qc.invalidateQueries({ queryKey: ["assets"] });
      return sent;
    });
    line.current = mine;
    return mine;
  }
  return { send, left, fraction };
}

// ---------------------------------------------------------------- cache helpers

type Page = Paged<Generation>;
const withPages = (data: Page, fn: (items: Generation[], i: number) => Generation[]): Page =>
  ({ ...data, pages: data.pages.map((p, i) => ({ ...p, items: fn(p.items, i) })) });
const holds = (data: Page, id: string) => data.pages.some((p) => p.items.some((g) => g.id === id));

/** Catches a paged list ("assets", "generations") up with what changed, by id. Changes are nearly always to the newest
 * items, so an open list asks for its first page only; for every page when one further down changed. */
export function refreshLists(qc: QueryClient, list: string, ids: ReadonlySet<string>) {
  // one that's off screen reloads when it's back
  void qc.invalidateQueries({ queryKey: [list], type: "inactive", refetchType: "none" });
  for (const q of qc.getQueryCache().findAll({ queryKey: [list], type: "active" })) {
    const all = () => void qc.invalidateQueries({ queryKey: q.queryKey, exact: true });
    const loaded = () => q.state.data as Paged<Asset | Generation> | undefined;
    const changed = (x: Asset | Generation) => ids.has(x.id) || ("assets" in x && x.assets?.some((a) => ids.has(a.id)));
    const older = loaded()?.pages.slice(1) ?? [];
    if (!older.length || q.state.fetchStatus !== "idle" || older.some((p) => p.items.some(changed))) {
      all();
      continue;
    }
    const first = q.options.queryFn as (at: { pageParam: null }) => Promise<Paged<Asset | Generation>["pages"][number]>;
    first({ pageParam: null }).then((top) => {
      const now = loaded();
      const joined = now && q.state.fetchStatus === "idle" ? withTop(now, top, changed) : null; // another page may be loading by now
      if (joined) qc.setQueryData(q.queryKey, joined);
      else all();
    }, all);
  }
}

/** Show a new take at once in every list it belongs to. Op-filtered lists (Edit, Motion) refetch instead,
 * since only the server knows which modes match their ops. */
export function prependGeneration(qc: ReturnType<typeof useQueryClient>, gen: Generation) {
  for (const [key, data] of qc.getQueriesData<Page>({ queryKey: ["generations"] })) {
    const [, type, ops] = key as [string, string, string?];
    if (type !== "active" && type !== gen.output_type) continue;
    if (ops) {
      void qc.invalidateQueries({ queryKey: key, exact: true });
      continue;
    }
    if (data && !holds(data, gen.id)) qc.setQueryData<Page>(key, withPages(data, (items, i) => (i ? items : [gen, ...items])));
  }
}

/** Patches a take in every list that has it. False when one of them should have it and doesn't. */
export function patchGeneration(
  qc: ReturnType<typeof useQueryClient>,
  id: string,
  patch: Partial<Generation>,
): boolean {
  let found = false;
  for (const [key, data] of qc.getQueriesData<Page>({ queryKey: ["generations"] })) {
    if (!data || !holds(data, id)) continue;
    found = true;
    qc.setQueryData<Page>(key, withPages(data, (items) => items.map((g) => (g.id === id ? { ...g, ...patch } : g))));
  }
  // one that's checked again is in its history, but not among those rendering (a page of them is all that's counted)
  const active = qc.getQueryData<Page>(RENDERING);
  const uncounted = active && !active.pages[0].next_cursor && patch.status && isActive(patch.status) && !holds(active, id);
  return found && !uncounted;
}
