"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CirclePlay } from "lucide-react";
import Link from "next/link";
import { useId, useRef, useState } from "react";
import { toast } from "sonner";
import { api, type Asset, mediaUrl, unwrap } from "@/lib/api";
import { useRun } from "@/lib/runs";
import { bytes, DESCRIPTION_BYTES, type Post, tagsOf, TERMS, usePosts, useYouTube } from "@/lib/youtube";
import { Button, Dialog, Field, LoadFailed, Segmented, Toggle } from "@/components/ui/controls";

const BOX = "w-full rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 text-sm text-chalk outline-none focus:border-tungsten/60";
const WHEN = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const SEEN = { private: "Private", unlisted: "Unlisted", public: "Public", later: "Later" } as const;
type Seen = keyof typeof SEEN;

/** Sends a finished video to the user's channel, once they've looked over what goes with it, and says how it's getting on. */
export function PostToYouTube({ asset }: { asset: Asset }) {
  const [open, setOpen] = useState(false);
  const touchedRef = useRef(false);
  const { data: posts = [] } = usePosts(asset.id);
  const last = posts.find((p) => !p.mock) ?? posts.at(0); // a stand-in made since says nothing of the one that's up
  const close = () => { touchedRef.current = false; setOpen(false); };
  return (
    <>
      <Button size="sm" disabled={last?.status === "uploading"} onClick={() => setOpen(true)}>
        <CirclePlay className="size-4" aria-hidden />
        Post to YouTube
      </Button>
      {last && <State post={last} />}
      <Dialog open={open} onClose={close} title="Post to YouTube" wide
              keepOpen={() => touchedRef.current && !window.confirm("Close without posting it?")}>
        <Ready asset={asset} posts={posts} last={last} touchedRef={touchedRef} onDone={close} />
      </Dialog>
    </>
  );
}

function State({ post }: { post: Post }) {
  const qc = useQueryClient();
  const stop = useMutation({
    mutationFn: () => unwrap(api.POST("/youtube/posts/{post_id}/stop", { params: { path: { post_id: post.id } } })),
    onError: (e) => toast.error(e instanceof Error ? e.message : "Couldn’t stop it"),
    onSettled: () => qc.invalidateQueries({ queryKey: ["posts", post.asset_id] }),
  });
  const seen = post.publish_at && new Date(post.publish_at) > new Date() ? `public from ${WHEN.format(new Date(post.publish_at))}`
    : post.publish_at ? "public" : SEEN[post.privacy].toLowerCase();
  const text = {
    uploading: `On its way to YouTube: ${Math.round(post.sent * 100)}%`,
    processing: `On YouTube (${seen}), which is still working on it.`,
    posted: `On YouTube (${seen}).`,
    failed: "Not on YouTube:",
    canceled: "Stopped before it was on YouTube.",
    unknown: "It may be on YouTube.",
  }[post.status];
  return (
    <p role="status" className={`order-last flex basis-full flex-wrap items-center gap-x-2 gap-y-1 text-xs ${post.status === "failed" ? "text-fault" : "text-muted"}`}>
      {post.mock ? "A stand-in for a post: Generation wasn’t live, so nothing went to YouTube." : text}
      {post.note && <span>{post.note.replace(/\.?$/, ".")}</span>}
      {post.url && <a href={post.url} target="_blank" rel="noreferrer" className="text-chalk underline">Watch it</a>}
      {post.status === "uploading" && !post.mock && post.sent < 1 && (
        <Button size="sm" tone="ghost" disabled={stop.isPending} onClick={() => stop.mutate()}>Stop</Button>
      )}
    </p>
  );
}

