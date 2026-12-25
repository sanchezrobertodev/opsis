"use client";

import type { Schemas } from "@opsis/api-client";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import type { Direction } from "@/components/create/DirectorPanel";
import { api, type Asset, isActive, unwrap } from "./api";
import { allShots, type Cut, cutOf, fitLength, newSound, type Spoken, trackOf, type Transition } from "./cut";
import type { Grade } from "./grade";
import { useDebounced } from "./hooks";
import { usePolling } from "./realtime";

export type Take = Schemas["TakeOut"];

/** One spoken line; voice_id overrides the speaker's own voice. */
export type Line = { who: string; text: string; voice_id?: string | null };

/** Mirrors studio/cinema/document.py. */
export type Shot = {
  id: string;
  action: string;
  duration: number | null;
  direction: Direction;
  lines: Line[];
  continuity: "cut" | "continue";
  hero_asset_id: string | null;
  /** The picked closing frame: the take animates from the opening frame to this one. */
  end_asset_id?: string | null;
  take_asset_id: string | null;
  trim_in: number;
  trim_out: number | null;
  transition: Transition;
  /** The colour of its take in the cut. */
  grade?: Grade | null;
};
export type Scene = { id: string; heading: string; summary: string; shots: Shot[] };
export type CinemaSettings = {
  model_id: string;
  model_params: Record<string, unknown>;
  image_model_id: string;
  lipsync_model_id: string;
  /** Voices each line a take doesn't speak itself. */
  voice_model?: string;
  /** characters: every speaker keeps their own voice; model: models that speak use their own voices. */
  dialogue_voices?: "characters" | "model";
  aspect_ratio: string;
  resolution: string;
  direction: Direction;
  takes_per_shot: number;
  hero_frames: number;
};
export type CinemaDoc = { logline: string; script: string; cast: string[]; settings: CinemaSettings; scenes: Scene[];
                          cut?: Cut };

