"use client";

import { Copy, Download, Forward, Share2 } from "lucide-react";
import { useState, useSyncExternalStore } from "react";
import { toast } from "sonner";
import { type Asset, downloadUrl, mediaUrl } from "@/lib/api";
import type { Run } from "@/lib/runs";
import { usable, UseIn } from "@/components/library/UseIn";
import { Button } from "@/components/ui/controls";
import { PostToYouTube } from "@/components/youtube/PostToYouTube";
import { canRedo, Redo } from "./Redo";

/** What comes with a result, by its name in `run.files`; the rest is the steps' own business. */
const FILES: Record<string, { label: string; hint: string }> = {
  master: { label: "Clean version", hint: "Nothing burned in: no captions, no label" },
  captions: { label: "Captions file", hint: "The words and their times (.srt), to upload as subtitles" },
  thumbnail: { label: "Thumbnail", hint: "The picture you picked" },
  audio: { label: "Voice", hint: "The speech on its own" },
};
const LINK = "inline-flex h-8 items-center gap-2 rounded-[var(--radius-control)] bg-raised px-3 text-xs font-medium hover:bg-line";

/** A result and what comes with it, to save, to hand to another app or to go on with here. */
export function Files({ run, asset }: { run: Run; asset: Asset }) {
  const name = asset.title ?? run.title;
  const [using, setUsing] = useState(false);
  return (
    <div className="mt-3 flex flex-wrap gap-2">
      {asset.kind === "video" && <ShareFile key={asset.id} asset={asset} name={name} />}
      <a href={downloadUrl(asset, name)} className={LINK}>
        <Download className="size-4" aria-hidden />
        Download
      </a>
      {Object.entries(FILES).map(([key, f]) => run.files[key] && (
        <a key={key} href={downloadUrl(run.files[key], `${name} (${f.label.toLowerCase()})`)} title={f.hint} className={LINK}>
          {f.label}
        </a>
      ))}
      {usable(asset) && (
        <Button size="sm" onClick={() => setUsing(true)}>
          <Forward className="size-4" aria-hidden />
          Use in…
        </Button>
      )}
      {asset.kind === "video" && <PostToYouTube key={`youtube-${asset.id}`} asset={asset} />}
      <UseIn asset={asset} open={using} onClose={() => setUsing(false)} />
    </div>
  );
}

const sharesVideos = () =>
  Boolean(navigator.canShare?.({ files: [new File([""], "video.mp4", { type: "video/mp4" })] }));

/** Hands the video to an app on this phone (TikTok, Instagram, Photos). In two taps: the browser opens its share sheet only
 * right after one, and by then the file has to be here. */
function ShareFile({ asset, name }: { asset: Asset; name: string }) {
  const can = useSyncExternalStore(() => () => {}, sharesVideos, () => false);
  const [file, setFile] = useState<File | "coming" | null>(null);
  if (!can) return null;

  async function fetchIt() {
    setFile("coming");
    try {
      const r = await fetch(mediaUrl(asset.url)!, { credentials: "include" });
      if (!r.ok) throw new Error(`The file didn’t come (${r.status}).`);
      setFile(new File([await r.blob()], `${name.replace(/[\\/:*?"<>|]+/g, " ").slice(0, 80).trim() || "video"}.mp4`, { type: "video/mp4" }));
    } catch (e) {
      setFile(null);
      toast.error(e instanceof Error ? e.message : "The file didn’t come");
    }
  }
  function share(ready: File) {
    navigator.share({ files: [ready] }).catch((e: unknown) => {
      if (!(e instanceof DOMException && e.name === "AbortError")) toast.error("This device couldn’t share it. Download it instead.");
    });
  }
  return (
    <Button size="sm" tone={file instanceof File ? "primary" : "quiet"} disabled={file === "coming"}
            onClick={() => (file instanceof File ? share(file) : void fetchIt())}>
      <Share2 className="size-4" aria-hidden />
      {file instanceof File ? "Ready: share it" : file === "coming" ? "Getting it ready…" : "Share"}
    </Button>
  );
}

type Post = { titles?: string[]; description?: string; caption?: string; hashtags?: string[] };

/** What to post the finished video with, each part ready to copy, and where each site asks whether it's made with AI. */
export function Posting({ run }: { run: Run }) {
  const step = run.steps.find((s) => s.key === "post" && s.status === "succeeded");
  if (!step || !run.output_asset) return null;
  const post = step.output as Post;
  const tags = (post.hashtags ?? []).join(" ");
  return (
    <section aria-label="Post it" className="mt-4 max-w-3xl rounded-[var(--radius-panel)] bg-panel p-4">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-sm text-chalk">Post it</h3>
        {canRedo(run, step) && <Redo run={run} step={step} />}
      </div>
      <div className="mt-3 flex flex-col gap-4">
        <Part name="Title" texts={post.titles ?? []} />
        <Part name="Description, for YouTube" texts={[`${post.description}\n\n${tags}`]} />
        <Part name="Caption, for TikTok, Reels and Shorts" texts={[`${post.caption}\n\n${tags}`]} />
      </div>
      <p className="mt-4 text-xs leading-relaxed text-muted">
        If it could pass for real footage, say it’s made with AI as you post it: “AI use” under Attributes on YouTube,
        “AI-generated content” under More options on TikTok, the “made with AI” label on Instagram, which doesn’t recommend
        such videos to new people without it.
      </p>
    </section>
  );
}

function Part({ name, texts }: { name: string; texts: string[] }) {
  return (
    <div>
      <p className="text-2xs text-faint">{name}</p>
      {texts.map((text) => (
        <div key={text} className="mt-1 flex items-start justify-between gap-3">
          <p className="min-w-0 text-sm leading-relaxed whitespace-pre-line [overflow-wrap:anywhere]">{text}</p>
          <Button size="sm" tone="ghost" className="shrink-0" aria-label={`Copy ${text.slice(0, 40)}`}
                  onClick={() => void navigator.clipboard.writeText(text).then(() => toast("Copied"))}>
            <Copy className="size-4" aria-hidden />
            Copy
          </Button>
        </div>
      ))}
    </div>
  );
}
