"use client";

import { Scissors } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { mediaUrl } from "@/lib/api";
import { type CinemaDoc, type Shot } from "@/lib/cinema";
import type { SlotAsset } from "@/lib/draft";
import { useAsset, useModel, useRegistry } from "@/lib/queries";
import type { RunCreate } from "@/lib/runs";
import { MediaSlotField } from "@/components/create/MediaSlots";
import { quotePrice, quoteText, useRunQuote } from "@/components/runs/RunQuote";
import { VOICE_MODEL } from "@/components/voice/VoicePicker";
import { Button, Field, Segmented, Select, Slider, Toggle } from "@/components/ui/controls";
import type { Launch } from "./Editor";
import { linesRun, mergedDirection } from "./Storyboard";

type Written = "after" | "before" | "edit" | "sound";
type What = Written | "lines";
const NAMES: Record<What, string> = { after: "After", before: "Before", edit: "Edit", sound: "Sound", lines: "Lines" };
const MAX_REFERENCES = 4;

const COPY: Record<Written, { label: string; placeholder: string; go: string; hint: string }> = {
  after: { label: "What happens next", placeholder: "She lifts the lamp and turns toward the window",
           go: "Continue the take", hint: "Picks up from the take's last frame; the new take is both parts joined." },
  before: { label: "What happens just before", placeholder: "She comes up the last steps, out of breath",
            go: "Lead into the take", hint: "Draws a frame from a moment earlier, then animates from it into the take's first frame." },
  edit: { label: "What to change", placeholder: "Make it rain outside the windows",
          go: "Edit the take", hint: "An Edit Video model changes the take by instruction." },
  sound: { label: "What to hear (optional)", placeholder: "Waves on the rocks, gulls, wind",
           go: "Add sound", hint: "Made to match what happens on screen, with or without your words." },
};

/** The take held at the second being set, so a moment or a frame is picked by eye. */
function HeldAt({ url, seconds }: { url: string; seconds: number }) {
  const video = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    if (video.current) video.current.currentTime = seconds;
  }, [seconds]);
  return <video ref={video} src={url} muted playsInline preload="auto" aria-label={`The take at ${seconds.toFixed(1)} s`}
                className="max-h-52 w-full rounded-[var(--radius-frame)] bg-bay object-contain" />;
}