/** A short random id: a letter that says what it names (shot, scene, object...) and six hex digits. */
export function newId(prefix: string) {
  const bytes = crypto.getRandomValues(new Uint8Array(3));
  return prefix + Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export function newShot(partial: Partial<Shot> = {}): Shot {
  return {
    id: newId("s"), action: "", duration: null, direction: { camera_moves: [] } as unknown as Direction, lines: [],
    continuity: "cut", hero_asset_id: null, end_asset_id: null, take_asset_id: null, trim_in: 0, trim_out: null,
    transition: "cut",
    ...partial,
  };
}

export { allShots }; // kept in cut.ts, so it loads in node tests without this file's imports

/** The film's first shot can't continue anything; after a move it opens on a cut. */
function openOnCut(doc: CinemaDoc): CinemaDoc {
  const first = doc.scenes.find((sc) => sc.shots.length)?.shots[0];
  if (!first || first.continuity === "cut") return doc;
  return { ...doc, scenes: doc.scenes.map((sc) => ({
    ...sc, shots: sc.shots.map((s) => (s.id === first.id ? { ...s, continuity: "cut" as const } : s)) })) };
}

/** Moves a shot to `index` in a scene (the same scene or another). */
export function moveShot(doc: CinemaDoc, shotId: string, sceneId: string, index: number): CinemaDoc {
  const shot = allShots(doc).find((x) => x.shot.id === shotId)?.shot;
  if (!shot || !doc.scenes.some((sc) => sc.id === sceneId)) return doc;
  const scenes = doc.scenes.map((sc) => ({ ...sc, shots: sc.shots.filter((s) => s.id !== shotId) }));
  return openOnCut({ ...doc, scenes: scenes.map((sc) => {
    if (sc.id !== sceneId) return sc;
    const shots = [...sc.shots];
    shots.splice(Math.max(0, Math.min(index, shots.length)), 0, shot);
    return { ...sc, shots };
  }) });
}

/** Moves a scene one place earlier or later. */
export function moveScene(doc: CinemaDoc, sceneId: string, delta: -1 | 1): CinemaDoc {
  const from = doc.scenes.findIndex((sc) => sc.id === sceneId);
  const to = from + delta;
  if (from < 0 || to < 0 || to >= doc.scenes.length) return doc;
  const scenes = [...doc.scenes];
  scenes.splice(to, 0, ...scenes.splice(from, 1));
  return openOnCut({ ...doc, scenes });
}

/** Puts `added` right after the shot `afterId`, in its scene and, if the cut lists that shot, in the cut too. */
function insertAfter(doc: CinemaDoc, afterId: string, added: Shot, replaced?: Shot): CinemaDoc {
  const scenes = doc.scenes.map((sc) => {
    const i = sc.shots.findIndex((s) => s.id === afterId);
    if (i < 0) return sc;
    const shots = [...sc.shots];
    shots.splice(i, 1, replaced ?? shots[i], added);
    return { ...sc, shots };
  });
  if (!doc.cut) return { ...doc, scenes };
  const at = doc.cut.items.findIndex((it) => it.shot_id === afterId);
  const items = [...doc.cut.items];
  if (at >= 0) items.splice(at + 1, 0, { id: newId("i"), shot_id: added.id, volume: doc.cut.items[at].volume });
  return { ...doc, scenes, cut: { ...doc.cut, items } };
}

/** A file of the library as a shot of its own, right after the shot `afterId` or at the end: a clip is its take, a
 * picture its opening frame. */
export function addOwn(doc: CinemaDoc, asset: Asset, afterId = allShots(doc).at(-1)?.shot.id): CinemaDoc {
  const shot = newShot({ action: asset.title ?? "", [asset.kind === "video" ? "take_asset_id" : "hero_asset_id"]: asset.id });
  return afterId ? insertAfter(doc, afterId, shot)
    : { ...doc, scenes: [...doc.scenes, { id: newId("c"), heading: "", summary: "", shots: [shot] }] };
}

/** A copy of the shot right after it: same description, direction, lines and opening frame, no take yet (nor that take's
 * trims and colour). */
export function duplicateShot(doc: CinemaDoc, shotId: string, id = newId("s")): { doc: CinemaDoc; id: string } {
  const shot = allShots(doc).find((x) => x.shot.id === shotId)?.shot;
  if (!shot) return { doc, id: shotId };
  const copy: Shot = { ...structuredClone(shot), id, take_asset_id: null, trim_in: 0, trim_out: null, grade: null };
  return { doc: insertAfter(doc, shotId, copy), id: copy.id };
}

/**
 * Splits a shot in two at `at` seconds, the second part continuing the first.
 * A filmed shot keeps its take: the first part plays it up to the split, the second from there (seconds into the
 * take, so `take` is the take's [trimmed start, used length]), dialogue in the cut tied to the shot is given to
 * both parts, each playing its own stretch, and words tied to it go to the part they start in. An unfilmed shot's
 * lines and its length, the one it would be filmed at (`offered`, the lengths the film's model makes), are shared
 * between the parts (`at` equal to that length gives both parts it). Either way a picked closing frame goes to the
 * second part, which now ends the shot.
 */
export function splitShot(doc: CinemaDoc, shotId: string, at: number, offered: number[], take?: [number, number],
                          id = newId("s")): { doc: CinemaDoc; id: string } {
  const shot = allShots(doc).find((x) => x.shot.id === shotId)?.shot;
  if (!shot) return { doc, id: shotId };
  const base = { id, action: shot.action, direction: structuredClone(shot.direction), continuity: "continue" as const,
                 transition: "cut" as const };
  let first: Shot, second: Shot;
  if (shot.take_asset_id && take) {
    const point = Math.round((take[0] + at) * 100) / 100;
    first = { ...shot, trim_out: point, end_asset_id: null };
    second = newShot({ ...base, duration: shot.duration, take_asset_id: shot.take_asset_id, trim_in: point,
                       trim_out: shot.trim_out, end_asset_id: shot.end_asset_id ?? null, grade: shot.grade });
  } else {
    const lines = shot.lines ?? [];
    const half = Math.ceil(lines.length / 2);
    const length = shot.duration && fitLength(offered, shot.duration);
    // `at` as long as the shot keeps the length for both parts (the model makes nothing shorter)
    first = { ...shot, lines: lines.slice(0, half), duration: length ? at : null, end_asset_id: null };
    second = newShot({ ...base, lines: lines.slice(half), duration: length ? (at < length ? length - at : length) : null,
                       end_asset_id: shot.end_asset_id ?? null });
  }
  let out = insertAfter(doc, shotId, second, first);
  if (out.cut && shot.take_asset_id) {
    const tied = out.cut.audio.filter((c) => c.shot_id === shotId);
    out = { ...out, cut: { ...out.cut, audio: [...out.cut.audio, ...tied.map((c) => ({
      ...c, id: newId("a"), shot_id: second.id }))], texts: (out.cut.texts ?? []).map((t) => (
      t.shot_id === shotId && t.start >= at ? { ...t, start: t.start - at, shot_id: second.id } : t)) } };
  }
  return { doc: out, id: second.id };
}

const projectKey = (id: string) => ["project", id] as const;

export function useProjects() {
  return useQuery({ queryKey: ["projects"], queryFn: () => unwrap(api.GET("/projects", { params: { query: { kind: "cinema" } } })) });
}

export function useProject(id: string) {
  return useQuery({
    queryKey: projectKey(id),
    queryFn: () => unwrap(api.GET("/projects/{project_id}", { params: { path: { project_id: id } } })),
    staleTime: Infinity, // the editor owns the document once loaded
  });
}

export function useCreateProject() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (title: string) => unwrap(api.POST("/projects", { body: { kind: "cinema", title, document: {} } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["projects"] }),
  });
}

