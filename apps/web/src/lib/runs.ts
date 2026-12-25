"use client";

import type { Schemas } from "@opsis/api-client";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, ApiError, unwrap } from "./api";
import { usd } from "./cn";
import { usePolling } from "./realtime";

export type Run = Schemas["RunOut"];
export type RunSummary = Schemas["RunSummary"];
export type Step = Schemas["StepOut"];
export type RunCreate = Schemas["RunCreate"];

export const RUN_STATUS_TEXT: Record<string, string> = {
  running: "Running",
  waiting: "Waiting for you",
  succeeded: "Done",
  failed: "Failed",
  canceled: "Canceled",
};

const RUNS_PAGE = 30;

/** Every recipe run, newest first, a page at a time (`fetchNextPage` for older ones). */
export function useRuns() {
  return useInfiniteQuery({
    queryKey: ["runs"],
    queryFn: ({ pageParam }) => unwrap(api.GET("/pipelines", { params: { query: { limit: RUNS_PAGE, ...pageParam } } })),
    initialPageParam: null as { before: string; before_id: string } | null,
    getNextPageParam: (last) => {
      const end = last.at(-1);
      return end && last.length === RUNS_PAGE ? { before: end.created_at, before_id: end.id } : null;
    },
    select: (d) => d.pages.flat(),
  });
}

/** Runs made for one project (a film or a 3D scene), newest first; polls while any is still going. */
export function useProjectRuns(projectId: string, recipe?: string) {
  const every = usePolling(2000);
  return useQuery({
    queryKey: ["runs", "project", projectId, recipe ?? ""],
    queryFn: () => unwrap(api.GET("/pipelines", { params: { query: { project_id: projectId, recipe, limit: 20 } } })),
    refetchInterval: (q) => (q.state.data?.some((r) => ["running", "waiting"].includes(r.status)) ? every : false),
  });
}

export function useRun(id: string | undefined) {
  return useQuery({
    queryKey: ["run", id],
    queryFn: () => unwrap(api.GET("/pipelines/{run_id}", { params: { path: { run_id: id! } } })),
    enabled: Boolean(id),
  });
}

export function useEstimateRun(body: RunCreate | null) {
  return useQuery({
    queryKey: ["run-estimate", body],
    queryFn: () => unwrap(api.POST("/pipelines/estimate", { body: body! })),
    enabled: Boolean(body),
    retry: false,
    placeholderData: (prev) => prev,
  });
}

/** `failed`: what to say when it fails, for actions whose callers don't handle errors themselves; a cancel that
 * fails silently reads as a run that stopped spending. */
function useRunMutation<V>(fn: (v: V) => Promise<Run>, failed?: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: (run) => {
      qc.setQueryData(["run", run.id], run);
      qc.invalidateQueries({ queryKey: ["runs"] });
    },
    onError: failed ? (e) => toast.error(e instanceof Error ? `${failed}: ${e.message}` : failed) : undefined,
  });
}

/** Send it, and when only the run's cap is in the way, ask and send it again with one that fits and some to spare
 * (an estimate can come out low). */
async function askingForRoom(send: (cap?: { needs: number; cap: number }) => Promise<Run>): Promise<Run> {
  try {
    return await send();
  } catch (err) {
    const needs = err instanceof ApiError ? (err.body as { needs_cap_usd?: number | null } | null)?.needs_cap_usd : null;
    if (!needs) throw err;
    const cap = Math.ceil(needs * 1.2);
    const why = (err as ApiError).message.split("; raise the cap")[0];
    if (!window.confirm(`${why[0].toUpperCase()}${why.slice(1)}. Go on with a cap of ${usd(cap)}?`)) throw err;
    return send({ needs, cap });
  }
}

export function useStartRun() {
  // the question says what it's estimated at, so a yes confirms that spend too
  return useRunMutation((body: RunCreate) => askingForRoom((room) => unwrap(api.POST("/pipelines", {
    body: room ? { ...body, cap_usd: room.cap, confirm_cost_usd: room.needs } : body }))));
}

export function useCancelRun() {
  return useRunMutation((id: string) =>
    unwrap(api.POST("/pipelines/{run_id}/cancel", { params: { path: { run_id: id } } })), "Couldn't cancel the run");
}

export function useRetryRun() {
  return useRunMutation((id: string) => askingForRoom((room) => unwrap(api.POST("/pipelines/{run_id}/retry", {
    params: { path: { run_id: id } }, body: { cap_usd: room?.cap ?? null } }))), "Couldn't retry the run");
}

export function useReviseRun() {
  return useRunMutation(({ id, input }: { id: string; input: Record<string, unknown> }) =>
    askingForRoom((room) => unwrap(api.POST("/pipelines/{run_id}/revise", {
      params: { path: { run_id: id } }, body: { input, cap_usd: room?.cap ?? null } }))));
}

/** A take made again with these words, or `earlier`: the one before it brought back. */
export type RedoBody = { prompt: string | null; earlier: boolean };

export function useRedoStep() {
  return useRunMutation(({ id, key, ...body }: { id: string; key: string } & RedoBody) =>
    askingForRoom((room) => unwrap(api.POST("/pipelines/{run_id}/steps/{key}/redo", {
      params: { path: { run_id: id, key } }, body: { ...body, cap_usd: room?.cap ?? null } }))), "Couldn't make it again");
}

export function useAnswerCheckpoint() {
  return useRunMutation(({ id, key, choice }: { id: string; key: string; choice: string }) =>
    askingForRoom((room) => unwrap(api.POST("/pipelines/{run_id}/checkpoints/{key}", {
      params: { path: { run_id: id, key } }, body: { choice, cap_usd: room?.cap ?? null } }))), "Couldn't send your answer");
}