/** More of a picked take, or a changed version of it. Each result is a new take of the shot, made from this one. */
export function TakeActions({ projectId, doc, shot, takeId, launch }: {
  projectId: string; doc: CinemaDoc; shot: Shot; takeId: string; launch: Launch;
}) {
  const { data: registry } = useRegistry();
  const lines = linesRun(projectId, doc, shot, takeId);
  const [chosen, setWhat] = useState<What>("after");
  const what = chosen === "lines" && !lines ? "after" : chosen;
  const [prompt, setPrompt] = useState("");
  const [seconds, setSeconds] = useState(4);
  const [moment, setMoment] = useState<[number, number] | null>(null); // only this part of the take changes
  const [frame, setFrame] = useState<number | null>(null); // the frame changed first, which the take then follows
  const [held, setHeld] = useState(0); // the second on show, the one last set
  const [given, setGiven] = useState<SlotAsset[]>([]);
  const op = what === "sound" ? "add_sound" : frame === null ? "instruction_edit" : "frame_edit";
  const keepsSpeech = (m: { tags: string[] }) => m.tags.includes("keeps-speech");
  const editors = (registry?.models ?? []).filter((m) => m.output_type === "video" && m.kind !== "virtual"
    && m.modes.some((x) => x.ops.includes(op))).sort((a, b) => Number(keepsSpeech(b)) - Number(keepsSpeech(a)));
  const [picked, setPicked] = useState<Record<string, string>>({});
  const editModel = picked[op] ?? editors[0]?.id ?? "";
  const slots = useModel(editModel).data?.modes.find((m) => m.ops.includes(op as never))?.medias ?? [];
  const references = slots.find((s) => s.role === "image_references");

  // the times stay in the take, and the moment as long as the model takes, whichever take and model are picked
  const { data: take } = useAsset(takeId);
  const clip = slots.find((s) => s.role === "input_video");
  const length = (take?.duration_ms ?? 0) / 1000;
  const shortest = Math.max(1, clip?.min_duration_s ?? 0);
  const from = moment ? Math.min(moment[0], Math.max(0, length - shortest)) : 0;
  const latest = Math.min(length, from + (clip?.max_duration_s ?? length));
  const to = moment ? Math.min(Math.max(moment[1], from + shortest), latest) : length;
  const step = 1 / (take?.fps ?? 24);
  const at = frame === null ? null : Math.min(Math.max(frame, from), to - step);
  const params = { ...doc.settings.model_params, aspect_ratio: doc.settings.aspect_ratio, resolution: doc.settings.resolution };
  const film = useModel(doc.settings.model_id).data?.name ?? doc.settings.model_id;
  const image = useModel(doc.settings.image_model_id).data?.name ?? doc.settings.image_model_id;

  const nameOf = (id: string) => registry?.models.find((m) => m.id === id)?.name ?? id;
  const seconds1 = (v: number) => `${v.toFixed(1)} s`;

  // priced before anything is written: the words don't change what it costs
  const body = (text: string): RunCreate => {
    if (what === "lines") return lines!;
    const common = { project_id: projectId, shot_key: shot.id, take_asset_id: takeId, prompt: text };
    if (what === "sound") return { recipe: "cinema_edit", input: { ...common, model_id: editModel } };
    return what === "edit" ? { recipe: "cinema_edit", input: {
        ...common, model_id: editModel, ...(moment && { start_s: from, end_s: to }),
        ...(at !== null && { frame_at: at, image_model_id: doc.settings.image_model_id }),
        ...(references && given.length > 0 && { reference_asset_ids: given.map((a) => a.id) }) } }
      : { recipe: "cinema_extend", input: {
          ...common, side: what, direction: mergedDirection(doc.settings, shot), model_id: doc.settings.model_id,
          params, duration: seconds, image_model_id: doc.settings.image_model_id } };
  };
  const changes = what === "edit" || what === "sound";
  const quote = useRunQuote(changes && !editModel ? null : body(prompt.trim() || "x"));

  async function go() {
    const text = prompt.trim();
    if (what === "lines") return void await launch({ ...body(text), confirm_cost_usd: quote.charged }, "Saying the lines");
    if (!text && what !== "sound") return;
    const started = await launch({ ...body(text), confirm_cost_usd: quote.charged },
                                 { after: "Continuing", before: "Leading in", edit: "Editing", sound: "Adding sound" }[what]);
    if (started) setPrompt(""); // refused, or waiting for a yes to a new price: the words stay
  }

  return (
    <section className="flex flex-col gap-3 rounded-[var(--radius-panel)] bg-panel p-3">
      <h3 className="text-xs text-muted">Change the take in the cut</h3>
      <Segmented label="Change" value={what} options={["after", "before", "edit", "sound", ...(lines ? ["lines" as const] : [])] as What[]}
                 onChange={setWhat} render={(v) => NAMES[v]} />
      {what === "lines" ? (
        <p className="text-xs leading-relaxed text-muted">
          Says the shot&rsquo;s lines, as they&rsquo;re written now, over this take: its mouths follow the words and nothing is
          filmed again. They replace the take&rsquo;s own sound.
        </p>
      ) : (
        <Field label={COPY[what].label} htmlFor="take-change" hint={COPY[what].hint}>
          <textarea id="take-change" value={prompt} onChange={(e) => setPrompt(e.target.value)} rows={2} placeholder={COPY[what].placeholder}
                    className="resize-y rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 py-2 text-sm outline-none placeholder:text-faint focus:border-tungsten/60" />
        </Field>
      )}
      {what === "edit" && take?.url && (
        <>
          {length > shortest && (
            <Toggle label="Only one moment" hint="The rest of the take stays as it is, and so does its sound."
                    checked={moment !== null}
                    onChange={(on) => { setMoment(on ? [0, Math.max(shortest, length / 2)] : null); setHeld(0); }} />
          )}
          <Toggle label="Change one frame first" hint="It’s drawn from your words and shown to you; then the take follows it."
                  checked={at !== null} onChange={(on) => { setFrame(on ? from : null); setHeld(from); }} />
          {(moment || at !== null) && <HeldAt url={mediaUrl(take.url)!} seconds={held} />}
          {moment && (
            <>
              <Field label="From" htmlFor="moment-from">
                <Slider id="moment-from" value={from} min={0} max={length - shortest} step={0.1} format={seconds1}
                        onChange={(v) => { setMoment([v, moment[1]]); setHeld(v); }} />
              </Field>
              <Field label="To" htmlFor="moment-to">
                <Slider id="moment-to" value={to} min={from + shortest} max={latest} step={0.1} format={seconds1}
                        onChange={(v) => { setMoment([from, v]); setHeld(v); }} />
              </Field>
            </>
          )}
          {at !== null && (
            <Field label="The frame at" htmlFor="frame-at" hint={`Drawn by ${image}. Change it in Film settings.`}>
              <Slider id="frame-at" value={at} min={from} max={to - step} step={step} format={(v) => `${v.toFixed(2)} s`}
                      onChange={(v) => { setFrame(v); setHeld(v); }} />
            </Field>
          )}
          {references && (
            <MediaSlotField slot={{ ...references, label: "Pictures it should use (optional)", max: Math.min(MAX_REFERENCES, references.max ?? 1) }}
                            value={given} onAdd={(a) => setGiven((g) => [...g, a])}
                            onRemove={(id) => setGiven((g) => g.filter((a) => a.id !== id))} />
          )}
        </>
      )}
      {changes ? (
        <Field label={what === "sound" ? "Made by" : "Edit with"} htmlFor="take-editor"
               hint={what !== "sound" ? undefined : editors.some((m) => m.id === editModel && keepsSpeech(m))
                 ? "Keeps the speech the take already has." : "It can replace the take’s own sound, speech too."}>
          <Select id="take-editor" value={editModel} onChange={(id) => setPicked((p) => ({ ...p, [op]: id }))}
                  options={editors.map((m) => ({ value: m.id, label: m.name }))} />
        </Field>
      ) : what !== "lines" && (
        <Field label="New part">
          <Slider value={seconds} min={2} max={10} step={1} onChange={setSeconds} format={(v) => `${v} s`} />
        </Field>
      )}
      {!changes && (
        <p className="text-2xs text-faint">
          {what === "lines" ? `Voiced with ${nameOf(doc.settings.voice_model ?? VOICE_MODEL)} and lip-synced with ${nameOf(doc.settings.lipsync_model_id)}.`
            : `On ${film}${what === "before" ? `, with the earlier frame drawn by ${image}` : ""}.`} Change them in Film settings.
        </p>
      )}
      <Button size="sm" tone="primary" onClick={() => void go()} disabled={(what !== "lines" && what !== "sound" && !prompt.trim()) || (changes && !editModel)}>
        {what === "lines" ? "Say the lines" : COPY[what].go}{quotePrice(quote) && ` · ${quotePrice(quote)}`}
      </Button>
      <p className="-mt-1 text-2xs text-faint">{quoteText(quote, what === "lines" || (what === "edit" && at !== null) ? ["generation", "generations"] : ["take", "takes"])}</p>
      <Link href={`/swap?video=${takeId}&project=${projectId}&shot=${shot.id}`}
            className="flex items-center gap-1.5 text-2xs text-muted hover:text-chalk">
        <Scissors className="size-3.5" aria-hidden />
        Change one object instead, in Object swap
      </Link>
    </section>
  );
}