/** Puts a file of the library in a film, saved as its next version: a clip or a picture as a shot of its own at the end, a
 * sound on its track of the cut. */
export function useAddToFilm() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, asset }: { id: string; asset: Asset }) => {
      const params = { path: { project_id: id } };
      const film = await unwrap(api.GET("/projects/{project_id}", { params }));
      const doc = film.document as CinemaDoc;
      const cut = cutOf(doc);
      const added = asset.kind === "audio" ? { ...doc, cut: { ...cut, audio: [...cut.audio, newSound(trackOf(asset), asset, 0)] } }
        : addOwn(doc, asset);
      return unwrap(api.PUT("/projects/{project_id}", { params, body: {
        version: film.version, note: `Added ${asset.title || "a file"} from the library`.slice(0, 300), document: added as never } }));
    },
    onSuccess: (p) => {
      qc.setQueryData(projectKey(p.id), p);
      qc.invalidateQueries({ queryKey: ["projects"] });
      qc.invalidateQueries({ queryKey: ["revisions", p.id] });
    },
  });
}

export function useSaveProject(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { version: number; title?: string; document: CinemaDoc; note?: string }) =>
      unwrap(api.PUT("/projects/{project_id}", { params: { path: { project_id: id } },
                                                 body: { note: "", ...body, document: body.document as never } })),
    onSuccess: (p) => {
      qc.setQueryData(projectKey(id), p);
      qc.invalidateQueries({ queryKey: ["dialogue", id] }); // it goes by the saved film's picks
      qc.invalidateQueries({ queryKey: ["projects"] });
      qc.invalidateQueries({ queryKey: ["revisions", id] });
    },
  });
}

export function useRevisions(id: string, enabled: boolean) {
  return useQuery({
    queryKey: ["revisions", id],
    queryFn: () => unwrap(api.GET("/projects/{project_id}/revisions", { params: { path: { project_id: id } } })),
    enabled,
  });
}

export function useRestoreRevision(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (version: number) => unwrap(api.POST("/projects/{project_id}/revisions/{version}/restore", {
      params: { path: { project_id: id, version } } })),
    onSuccess: (p) => {
      qc.setQueryData(projectKey(id), p);
      qc.invalidateQueries({ queryKey: ["revisions", id] });
    },
  });
}

export function usePlanShots(id: string) {
  return useMutation({
    mutationFn: (body: { max_shots: number; notes: string; script: string; logline: string; cast: string[] }) =>
      unwrap(api.POST("/projects/{project_id}/plan", { params: { path: { project_id: id } }, body })),
  });
}

export type ProposedCharacter = Schemas["ProposedCharacter"];

/** Save a plan's proposed characters as Elements; returns the scenes with their mentions pointed at them. */
export function useSaveCast(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { characters: ProposedCharacter[]; scenes: Scene[]; cast: string[] }) =>
      unwrap(api.POST("/projects/{project_id}/cast", {
        params: { path: { project_id: id } },
        body: body as unknown as Schemas["CastIn"],
      })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["elements"] }),
  });
}

export type DirectorTurn = { role: "user" | "director"; text: string };
export type DirectorAnswer = Schemas["DirectorOut"];
export type StoryboardChange = Schemas["StoryboardChange"];