/** The form, once what it starts from is here: the channel, and what the video's run wrote to post it with. */
function Ready({ asset, posts, last, touchedRef, onDone }: {
  asset: Asset; posts: Post[]; last?: Post; touchedRef: React.RefObject<boolean>; onDone: () => void;
}) {
  const youtube = useYouTube();
  const madeBy = (asset.metadata as { pipeline_run_id?: string } | null)?.pipeline_run_id;
  const run = useRun(madeBy);
  if (youtube.error) return <LoadFailed what="your YouTube settings" error={youtube.error} retry={youtube.refetch} />;
  if (!youtube.data || (madeBy && run.isPending)) return <p>Loading&hellip;</p>;
  if (youtube.data.live && !youtube.data.channel) {
    return (
      <p>
        No channel is connected yet. Connect yours in{" "}
        <Link href="/settings/youtube" className="text-chalk underline">Settings &rsaquo; YouTube</Link>, then come back here.
      </p>
    );
  }
  const step = run.data?.steps.find((s) => s.key === "post" && s.status === "succeeded");
  return <Form asset={asset} posts={posts} last={last} written={(step?.output ?? {}) as Written}
               thumbnail={run.data?.files.thumbnail} channel={youtube.data.live ? youtube.data.channel : null}
               touchedRef={touchedRef} onDone={onDone} />;
}

type Written = { titles?: string[]; description?: string; hashtags?: string[] };

