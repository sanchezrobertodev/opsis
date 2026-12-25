"use client";

import { CircleHelp, History, LoaderCircle, MessageSquareText } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/lib/api";
import { cn, usd } from "@/lib/cn";
import { type CinemaDoc, useProject, useProjectRuns, useRestoreRevision, useRevisions, useRunsActive, useSaveProject, useTakes } from "@/lib/cinema";
import { type RunCreate, type RunSummary, useCancelRun, useStartRun } from "@/lib/runs";
import { libraryPicks, withPicks } from "@/lib/cut";
import { useAutosave, useSteady } from "@/lib/hooks";
import { useAssetsById } from "@/lib/queries";
import { useSignedIn } from "@/components/shell/SignIn";
import { Button, Dialog, LoadFailed, Segmented } from "@/components/ui/controls";
import { RunAsks } from "@/components/runs/RunDetail";
import { WHEN } from "@/components/runs/Runs";
import { CutTab } from "./CutTab";
import { DirectorChat } from "./DirectorChat";
import { ScriptTab } from "./ScriptTab";
import { Storyboard } from "./Storyboard";

type Tab = "script" | "storyboard" | "cut";
const TAB_LABEL: Record<Tab, string> = { script: "Script", storyboard: "Storyboard", cut: "Cut" };
const SAVE_AFTER_MS = 1200;

export type Launch = (body: RunCreate, label: string) => Promise<string | null>;

/** One film: the script, the storyboard of shots with their frames and takes, and the cut. Saves as you go. */
export function CinemaEditor({ id }: { id: string }) {
  const { data: project, isLoading, error, refetch } = useProject(id);
  const save = useSaveProject(id);
  const startRun = useStartRun();
  const [edited, setEdited] = useState<{ doc: CinemaDoc; title: string } | null>(null);
  const [tab, setTab] = useState<Tab>("storyboard");
  const [runIds, setRunIds] = useState<string[]>([]);
  const [refused, setRefused] = useState<typeof edited>(null);  // what the server wouldn't take: sent again once it changes
  const [history, setHistory] = useState(false);
  const [director, setDirector] = useState(false);
  const [showRuns, setShowRuns] = useState(false);
  const mine = useRunsActive(runIds);
  const runs = useProjectRuns(id);
  const running = runs.filter((r) => r.status === "running").length;
  const waiting = runs.length - running;
  const active = mine || running > 0;
  const { data: made } = useTakes(id, active);

  const doc = edited?.doc ?? (project?.document as CinemaDoc | undefined);
  const library = useAssetsById(doc && made ? libraryPicks(doc, made) : []);
  const takes = useSteady(doc && made ? withPicks(doc, made, library) : []); // typing makes a new `doc`, with the same picks
  const title = edited?.title ?? project?.title ?? "";
  // what's on screen now, for a change that comes in late (an Undo, Claude's answer) and would find an old `doc` here
  const latest = useRef<typeof edited>(null);
  useEffect(() => {
    latest.current = doc ? { doc, title } : null;
  }, [doc, title]);

  const signedIn = useSignedIn(); // a refused save waits for the sign-in, then goes again
  // save a moment after the last edit, and at once on leaving; a newer edit waits for the save in flight
  useAutosave(Boolean(edited && project), save.isPending || refused === edited || !signedIn, edited, () => {
    if (!edited || !project) return;
    save.mutate({ version: project.version, document: edited.doc, title: edited.title || project.title }, {
      onSuccess: () => setEdited((cur) => (cur && cur.doc === edited.doc && cur.title === edited.title ? null : cur)),
      onError: (err) => {
        if (err instanceof ApiError && err.status === 401) return; // the sign-in shows; the edits wait for it
        if (err instanceof ApiError && err.status === 409) {
          toast.error("This film was saved somewhere else. Reloaded the latest version.");
          setEdited(null);
          void refetch();
        } else {
          if (err instanceof ApiError && err.status === 422) setRefused(edited);
          toast.error(err instanceof Error ? `Couldn't save the film: ${err.message}` : "Couldn't save the film");
        }
      },
    });
  }, SAVE_AFTER_MS);

  if (isLoading) return null;
  if (!project && !(error instanceof ApiError && error.status === 404)) {
    return <div className="p-6"><LoadFailed what="this film" error={error} retry={refetch} /></div>;
  }
  if (!project || !doc) return <div className="p-6 text-sm text-muted">This film doesn&rsquo;t exist or was removed.</div>;

  const update = (fn: (d: CinemaDoc) => CinemaDoc) => setEdited((cur) => {
    const now = cur ?? latest.current!;
    return { doc: fn(now.doc), title: now.title };
  });

  const launch: Launch = async (body, label) => {
    try {
      const run = await startRun.mutateAsync(body);
      setRunIds((ids) => [...ids, run.id]);
      toast(`${label} started`);
      return run.id;
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        const estimate = (err.body as { estimate_usd: number }).estimate_usd;
        toast(`${label} is estimated at ${usd(estimate)}`, {
          action: { label: `Start for ${usd(estimate)}`, onClick: () => void launch({ ...body, confirm_cost_usd: estimate }, label) },
          duration: 15000,
        });
        return null;
      }
      toast.error(err instanceof Error ? err.message : `${label} couldn't start`);
      return null;
    }
  };

  const status = save.isPending ? "Saving…" : !edited ? `Saved, version ${project.version}`
    : refused === edited ? "Not saved" : "Unsaved changes";
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-3 border-b border-line-soft px-6 py-3 max-sm:gap-x-1 max-sm:gap-y-2 max-sm:px-4">
        <input
          value={title}
          onChange={(e) => setEdited({ doc: edited?.doc ?? doc, title: e.target.value })}
          aria-label="Film title"
          maxLength={200}
          className="type-title min-w-64 flex-1 bg-transparent text-lg outline-none focus:text-chalk max-sm:basis-full"
        />
        <span className={cn("tabular text-2xs", edited ? "text-tungsten" : "text-faint")} aria-live="polite">{status}</span>
        {waiting > 0 && (
          <Button size="sm" onClick={() => setShowRuns(true)} className="text-tungsten">
            <CircleHelp className="size-4" aria-hidden />
            Waiting for you{waiting > 1 && ` ${waiting}`}
          </Button>
        )}
        {active && (
          <Button size="sm" tone="ghost" onClick={() => setShowRuns(true)} className="text-tungsten">
            <LoaderCircle className="size-4 animate-spin" aria-hidden />
            Rendering{running > 0 && ` ${running}`}
          </Button>
        )}
        <Button size="sm" tone={director ? "quiet" : "ghost"} onClick={() => setDirector((v) => !v)} aria-pressed={director}>
          <MessageSquareText className="size-4" aria-hidden />
          Director
        </Button>
        <Button size="sm" tone="ghost" onClick={() => setHistory(true)}>
          <History className="size-4" aria-hidden />
          History
        </Button>
        <div className="w-80 max-sm:w-full">
          <Segmented label="View" value={tab} options={["script", "storyboard", "cut"] as const} render={(t) => TAB_LABEL[t]}
                     onChange={setTab} />
        </div>
      </div>
      <div className="relative flex min-h-0 flex-1">
        <div className="min-h-0 min-w-0 flex-1">
          {/* kept mounted like the Director, so a plan still being written shows as such on coming back */}
          <div className={cn("h-full", tab !== "script" && "hidden")}>
            <ScriptTab projectId={id} doc={doc} saved={project.document as CinemaDoc} update={update} onPlanned={() => setTab("storyboard")} launch={launch} />
          </div>
          {tab === "storyboard" && (
            <Storyboard projectId={id} doc={doc} update={update} takes={takes} launch={launch} busy={active} />
          )}
          {tab === "cut" && <CutTab projectId={id} title={title} doc={doc} update={update} takes={takes}
                                    launch={launch} />}
        </div>
        {/* kept mounted while closed, so the conversation survives; a drawer over the shot panel until the screen
            has room for a third column, so the storyboard keeps its width */}
        <div className={cn("w-[400px] max-w-full shrink-0 max-2xl:absolute max-2xl:inset-y-0 max-2xl:right-0 max-2xl:z-40 max-2xl:shadow-2xl",
                           !director && "hidden")}>
          <DirectorChat projectId={id} doc={doc} update={update} onClose={() => setDirector(false)} />
        </div>
      </div>
      <HistoryDialog id={id} open={history} onClose={() => setHistory(false)} onRestored={() => setEdited(null)} />
      <RunsDialog runs={runs} open={showRuns} onClose={() => setShowRuns(false)} />
    </div>
  );
}

