"use client";

import { ArrowLeftToLine, ArrowRightToLine, Scissors, Wand2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { type CinemaDoc, type Shot } from "@/lib/cinema";
import { useModel, useRegistry } from "@/lib/queries";
import type { RunCreate } from "@/lib/runs";
import { quotePrice, quoteText, useRunQuote } from "@/components/runs/RunQuote";
import { VOICE_MODEL } from "@/components/voice/VoicePicker";
import { Button, Field, Segmented, Select, Slider } from "@/components/ui/controls";
import type { Launch } from "./Editor";
import { linesRun, mergedDirection } from "./Storyboard";

type Written = "after" | "before" | "edit";
type What = Written | "lines";

const COPY: Record<Written, { label: string; placeholder: string; go: string; hint: string }> = {
  after: { label: "What happens next", placeholder: "She lifts the lamp and turns toward the window",
           go: "Continue the take", hint: "Picks up from the take's last frame; the new take is both parts joined." },
  before: { label: "What happens just before", placeholder: "She comes up the last steps, out of breath",
            go: "Lead into the take", hint: "Draws a frame from a moment earlier, then animates from it into the take's first frame." },
  edit: { label: "What to change", placeholder: "Make it rain outside the windows",
          go: "Edit the take", hint: "An Edit Video model changes the whole take by instruction." },
};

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
  const editors = (registry?.models ?? []).filter((m) => m.output_type === "video" && m.kind !== "virtual"
    && m.modes.some((x) => x.ops.includes("instruction_edit")));
  const [editor, setEditor] = useState<string | null>(null);
  const editModel = editor ?? editors[0]?.id ?? "";
  const params = { ...doc.settings.model_params, aspect_ratio: doc.settings.aspect_ratio, resolution: doc.settings.resolution };
  const film = useModel(doc.settings.model_id).data?.name ?? doc.settings.model_id;
  const image = useModel(doc.settings.image_model_id).data?.name ?? doc.settings.image_model_id;

  const nameOf = (id: string) => registry?.models.find((m) => m.id === id)?.name ?? id;
  const icon = lines ? "hidden" : "mr-1 inline size-3.5"; // four names fill the row by themselves

  // priced before anything is written: the words don't change what it costs
  const body = (text: string): RunCreate => {
    if (what === "lines") return lines!;
    const common = { project_id: projectId, shot_key: shot.id, take_asset_id: takeId, prompt: text };
    return what === "edit" ? { recipe: "cinema_edit", input: { ...common, model_id: editModel } }
      : { recipe: "cinema_extend", input: {
          ...common, side: what, direction: mergedDirection(doc.settings, shot), model_id: doc.settings.model_id,
          params, duration: seconds, image_model_id: doc.settings.image_model_id } };
  };
  const quote = useRunQuote(what === "edit" && !editModel ? null : body(prompt.trim() || "x"));

  async function go() {
    const text = prompt.trim();
    if (what === "lines") return void await launch({ ...body(text), confirm_cost_usd: quote.charged }, "Saying the lines");
    if (!text) return;
    const started = await launch({ ...body(text), confirm_cost_usd: quote.charged },
                                 what === "edit" ? "Editing" : what === "after" ? "Continuing" : "Leading in");
    if (started) setPrompt(""); // refused, or waiting for a yes to a new price: the words stay
  }

  return (
    <section className="flex flex-col gap-3 rounded-[var(--radius-panel)] bg-panel p-3">
      <h3 className="text-xs text-muted">Change the take in the cut</h3>
      <Segmented label="Change" value={what} options={["after", "before", "edit", ...(lines ? ["lines" as const] : [])] as What[]} onChange={setWhat}
                 render={(v) => (v === "after" ? <><ArrowRightToLine className={icon} aria-hidden />After</>
                   : v === "before" ? <><ArrowLeftToLine className={icon} aria-hidden />Before</>
                     : v === "edit" ? <><Wand2 className={icon} aria-hidden />Edit</> : "Lines")} />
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
      {what === "edit" ? (
        <Field label="Edit with" htmlFor="take-editor">
          <Select id="take-editor" value={editModel} onChange={setEditor} options={editors.map((m) => ({ value: m.id, label: m.name }))} />
        </Field>
      ) : what !== "lines" && (
        <Field label="New part">
          <Slider value={seconds} min={2} max={10} step={1} onChange={setSeconds} format={(v) => `${v} s`} />
        </Field>
      )}
      {what !== "edit" && (
        <p className="text-2xs text-faint">
          {what === "lines" ? `Voiced with ${nameOf(doc.settings.voice_model ?? VOICE_MODEL)} and lip-synced with ${nameOf(doc.settings.lipsync_model_id)}.`
            : `On ${film}${what === "before" ? `, with the earlier frame drawn by ${image}` : ""}.`} Change them in Film settings.
        </p>
      )}
      <Button size="sm" tone="primary" onClick={() => void go()} disabled={what !== "lines" && (!prompt.trim() || (what === "edit" && !editModel))}>
        {what === "lines" ? "Say the lines" : COPY[what].go}{quotePrice(quote) && ` · ${quotePrice(quote)}`}
      </Button>
      <p className="-mt-1 text-2xs text-faint">{quoteText(quote, what === "lines" ? ["generation", "generations"] : ["take", "takes"])}</p>
      <Link href={`/swap?video=${takeId}&project=${projectId}&shot=${shot.id}`}
            className="flex items-center gap-1.5 text-2xs text-muted hover:text-chalk">
        <Scissors className="size-3.5" aria-hidden />
        Change one object instead, in Object swap
      </Link>
    </section>
  );
}
