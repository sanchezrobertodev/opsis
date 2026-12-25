"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, ExternalLink } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef } from "react";
import { toast } from "sonner";
import { api, unwrap } from "@/lib/api";
import { TERMS, useYouTube } from "@/lib/youtube";
import { KeyRow } from "@/components/shell/Providers";
import { Button, LoadFailed } from "@/components/ui/controls";

const LINK = "underline hover:text-chalk";
const failed = (e: unknown) => toast.error(e instanceof Error ? e.message : "That didn’t work");

/** Settings › YouTube: the user's own Google client, and the channel it may post to. */
export function YouTube() {
  const qc = useQueryClient();
  const router = useRouter();
  const back = useSearchParams();
  const status = useYouTube();
  const keys = useQuery({ queryKey: ["keys"], queryFn: () => unwrap(api.GET("/keys")) });
  const signIn = useMutation({
    mutationFn: () => unwrap(api.POST("/youtube/sign-in")),
    onSuccess: (page) => window.location.assign(page),
    onError: failed,
  });
  const connect = useMutation({
    mutationFn: (body: { code: string; state: string }) => unwrap(api.POST("/youtube/connect", { body })),
    onSuccess: async (now) => {
      await qc.cancelQueries({ queryKey: ["youtube"] }); // the page's own question may still be out, from before
      qc.setQueryData(["youtube"], now);
      toast(`Connected to ${now.channel}`);
    },
    onError: failed,
  });
  const disconnect = useMutation({
    mutationFn: () => unwrap(api.DELETE("/youtube")),
    onSuccess: (now) => {
      qc.setQueryData(["youtube"], now);
      qc.removeQueries({ queryKey: ["posts"] });
      toast("Disconnected from YouTube");
    },
    onError: failed,
  });

  // back from Google: what it sent works once, so it's used once and taken out of the address
  const used = useRef(false);
  const { mutate: finish } = connect;
  useEffect(() => {
    const [code, state, error] = ["code", "state", "error"].map((k) => back.get(k));
    if (used.current || !(error || (code && state))) return;
    used.current = true;
    if (code && state) finish({ code, state });
    else toast.error(error === "access_denied" ? "Google wasn’t given permission, so nothing changed" : `Google said: ${error}`);
    router.replace("/settings/youtube");
  }, [back, finish, router]);

  if (!status.data) {
    return status.error && <LoadFailed what="the YouTube settings" error={status.error} retry={status.refetch} className="mt-0" />;
  }
  const { channel, client, live, return_url } = status.data;
  const mine = keys.data?.filter((k) => k.setting.startsWith("youtube_")) ?? [];

  return (
    <section className="space-y-6" aria-labelledby="youtube-title">
      <div>
        <h2 id="youtube-title" className="type-title text-xl">YouTube</h2>
        <p className="mt-1 max-w-2xl text-xs leading-relaxed text-muted">
          Post finished videos to your own channel from here, then see on their run’s page where viewers leave. Nothing is
          ever posted without your click.
        </p>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-4 rounded-[var(--radius-panel)] bg-panel p-4">
        <div className="min-w-0">
          <p className="text-sm">{channel ?? (connect.isPending ? "Connecting…" : "No channel connected")}</p>
          <p className="mt-0.5 text-2xs text-faint">
            {channel ? "Videos go to this channel." : client ? "Google asks you what the studio may do." : "Make a Google client first, as below."}
            {!live && " Generation isn’t live, so a post is a stand-in: nothing goes to YouTube."}
          </p>
        </div>
        {channel ? (
          <Button size="sm" tone="ghost" disabled={disconnect.isPending} onClick={() => {
            if (window.confirm("Disconnect YouTube? Opsis can no longer post, and forgets your channel and what was posted from here. The videos stay on YouTube.")) disconnect.mutate();
          }}>
            Disconnect
          </Button>
        ) : (
          <Button size="sm" tone="primary" disabled={!client || signIn.isPending || connect.isPending} onClick={() => signIn.mutate()}>
            Connect your channel
          </Button>
        )}
      </div>

      <div className="space-y-3">
        <h3 className="text-sm">Your Google client</h3>
        <p className="max-w-2xl text-xs leading-relaxed text-muted">
          The studio signs in as an app of your own, so no one else’s stands between it and your channel. It’s free and you make it once.
        </p>
        <ol className="max-w-2xl list-decimal space-y-2 pl-5 text-xs leading-relaxed text-muted marker:text-faint">
          <li>
            In a new Google Cloud project, switch on the{" "}
            <Out href="https://console.cloud.google.com/apis/library/youtube.googleapis.com">YouTube Data API</Out> and the{" "}
            <Out href="https://console.cloud.google.com/apis/library/youtubeanalytics.googleapis.com">YouTube Analytics API</Out>.
          </li>
          <li>
            Under <Out href="https://console.cloud.google.com/auth/audience">Audience</Out>, choose <b className="font-medium text-chalk">Personal</b>:
            only your own account can use it, Google reviews nothing, and the sign-in doesn’t run out after a week. It can’t be
            changed later, so use a project of its own.
          </li>
          <li>
            Under <Out href="https://console.cloud.google.com/auth/clients">Clients</Out>, make one of the type{" "}
            <b className="font-medium text-chalk">Web application</b> with this authorized redirect URI:
            <span className="mt-1 flex items-center gap-2">
              <code className="min-w-0 rounded-[var(--radius-control)] bg-bay px-2 py-1 text-chalk [overflow-wrap:anywhere]">{return_url}</code>
              <Button size="sm" tone="ghost" aria-label="Copy the redirect URI"
                      onClick={() => void navigator.clipboard?.writeText(return_url).then(() => toast("Copied"))}>
                <Copy className="size-4" aria-hidden />
              </Button>
            </span>
          </li>
          <li>Paste its ID and secret here.</li>
        </ol>
        {mine.length > 0 && (
          <ul aria-label="Your Google client" className="divide-y divide-line-soft rounded-[var(--radius-panel)] bg-panel">
            {mine.map((k) => <KeyRow key={k.setting} k={k} />)}
          </ul>
        )}
      </div>

      <p className="max-w-2xl text-2xs leading-relaxed text-faint">
        Opsis uses YouTube API Services. By posting you agree to{" "}
        <a href={TERMS} target="_blank" rel="noreferrer" className={LINK}>YouTube’s Terms of Service</a>;{" "}
        <a href="https://www.google.com/policies/privacy" target="_blank" rel="noreferrer" className={LINK}>Google’s Privacy Policy</a> says
        what Google keeps. What Opsis keeps stays on this server: the permission, encrypted, your channel’s name, what was posted from
        here and how it’s watched. Claude is shown how a video did only when you ask it for a lesson. Disconnecting deletes it all.
        You can also take the permission back on{" "}
        <a href="https://security.google.com/settings/security/permissions" target="_blank" rel="noreferrer" className={LINK}>Google’s page</a>.
      </p>
    </section>
  );
}

function Out({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-chalk underline">
      {children} <ExternalLink className="size-3" aria-hidden />
    </a>
  );
}