/** What the film is making, wherever it was started: each run with its question when it waits for one, a way in and a
 * way to stop it. */
function RunsDialog({ runs, open, onClose }: { runs: RunSummary[]; open: boolean; onClose: () => void }) {
  const cancel = useCancelRun();
  return (
    <Dialog open={open} onClose={onClose} title="In progress" wide={runs.some((r) => r.status === "waiting")}>
      {!runs.length && <p>Nothing is rendering.</p>}
      <ul className="divide-y divide-line-soft">
        {runs.map((r) => (
          <li key={r.id} className="py-2">
            <div className="flex items-center gap-3">
              <Link href={`/runs/${r.id}`} className="min-w-0 flex-1">
                <span className="block truncate text-chalk underline-offset-2 hover:underline">{r.title}</span>
                <span className="tabular block text-2xs text-faint">{r.recipe_name}, {r.steps_done} of {r.steps_total} steps</span>
              </Link>
              <Button size="sm" tone="ghost" onClick={() => cancel.mutate(r.id)} disabled={cancel.isPending}
                      aria-label={`Cancel ${r.title}`}>
                Cancel
              </Button>
            </div>
            {open && r.status === "waiting" && <RunAsks id={r.id} />}
          </li>
        ))}
      </ul>
    </Dialog>
  );
}

export function HistoryDialog({ id, open, onClose, onRestored }: { id: string; open: boolean; onClose: () => void;
                                                             onRestored: () => void }) {
  const { data: revisions } = useRevisions(id, open);
  const restore = useRestoreRevision(id);
  return (
    <Dialog open={open} onClose={onClose} title="History" wide>
      <p className="mb-3">Your edits are kept as a version every 10 minutes or so. Restoring makes an older version current again, as a new version.</p>
      <ul className="flex max-h-[60vh] flex-col gap-1 overflow-y-auto">
        {revisions?.map((r, i) => (
          <li key={r.version} className="flex items-center gap-3 rounded-[4px] px-2 py-1.5 hover:bg-raised">
            <span className="tabular w-10 text-faint">v{r.version}</span>
            <span className="min-w-0 flex-1 truncate text-chalk">{r.note || r.title}</span>
            <span className="tabular text-2xs text-faint">{r.shots ? `${r.shots} shots, ` : ""}{WHEN.format(new Date(r.created_at))}</span>
            {i > 0 && (
              <Button size="sm" tone="ghost" disabled={restore.isPending}
                      onClick={() => restore.mutate(r.version, {
                        onSuccess: () => { onRestored(); onClose(); toast(`Restored version ${r.version}`); },
                        onError: (e) => toast.error(e instanceof Error ? e.message : "Couldn't restore that version"),
                      })}>
                Restore
              </Button>
            )}
          </li>
        ))}
      </ul>
    </Dialog>
  );
}