function Form({ asset, posts, last, written, thumbnail, channel, touchedRef, onDone }: {
  asset: Asset; posts: Post[]; last?: Post; written: Written; thumbnail?: Asset; channel: string | null;
  touchedRef: React.RefObject<boolean>; onDone: () => void;
}) {
  const qc = useQueryClient();
  const id = useId();
  const hashtags = written.hashtags ?? [];
  const [title, setTitle] = useState(last?.title ?? written.titles?.[0] ?? (asset.title ?? "").replace(/[<>]/g, "").slice(0, 100));
  const [description, setDescription] = useState(
    last?.description ?? [written.description, hashtags.join(" ")].filter(Boolean).join("\n\n"));
  const [tags, setTags] = useState((last?.tags ?? tagsOf(hashtags.join(","))).join(", "));
  const [seen, setSeen] = useState<Seen>(last?.privacy ?? "private");
  const [when, setWhen] = useState("");
  const [kids, setKids] = useState(last?.made_for_kids);
  const [synthetic, setSynthetic] = useState(last?.synthetic ?? true);
  const [cover, setCover] = useState(true);

  // one that's up already, or may be: posting makes another
  const there = channel ? posts.find((p) => !p.mock && ["processing", "posted", "unknown"].includes(p.status)) : undefined;
  const post = useMutation({
    mutationFn: () => unwrap(api.POST("/youtube/posts", { body: {
      asset_id: asset.id, title: title.trim(), description, tags: tagsOf(tags), made_for_kids: kids!, synthetic,
      privacy: seen === "later" ? "private" : seen, publish_at: seen === "later" ? new Date(when).toISOString() : null,
      cover_asset_id: cover && thumbnail ? thumbnail.id : null, channel, again: Boolean(there),
    } })),
    onSuccess: (made) => {
      qc.setQueryData<Post[]>(["posts", asset.id], (old) => [made, ...(old ?? [])]);
      toast(made.mock ? "Made a stand-in: nothing went to YouTube" : "It’s on its way to YouTube. You can close this page");
      onDone();
    },
    onError: (e) => {
      toast.error(e instanceof Error ? e.message : "Couldn’t post it");
      void qc.invalidateQueries({ queryKey: ["youtube"] }); // the form may be behind: say where it goes now
      void qc.invalidateQueries({ queryKey: ["posts", asset.id] });
    },
  });

  const over = bytes(description) - DESCRIPTION_BYTES;
  const missing = !title.trim() ? "Give it a title." : over > 0 ? `The description is ${over} too long.`
    : seen === "later" && !(when && new Date(when) > new Date()) ? "Say when it goes public: some time from now."
    : kids === undefined ? "Say whether it’s made for kids." : null;
  return (
    <form className="flex flex-col gap-5" onChange={() => { touchedRef.current = true; }}
          onSubmit={(e) => { e.preventDefault(); if (!missing) post.mutate(); }}>
      {there && (
        <p className="text-tungsten">
          {there.status === "unknown" ? "It may be on YouTube already: look in YouTube Studio first. " : "It’s on YouTube already. "}
          Posting it again makes a second video there.
        </p>
      )}
      <Field label="Title" htmlFor={`${id}-title`} aside={<span className="tabular text-2xs text-faint">{title.length} of 100</span>}>
        <input id={`${id}-title`} data-autofocus value={title} maxLength={100} onChange={(e) => setTitle(e.target.value.replace(/[<>]/g, ""))}
               className={`h-10 ${BOX}`} />
        {written.titles?.filter((t) => t !== title).map((t) => (
          <button key={t} type="button" onClick={() => setTitle(t)} className="text-left text-xs text-muted hover:text-chalk">
            Or: <span className="underline">{t}</span>
          </button>
        ))}
      </Field>
      <Field label="Description" htmlFor={`${id}-description`}>
        <textarea id={`${id}-description`} rows={7} value={description} className={`resize-y py-2 leading-relaxed ${BOX}`}
                  onChange={(e) => setDescription(e.target.value.replace(/[<>]/g, ""))} />
      </Field>
      <Field label="Tags, with commas between them" htmlFor={`${id}-tags`} hint="Viewers don’t see these; they help with misspelled searches.">
        <input id={`${id}-tags`} value={tags} onChange={(e) => setTags(e.target.value)} className={`h-10 ${BOX}`} />
      </Field>
      <div className="grid gap-5 sm:grid-cols-2">
        <Field label="Who can see it" hint={{ private: "Only you.", unlisted: "Anyone with the link.", public: "Everyone, at once.",
                                             later: "Private until the time you pick, then public." }[seen]}>
          <Segmented label="Who can see it" value={seen} options={Object.keys(SEEN) as Seen[]} onChange={setSeen} render={(v) => SEEN[v]} />
          {seen === "later" && (
            <input type="datetime-local" aria-label="When it goes public" value={when} onChange={(e) => setWhen(e.target.value)}
                   className={`h-10 ${BOX}`} />
          )}
        </Field>
        <Field label="Is it made for kids?" hint="YouTube asks this about every video. A “yes” turns off comments.">
          <Segmented label="Is it made for kids?" value={kids === undefined ? undefined : kids ? "Yes" : "No"} options={["Yes", "No"]}
                     onChange={(v) => setKids(v === "Yes")} />
        </Field>
      </div>
      <Toggle label="Say it’s made with AI" hint="YouTube wants this on whatever could pass for real footage."
              checked={synthetic} onChange={setSynthetic} />
      {thumbnail && (
        <div className="flex items-center gap-4">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={mediaUrl(thumbnail.thumb_url ?? thumbnail.url)} alt="" className="h-14 rounded-[var(--radius-control)]" />
          <div className="flex-1">
            <Toggle label="Use the thumbnail as its cover" hint="YouTube takes one from channels with a confirmed phone number."
                    checked={cover} onChange={setCover} />
          </div>
        </div>
      )}
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line-soft pt-4">
        <p className="max-w-sm text-2xs leading-relaxed text-faint">
          {missing ? <span className="text-muted">{missing}</span> : channel ? (
            <>
              It goes to <span className="text-chalk">{channel}</span>. By posting it you agree to{" "}
              <a href={TERMS} target="_blank" rel="noreferrer" className="underline hover:text-chalk">YouTube’s Terms of Service</a>.
            </>
          ) : "Generation isn’t live, so this is a stand-in: nothing goes to YouTube."}
        </p>
        <Button type="submit" tone="primary" disabled={Boolean(missing) || post.isPending}>
          {there ? "Post it again" : "Post it"}
        </Button>
      </div>
    </form>
  );
}
