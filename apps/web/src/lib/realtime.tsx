"use client";

import { useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { API_URL, type Generation } from "./api";
import { keys, patchGeneration, refreshPrices } from "./queries";
import type { Run } from "./runs";

type Connection = "connecting" | "live" | "offline";
const RealtimeContext = createContext<Connection>("connecting");

export function useConnection() {
  return useContext(RealtimeContext);
}

type EventMessage = {
  id: number | null;
  topic: "generation" | "asset" | "pipeline" | "system";
  type: string;
  subject_id: string | null;
  payload: Record<string, unknown>;
};

/**
 * One EventSource for the whole app. Generation events patch cached lists in place (status, progress,
 * cost) so progress is smooth; anything that changes the set of items triggers a throttled refetch.
 */
export function RealtimeProvider({ children }: { children: React.ReactNode }) {
  const qc = useQueryClient();
  const [state, setState] = useState<Connection>("connecting");
  const pending = useRef<Set<string>>(new Set());
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [retry, setRetry] = useState(0);
  const opened = useRef(false); // across streams: a later open is a reconnect

  useEffect(() => {
    let again: ReturnType<typeof setTimeout> | undefined;
    const flush = () => {
      timer.current = null;
      for (const scope of pending.current) qc.invalidateQueries({ queryKey: [scope] });
      pending.current.clear();
    };
    const invalidate = (...scopes: string[]) => {
      scopes.forEach((s) => pending.current.add(s));
      if (!timer.current) timer.current = setTimeout(flush, 250);
    };

    const source = new EventSource(`${API_URL}/events/stream`);
    source.onopen = () => {
      setState("live");
      // whatever happened while it was away (a deploy, a dropped connection) sent no events: read it all again
      if (opened.current) {
        invalidate("generations", "assets", "asset", "runs", "run", "takes", "budget", "elements", "to-check", "registry");
        refreshPrices(qc);
      }
      opened.current = true;
    };
    source.onerror = () => {
      const closed = source.readyState === EventSource.CLOSED; // a dropped connection retries by itself
      setState(closed ? "offline" : "connecting");
      // a proxy's 502 while the API restarts (tailscale serve) closes it for good: open a new one
      if (closed) again = setTimeout(() => setRetry((n) => n + 1), 5_000);
    };
    source.onmessage = (event) => {
      let msg: EventMessage;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }
      if (msg.type === "generation.deleted") {
        // removed from history (maybe from another tab): its outputs left the library and a film's takes too
        invalidate("generations", "assets", "run", "takes");
      } else if (msg.topic === "generation" && msg.subject_id) {
        const p = msg.payload as Partial<Generation> & { generation_id?: string };
        const patch: Partial<Generation> = {
          status: p.status,
          status_reason: p.status_reason ?? null,
          progress: p.progress,
          progress_is_estimated: p.progress_is_estimated,
          preview_url: p.preview_url ?? null,
          estimated_cost_usd: p.estimated_cost_usd ?? null,
          actual_cost_usd: p.actual_cost_usd ?? null,
          error_code: p.error_code ?? null,
          error_message: p.error_message ?? null,
          held: p.held ?? false, // stopped while its send may have gone through (generation.held)
        };
        const known = patchGeneration(qc, msg.subject_id, patch);
        // a run's page follows its own takes too
        qc.setQueriesData<Run>({ queryKey: ["run"] }, (run) => (run?.steps.some((s) => s.generation_id === msg.subject_id)
          ? { ...run, steps: run.steps.map((s) => (s.generation_id !== msg.subject_id ? s
              : { ...s, generation_status: p.status ?? s.generation_status, progress: p.progress ?? s.progress })) }
          : undefined));
        if (!known || msg.type === "generation.succeeded") invalidate("generations");
        if (msg.type === "generation.succeeded" || msg.type === "generation.failed") invalidate("budget");
        // what a take may do can turn on one that just ended: a draft is finished once
        if (/\.(succeeded|failed|canceled)$/.test(msg.type)) invalidate("estimate");
        if (msg.type !== "generation.progress") invalidate("run", "to-check");
      } else if (msg.topic === "pipeline") {
        // runs can give a character its picture (portraits, reference sheets)
        invalidate("runs", "run", "elements");
      } else if (msg.topic === "asset") {
        invalidate("assets", "generations", "asset");
      } else if (msg.type === "system.registry_reloaded") {
        qc.invalidateQueries({ queryKey: keys.registry });
        qc.invalidateQueries({ queryKey: ["model"] });
        refreshPrices(qc);
        // the director's looks, the picture styles (Faceless offers some) and the character designer's vocabulary
        // are registry files too
        qc.invalidateQueries({ queryKey: ["director-library"] });
        qc.invalidateQueries({ queryKey: ["faceless", "catalog"] });
        qc.invalidateQueries({ queryKey: ["characters", "catalog"] });
        toast("Model registry reloaded");
      } else if (msg.type === "system.registry_error") {
        toast.error("Registry change rejected. Keeping the last working version; check the API log.");
      }
    };
    return () => {
      source.close();
      clearTimeout(again);
      if (timer.current) clearTimeout(timer.current);
      timer.current = null; // or the next stream's refetches would wait on a timer that never fires
    };
  }, [qc, retry]);

  return <RealtimeContext.Provider value={state}>{children}</RealtimeContext.Provider>;
}
