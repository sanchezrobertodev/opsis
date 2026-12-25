"use client";

import { useState } from "react";
import { toast } from "sonner";
import { AI_LABEL, useFacelessCatalog } from "@/lib/faceless";
import { type Run, useReviseRun } from "@/lib/runs";
import { VoicePicker } from "@/components/voice/VoicePicker";
import { Button, Toggle } from "@/components/ui/controls";
import { quotePrice, quoteText, sameRequest, useReviseQuote } from "./RunQuote";

type Settings = {
  voice?: Record<string, unknown>; voice_model?: string; music?: boolean; captions?: boolean; thumbnail?: boolean;
  theme?: string; format?: string; ai_label?: string; posting_kit?: boolean;
};

/** What a finished video comes with (narrator, music, captions, label, posting texts, thumbnail), changed in place: only
 * what a change touches is made again. */
export function ChangeVideo({ run }: { run: Run }) {
  const input: Settings = { ai_label: "", posting_kit: false, ...run.input }; // a run made before they were there has none
  const there = run.output_asset?.kind === "video" && (run.status === "succeeded" || run.status === "failed");
  if (!there || !("captions" in input)) return null;
  return (
    <details className="mt-4 max-w-3xl rounded-[var(--radius-panel)] bg-panel p-4">
      <summary className="cursor-pointer text-sm text-chalk">Change this video</summary>
      <ChangeForm run={run} input={input} />
    </details>
  );
}

function ChangeForm({ run, input }: { run: Run; input: Settings }) {
  const { data: catalog } = useFacelessCatalog();
  const revise = useReviseRun();
  const [changes, setChanges] = useState<Settings>({});
  const s = { ...input, ...changes };
  const dirty = !sameRequest(s, input);
  const { quote } = useReviseQuote(run, dirty ? s : null);
  const patch = (c: Settings) => setChanges({ ...changes, ...c });
  const song = input.format === "song";
  const narrator = (s.voice?.voice_id as string | undefined) ?? catalog?.themes.find((t) => t.id === input.theme)?.voice_id;

  function update() {
    revise.mutate({ id: run.id, input: s }, {
      onSuccess: () => setChanges({}),
      onError: (err) => toast.error(err instanceof Error ? err.message : "Couldn't change it"),
    });
  }

  return (
    <div className="mt-4 flex flex-col gap-4">
      {s.voice && !song && (
        <VoicePicker label="Narrator" value={narrator} modelId={s.voice_model} noneLabel="The usual voice"
                     hint="Every line is read again. The pictures and clips stay, slowed or cut to the new reading."
                     onChange={(v) => patch({ voice: { ...s.voice, voice_id: v } })} />
      )}
      {s.music !== undefined && !song && (
        <Toggle label="Music" hint="A score ducked under the voice." checked={s.music} onChange={(v) => patch({ music: v })} />
      )}
      <Toggle label="Captions" hint="Burned in, with an SRT beside it." checked={Boolean(s.captions)}
              onChange={(v) => patch({ captions: v })} />
      <Toggle label="AI label" hint={`“${s.ai_label || input.ai_label || AI_LABEL}”, small in a corner from start to end.`}
              checked={Boolean(s.ai_label)} onChange={(v) => patch({ ai_label: v ? input.ai_label || AI_LABEL : "" })} />
      <Toggle label="Posting texts" hint="Titles, a description, a caption and hashtags, ready to copy." checked={Boolean(s.posting_kit)}
              onChange={(v) => patch({ posting_kit: v })} />
      {s.thumbnail !== undefined && (
        <Toggle label="Thumbnail" hint="Three options to pick from." checked={s.thumbnail} onChange={(v) => patch({ thumbnail: v })} />
      )}
      <div className="flex flex-wrap items-center gap-3">
        <p className="tabular flex-1 text-xs text-muted" aria-live="polite">
          {!dirty ? "Only what a change touches is made again."
            : quote.count === 0 && !quote.usd ? "Nothing is paid for: the video is put together again."
            : quoteText(quote, ["take", "takes"])}
        </p>
        <Button type="button" size="sm" tone="primary" onClick={update} disabled={!dirty || revise.isPending || Boolean(quote.error)}>
          Update the video{dirty && quotePrice(quote) && ` · ${quotePrice(quote)}`}
        </Button>
      </div>
    </div>
  );
}
