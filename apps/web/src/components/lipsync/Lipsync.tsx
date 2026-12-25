"use client";

import { LoaderCircle } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { type MediaSlot, mediaUrl } from "@/lib/api";
import { cn } from "@/lib/cn";
import type { SlotAsset } from "@/lib/draft";
import { useElements } from "@/lib/elements";
import { useKept } from "@/lib/kept";
import { hasPictures } from "@/lib/mentions";
import { useAsset, useRegistry } from "@/lib/queries";
import { type RunCreate, useAnswerCheckpoint, useCancelRun, useRun } from "@/lib/runs";
import { MediaSlotField } from "@/components/create/MediaSlots";
import { defaultModel } from "@/components/create/ModelPicker";
import { Files } from "@/components/runs/Finished";
import { quotePrice, quoteText, useRunQuote, useStartQuoted } from "@/components/runs/RunQuote";
import { Button, Field, Segmented, Select } from "@/components/ui/controls";
import { VOICE_MODEL, VoicePicker } from "@/components/voice/VoicePicker";

const WHO: MediaSlot = { role: "character_image", kinds: ["image", "video"], label: "Who speaks: a picture or a clip",
                         min: 1, max: 1, required: true, auto: false };
const RECORDING: MediaSlot = { role: "input_audio", kinds: ["audio"], label: "Recorded speech", min: 1, max: 1,
                               required: true, auto: false };
const MAX_MODELS = 3;
const DEFAULT_VOICE = "6WwXjDDEMyNmFG95zycZ";

/** What's kept when you leave, with the run it last started. `character` is a saved one, instead of a file in `who`; no
 * `voice` is the one they start with. */
export type LipsyncForm = { who: SlotAsset[]; character: string | null; speech: "script" | "recording"; script: string;
                            recording: SlotAsset[]; voice?: string | null; prompt: string; models: string[] | null;
                            runId: string | null };
const EMPTY: LipsyncForm = { who: [], character: null, speech: "script", script: "", recording: [], prompt: "", models: null,
                             runId: null };