/** The AI Director chat: a request in words, answered with proposed scenes and their diff. Nothing is saved. */
export function useDirector(id: string) {
  return useMutation({
    mutationFn: (body: { message: string; history: DirectorTurn[]; scenes: Scene[] }) =>
      unwrap(api.POST("/projects/{project_id}/director", {
        params: { path: { project_id: id } },
        body: { ...body, scenes: body.scenes as unknown as Record<string, unknown>[] },
      })),
  });
}

/** Hero frames and takes for the project, refreshed while any are being made or a run is still planning them. */
export function useTakes(id: string, runsActive: boolean) {
  const qc = useQueryClient();
  const every = usePolling(1500);
  const takes = useQuery({
    queryKey: ["takes", id],
    queryFn: () => unwrap(api.GET("/projects/{project_id}/takes", { params: { path: { project_id: id } } })),
    refetchInterval: (q) => (runsActive || (q.state.data ?? []).some((t) => isActive(t.status)) ? every : false),
  });
  const was = useRef(runsActive);
  useEffect(() => {
    // a take cut or joined by a run's last step has nothing pending to poll for, so look again once runs settle
    if (was.current && !runsActive) void qc.invalidateQueries({ queryKey: ["takes", id] });
    was.current = runsActive;
  }, [runsActive, id, qc]);
  return takes;
}

/** Each shot's speech as its own track, for the cut's dialogue track. */
export function useDialogue(id: string) {
  return useQuery({
    queryKey: ["dialogue", id],
    queryFn: () => unwrap(api.GET("/projects/{project_id}/dialogue", { params: { path: { project_id: id } } })),
  });
}

/** The subtitles an export would write for what's said in the film (none asked for while `speech` is null). */
export function useSubtitles(id: string, speech: Spoken[] | null, tall: boolean) {
  const asked = useDebounced({ speech, tall }, 300);
  return useQuery({
    queryKey: ["subtitles", id, asked],
    queryFn: () => unwrap(api.POST("/projects/{project_id}/subtitles", { params: { path: { project_id: id } },
                                                                         body: { speech: asked.speech!, tall: asked.tall } })),
    enabled: asked.speech !== null,
    placeholderData: keepPreviousData, // a trim moves them; they don't blink meanwhile
  });
}

/** What the film's generations have cost so far, per shot (refreshed while runs are going). */
export function useProjectSpend(id: string, active: boolean) {
  const qc = useQueryClient();
  const every = usePolling(3000);
  const spend = useQuery({
    queryKey: ["project-spend", id],
    queryFn: () => unwrap(api.GET("/projects/{project_id}/spend", { params: { path: { project_id: id } } })),
    refetchInterval: active ? every : false,
  });
  const was = useRef(active);
  useEffect(() => {
    // the last charges land as the runs settle, possibly between polls: look once more
    if (was.current && !active) void qc.invalidateQueries({ queryKey: ["project-spend", id] });
    was.current = active;
  }, [active, id, qc]);
  return spend;
}

/** Whether any of these runs is still going (polled until they all settle). */
export function useRunsActive(ids: string[]) {
  const every = usePolling(2000);
  const { data } = useQuery({
    queryKey: ["runs-active", ids],
    queryFn: async () => Promise.all(ids.map((id) => unwrap(api.GET("/pipelines/{run_id}", { params: { path: { run_id: id } } })))),
    enabled: ids.length > 0,
    refetchInterval: (q) => ((q.state.data ?? []).some((r) => r.status === "running") ? every : false),
  });
  return ids.length > 0 && (!data || data.some((r) => r.status === "running"));
}

/** The film's runs that aren't done, wherever they started (a region edit in Object swap, too): those still going and
 * those waiting for an answer. */
export function useProjectRuns(id: string) {
  const every = usePolling(2000);
  const { data } = useQuery({
    queryKey: ["runs", "underway", id], // under "runs", so starting, answering or canceling one asks again
    queryFn: () => unwrap(api.GET("/pipelines", { params: { query: {
      project_id: id, status: ["running", "waiting"], limit: 20 } } })),
    refetchInterval: (q) => ((q.state.data ?? []).some((r) => r.status === "running") ? every : Math.max(every, 8000)),
  });
  return data ?? [];
}