/** Make a picture, a saved character or a clip speak a script or a recording, on one model or several side by side. */
export function Lipsync() {
  const { data: registry } = useRegistry();
  const { data: characters } = useElements("character");
  const [kept, setKept] = useKept<LipsyncForm>("lipsync", EMPTY);
  const { who, character, speech, script, recording, voice: chosenVoice, prompt, models: chosen, runId } = { ...EMPTY, ...kept };
  const set = (patch: Partial<LipsyncForm>) => setKept((f) => ({ ...f, ...patch }));
  const start = useStartQuoted("Started. The take lands here when it’s done.", (run) => set({ runId: run.id }));

  const source = who[0];
  const star = source ? undefined : characters?.find((c) => c.slug === character);
  const isClip = source?.kind === "video";
  // a saved character starts with their own voice, anyone else with the studio's
  const voice = chosenVoice === undefined ? (star ? null : DEFAULT_VOICE) : chosenVoice;
  const ownVoice = Boolean((star?.voice as { params?: { voice_id?: string } } | null | undefined)?.params?.voice_id);
  // pictures need a talking-portrait model, clips a lipsync model; both are picked by what their modes do
  const models = (registry?.models ?? []).filter((m) => m.output_type === "video" && m.modes.some(
    (x) => x.ops.includes("lipsync") && (isClip ? !x.ops.includes("avatar") : x.ops.includes("avatar"))));
  const first = defaultModel(models, isClip ? "sync-lipsync-3" : "kling-avatar-2");
  const picked = (chosen ?? (first ? [first] : [])).filter((id) => models.some((m) => m.id === id));
  const hasSpeech = speech === "script" ? script.trim().length > 0 : recording.length > 0;

  const body: RunCreate | null = (source || star) && hasSpeech && picked.length ? {
    recipe: "talking_shot",
    input: {
      ...(star ? { character: star.slug } : isClip ? { video_asset_id: source.id } : { image_asset_id: source.id }),
      ...(speech === "script" ? { script: script.trim(), voice_model: VOICE_MODEL, voice: voice ? { voice_id: voice } : {} }
        : { audio_asset_id: recording[0].id }),
      prompt: prompt.trim(), models: picked.map((model_id) => ({ model_id })),
    },
  } : null;
  const quote = useRunQuote(body);

  const voiceName = registry?.models.find((m) => m.id === VOICE_MODEL)?.name ?? VOICE_MODEL;
  const toggle = (id: string) => set({
    models: picked.includes(id) ? picked.filter((m) => m !== id) : [...picked, id].slice(-MAX_MODELS) });
  /** Someone else speaks: with another kind of model perhaps, and in their own voice. */
  const speaks = (next: Pick<LipsyncForm, "who" | "character">) => set({
    ...next, models: null, runId: null, ...(star || next.character ? { voice: undefined } : {}) });

  return (
    <div className="grid h-full grid-cols-1 max-lg:overflow-y-auto lg:grid-cols-[minmax(0,1fr)_360px]">
      <div className="p-6 scrollbar-quiet lg:min-h-0 lg:overflow-y-auto">
        <div className="flex max-w-3xl flex-col gap-6">
          <div className="flex flex-wrap items-end gap-x-6 gap-y-4">
            <MediaSlotField slot={WHO} value={who} onAdd={(a) => speaks({ who: [a], character: null })}
                            onRemove={() => speaks({ who: [], character: null })} />
            <Field label="Or one of your characters" htmlFor="lipsync-character">
              <Select id="lipsync-character" value={star?.slug ?? ""} onChange={(slug) => speaks({ who: [], character: slug || null })}
                      options={[
                        { value: "", label: characters?.length ? "None" : "No saved characters yet" },
                        ...(characters ?? []).map((c) => ({ value: c.slug, disabled: !hasPictures(c),
                                                            label: `${c.name} (@${c.slug})${hasPictures(c) ? "" : ", no picture yet"}` })),
                      ]} />
            </Field>
          </div>
          <section className="flex flex-col gap-3">
            <Segmented label="Speech" value={speech} options={["script", "recording"] as const}
                       render={(v) => (v === "script" ? "Type a script" : "Use a recording")} onChange={(v) => set({ speech: v })} />
            {speech === "script" ? (
              <Field label="What they say" htmlFor="lipsync-script" hint={`${script.trim().length} of 5000 characters`}>
                <textarea id="lipsync-script" value={script} onChange={(e) => set({ script: e.target.value })} rows={5} maxLength={5000}
                          placeholder="The lamp has burned every night for forty years. Tonight it goes dark."
                          className="resize-y rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 py-2 text-sm leading-relaxed outline-none placeholder:text-faint focus:border-tungsten/60" />
              </Field>
            ) : (
              <MediaSlotField slot={RECORDING} value={recording} onAdd={(a) => set({ recording: [a] })} onRemove={() => set({ recording: [] })} />
            )}
          </section>
          {runId ? <Result key={runId} runId={runId} /> : (
            <p className="text-sm text-muted">
              {source || star ? "Pick a model on the right, then start. The take lands here next to the original."
                : "Add a portrait, a drawing or a clip with a visible face, or pick a character."}
            </p>
          )}
        </div>
      </div>

      <aside className="flex flex-col gap-5 border-t border-line-soft p-5 scrollbar-quiet lg:min-h-0 lg:overflow-y-auto lg:border-t-0 lg:border-l">
        <Field label={isClip ? "Lip sync with" : "Animate with"} hint={`Pick up to ${MAX_MODELS} to compare them.`}>
          {models.length ? (
            <ul className="flex flex-col gap-1.5">
              {models.map((m) => (
                <li key={m.id}>
                  <button type="button" onClick={() => toggle(m.id)} aria-pressed={picked.includes(m.id)}
                          className={cn("flex w-full flex-col rounded-[var(--radius-control)] border px-3 py-2 text-left",
                                        picked.includes(m.id) ? "border-tungsten/60 bg-raised" : "border-line-soft hover:border-line")}>
                    <span className="text-sm text-chalk">{m.name}</span>
                    <span className="line-clamp-2 text-2xs text-faint">{m.description}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : <p className="text-2xs text-faint">Add who speaks first.</p>}
        </Field>
        {speech === "script" && (
          <VoicePicker value={voice} onChange={(v) => set({ voice: v })} label={voice ? `Voice (on ${voiceName})` : "Voice"} allowNone={Boolean(star)}
                       noneLabel={ownVoice ? `${star!.name}’s own voice` : "The default voice"} />
        )}
        {!isClip && (
          <Field label="How they move (optional)" htmlFor="lipsync-prompt">
            <textarea id="lipsync-prompt" value={prompt} onChange={(e) => set({ prompt: e.target.value })} rows={2} maxLength={1000}
                      placeholder="Leans in and speaks quietly, small hand gestures"
                      className="resize-y rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 py-2 text-sm outline-none placeholder:text-faint focus:border-tungsten/60" />
          </Field>
        )}
        <div className="mt-auto flex flex-col gap-2">
          <p className={cn("text-2xs", quote.error ? "text-fault" : "text-faint")}>
            {body && quoteText(quote, ["generation", "generations"])}
          </p>
          <Button tone="primary" onClick={() => body && void start.go(body, quote)}
                  disabled={!body || quote.count == null || Boolean(quote.error) || start.pending}>
            Make it speak{quotePrice(quote) && ` · ${quotePrice(quote)}`}
          </Button>
        </div>
      </aside>
    </div>
  );
}

/** The run's take beside what it was made from: how far it is, the pick between several, then the result. */
function Result({ runId }: { runId: string }) {
  const { data: run } = useRun(runId);
  const spoke = run?.input as { video_asset_id?: string | null; image_asset_id?: string | null } | undefined;
  const isClip = Boolean(spoke?.video_asset_id);
  const { data: source } = useAsset(spoke?.video_asset_id ?? spoke?.image_asset_id ?? undefined);
  const answer = useAnswerCheckpoint();
  const cancel = useCancelRun();
  const [view, setView] = useState<"result" | "source" | "both">("result");
  const result = useRef<HTMLVideoElement>(null);
  const original = useRef<HTMLVideoElement>(null);
  if (!run) return null;
  const assets = new Map(run.steps.flatMap((s) => s.assets).map((a) => [a.id, a]));
  const take = assets.get(String(run.output.asset_id ?? ""));
  const pick = run.steps.find((s) => s.kind === "checkpoint" && s.status === "waiting");

  // the original clip follows the take, so the two play side by side in step
  const follow = (play: boolean) => {
    if (!original.current || !result.current || !isClip) return;
    original.current.currentTime = result.current.currentTime;
    void (play ? original.current.play() : Promise.resolve(original.current.pause())).catch(() => undefined);
  };

  const everyStep = <Link href={`/runs/${run.id}`} className="text-2xs text-muted hover:text-chalk">See every step</Link>;
  if (run.status === "failed" || run.status === "canceled") {
    return (
      <div className="flex flex-wrap items-center gap-3">
        <p className={cn("text-sm", run.error ? "text-fault" : "text-muted")}>{run.error || "Canceled."}</p>
        {everyStep}
      </div>
    );
  }
  if (pick) {
    return (
      <section className="flex flex-col gap-3">
        <h2 className="text-sm text-chalk">Pick the take you like</h2>
        <ul className="grid gap-3 sm:grid-cols-2">
          {(pick.options ?? []).map((o) => {
            const a = assets.get(String(o.value));
            return (
              <li key={String(o.value)} className="flex flex-col gap-2">
                {a && <video src={mediaUrl(a.url)} poster={mediaUrl(a.poster_url)} controls playsInline className="aspect-video w-full rounded-[var(--radius-frame)] bg-black" />}
                <Button size="sm" onClick={() => answer.mutate({ id: run.id, key: pick.key, choice: String(o.value) })}>
                  Keep {String(o.label)}
                </Button>
              </li>
            );
          })}
        </ul>
      </section>
    );
  }
  if (!take) {
    const now = run.steps.find((s) => s.kind === "generate" && s.status !== "succeeded");
    const held = run.steps.some((s) => s.status === "running" && s.generation_status === "unknown");
    return (
      <div className="flex flex-wrap items-center gap-3">
        <p className="flex items-center gap-2 text-sm text-muted" aria-live="polite">
          <LoaderCircle className="size-4 animate-spin text-tungsten" aria-hidden />
          {now?.label ?? "Starting"}
          <span className="tabular text-faint">{run.steps_done} of {run.steps_total} steps</span>
        </p>
        {everyStep}
        <Button size="sm" tone="danger" onClick={() => cancel.mutate(run.id)} disabled={cancel.isPending}>Cancel</Button>
        {held && (
          <p className="basis-full text-xs leading-relaxed text-tungsten">
            The provider hasn&rsquo;t confirmed a take, so it&rsquo;s held: sending it again could be paid twice. Its steps say
            what to do.
          </p>
        )}
      </div>
    );
  }
  const sourcePane = source && (isClip
    ? <video ref={original} src={mediaUrl(source.url)} muted playsInline controls={view === "source"} className="aspect-video w-full rounded-[var(--radius-frame)] bg-black object-contain" />
    // eslint-disable-next-line @next/next/no-img-element
    : <img src={mediaUrl(source.url)} alt="The original picture" className="aspect-video w-full rounded-[var(--radius-frame)] bg-black object-contain" />);
  const takePane = (
    <video ref={result} src={mediaUrl(take.url)} poster={mediaUrl(take.poster_url)} controls playsInline
           onPlay={() => follow(true)} onPause={() => follow(false)} onSeeked={() => follow(!result.current?.paused)}
           aria-label="The talking take" className="aspect-video w-full rounded-[var(--radius-frame)] bg-black object-contain" />
  );
  return (
    <section className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <Segmented label="Show" value={view} options={["result", "source", "both"] as const} onChange={setView}
                   render={(v) => (v === "result" ? "Take" : v === "source" ? "Original" : "Side by side")} />
        {everyStep}
      </div>
      {view === "both" ? <div className="grid gap-3 sm:grid-cols-2">{sourcePane}{takePane}</div>
        : view === "source" ? sourcePane : takePane}
      <Files run={run} asset={take} />
    </section>
  );
}
