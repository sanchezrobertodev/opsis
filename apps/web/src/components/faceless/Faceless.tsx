"use client";

import { Lightbulb, LoaderCircle } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/lib/api";
import { cn, usd } from "@/lib/cn";
import {
  AI_LABEL,
  type Channel,
  type EpisodeSettings,
  type TopicIdea,
  useChannelEpisodes,
  useChannels,
  useDeleteChannel,
  useFacelessCatalog,
  useSaveChannel,
  useSuggestTopics,
} from "@/lib/faceless";
import { useDebounced } from "@/lib/hooks";
import { useElements } from "@/lib/elements";
import { useModel, useRegistry } from "@/lib/queries";
import { RUN_STATUS_TEXT, type RunCreate, useEstimateRun, useStartRun } from "@/lib/runs";
import { useKept } from "@/lib/kept";
import { footageSizes, linesOf, modelFor } from "@/lib/studioKinds";
import { AspectPicker, Button, Dialog, Field, LoadFailed, OptionRow, Segmented, Select, Slider, Toggle } from "@/components/ui/controls";
import { statusTone } from "@/components/runs/Runs";
import { useClaudeCost } from "@/components/llm/ClaudeCost";
import { VoicePicker } from "@/components/voice/VoicePicker";
import { StyleCard } from "./StyleCard";

const WORDS_PER_MINUTE = 150;
const BLOCK_SECONDS = { stills: 6, motion: 8, song: 18 } as const; // a song section: a bar in, then 4 lines
const MAX_SONG_SECTIONS = 12; // faceless/writer.py:MAX_SECTIONS
const FORMAT_LABEL = { stills: "Narrated stills", motion: "Animated clips", song: "Song" } as const;
const FORMAT_HINT = {
  stills: "One illustration per spoken beat, with a slow camera move.",
  motion: "Each illustration animated into a clip as long as its narration.",
  song: "A sing-along song: each verse and chorus gets its picture, and the lyrics run as captions.",
} as const;
const SONG_THEMES = ["kids"]; // the themes with a song mode
const OPEN_SECONDS = 3;
const MAX_LINKS = 5; // pipelines/recipes/faceless.py:FacelessInput.links, as is what a link looks like
const WEB_LINK = /^(?=.{1,250}$)https?:\/\/[^\s/?#@]+\.[^\s/?#@]+([/?#]\S*)?$/;
const THEME = "storytelling"; // what a new page starts on
const STYLE = "watercolor-chronicle";
const UNCHANGED: Partial<EpisodeSettings> = {};

/** Topic or script in, narrated captioned episode out. Episodes are `faceless` runs, followed on the run page. */
export function Faceless() {
  const router = useRouter();
  const { data: catalog, error: catalogError, refetch: reloadCatalog } = useFacelessCatalog();
  const { data: registry } = useRegistry();
  const { data: channels, isPending: channelsPending } = useChannels();
  const startRun = useStartRun();

  // what's set here outlives the page: a pasted script or a series' settings aren't lost by looking elsewhere
  const [keptChannel, setChannelId] = useKept("faceless.channel");
  const [theme, setTheme] = useKept("faceless.theme", THEME);
  const [style, setStyle] = useKept("faceless.style", STYLE);
  const [own, setOwn] = useKept("faceless.own");
  const writeOwn = own === "1";
  const setWriteOwn = (v: boolean) => setOwn(v ? "1" : "");
  const { data: characters } = useElements("character");
  const [topic, setTopic] = useKept("faceless.topic");
  const [linkText, setLinkText] = useKept("faceless.links");
  const [script, setScript] = useKept("faceless.script");
  const [title, setTitle] = useKept("faceless.title");
  const [edited, setEdited] = useKept<Partial<EpisodeSettings>>("faceless.settings", UNCHANGED);
  const [voiceTouched, setVoiceTouched] = useKept("faceless.voice", false);
  const [confirm, setConfirm] = useState<number | null>(null);

  const channel = channels?.find((c) => c.id === keptChannel);
  const channelId = channels && !channel ? "" : keptChannel; // one deleted since: a one-off episode
  const themeInfo = catalog?.themes.find((t) => t.id === theme);
  // the catalog's defaults, with what was changed; a model replaced since is its successor
  const s = useMemo(() => {
    if (!catalog) return null;
    // a style that could pass for real footage says it isn't, unless that's switched off
    const label = catalog.styles.find((x) => x.id === style)?.lifelike ? AI_LABEL : "";
    // a channel's notes are read from it until they're typed over here: a lesson may have joined them since
    const all = { ...(catalog.defaults as unknown as EpisodeSettings), ai_label: label,
                  ...(channel && { notes: channel.notes }), ...edited };
    const now = (id: string) => modelFor(registry?.models ?? [], id)?.id ?? id;
    return { ...all, voice_model: now(all.voice_model), image_model: now(all.image_model),
             video_model: now(all.video_model), music_model: now(all.music_model) };
  }, [catalog, channel, edited, registry, style]);
  const voiceId = (s?.voice.voice_id as string | undefined) ?? themeInfo?.voice_id;
  const tier = (s?.voice.tier as string | undefined) ?? "standard";

  const patch = (p: Partial<EpisodeSettings>) => setEdited((e) => ({ ...e, ...p }));

  function applyChannel(c: Channel | undefined) {
    if (!c && s) patch({ notes: s.notes }); // like its other settings, they stay on screen
    setChannelId(c?.id);
    if (!c) return;
    const defaults = c.defaults as Partial<EpisodeSettings>;
    setTheme(c.theme);
    setStyle(c.style);
    setEdited(defaults);
    setVoiceTouched(Boolean(defaults.voice?.voice_id));
  }

  function backToDefaults() {
    setTheme(undefined);
    setStyle(undefined);
    setEdited(undefined);
    setVoiceTouched(undefined);
  }

  const imageModels = (registry?.models ?? []).filter((m) => m.output_type === "image" && m.modes.some((x) => x.ops.includes("t2i")));
  const videoModels = (registry?.models ?? []).filter((m) => m.output_type === "video" && m.modes.some((x) => x.animates));

  const { data: film } = useModel(s?.format === "motion" ? modelFor(videoModels, s.video_model)?.id : undefined);
  const footage = film ? footageSizes(film) : { sizes: [], own: null };
  const filmed = footage.sizes.find((size) => size === s?.footage) ?? footage.own;

  const links = useMemo(() => (writeOwn ? [] : linkText.split(/\s+/).filter(Boolean)), [writeOwn, linkText]);
  const notALink = links.find((l) => !WEB_LINK.test(l));
  const linkProblem = notALink ? `Not the link of a public web page: ${notALink}`
    : links.length > MAX_LINKS ? `Claude reads up to ${MAX_LINKS} links.` : null;
  const ready = s && themeInfo && !linkProblem && !(keptChannel && channelsPending) // its notes aren't here yet
    && (writeOwn ? script.trim().length > 20 : topic.trim().length > 2 || links.length > 0);
  const body: RunCreate | null = useMemo(() => {
    if (!ready || !s) return null;
    const voice = { ...s.voice, tier, ...(voiceTouched && voiceId ? { voice_id: voiceId } : {}) };
    return {
      recipe: "faceless",
      input: {
        ...s, voice, theme, style, channel_id: channelId || null,
        topic: writeOwn ? "" : topic.trim(),
        links,
        script: writeOwn ? script.trim() : null,
        title: title.trim() || null,
      },
    };
  }, [ready, s, tier, voiceTouched, voiceId, theme, style, channelId, writeOwn, topic, links, script, title]);
  const estimate = useEstimateRun(useDebounced(body, 400));
  // Claude's share of the price shown below: of the live price while the estimate is free
  const writing = !estimate.data ? 0
    : estimate.data.estimate_usd === 0 ? estimate.data.claude_live_usd : estimate.data.claude_usd;
  const problem = estimate.error instanceof ApiError
    ? ((estimate.error.body as { errors?: string[] })?.errors ?? [estimate.error.message]).join(" ")
    : null;
  // what Claude writes: the script unless it's yours, then its picture plan; a song's lyrics come with their pictures
  const reads = !writeOwn && (Boolean(s?.research) || links.length > 0);
  const claudeSteps = [
    ...(reads ? ["faceless.research"] : []),
    ...(s?.format === "song" ? (writeOwn ? [] : ["faceless.song"]) : writeOwn ? ["faceless.plan"] : ["faceless.script", "faceless.plan"]),
    ...(s?.posting_kit ? ["video.post"] : []),
  ];
  const claude = useClaudeCost(...claudeSteps);

  async function go(confirmCost?: number) {
    if (!body) return;
    try {
      const run = await startRun.mutateAsync({ ...body, confirm_cost_usd: confirmCost ?? null });
      setTopic("");
      setLinkText("");
      setScript("");
      setTitle("");
      router.push(`/runs/${run.id}`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setConfirm((err.body as { estimate_usd: number }).estimate_usd);
        return;
      }
      toast.error(err instanceof Error ? err.message : "Could not start the episode");
    }
  }

  if (catalogError && !catalog) {
    return <div className="p-6"><LoadFailed what="the themes and styles" error={catalogError} retry={reloadCatalog} /></div>;
  }
  if (!catalog || !s) return null;
  const song = s.format === "song";

  const minutes = writeOwn ? script.trim().split(/\s+/).filter(Boolean).length / WORDS_PER_MINUTE : s.minutes;
  // same guess as the recipe's estimate: ~6 characters a word, read at 14.5 characters a second
  const blocks = Math.min(song ? MAX_SONG_SECTIONS : Infinity,
                          Math.max(1, Math.ceil((minutes * WORDS_PER_MINUTE * 6) / 14.5 / BLOCK_SECONDS[s.format])));
  const modelName = (id: string) => modelFor(registry?.models ?? [], id)?.name ?? id;
  const madeWith = [
    claudeSteps.length > 0 && `${claude.name} (${reads ? "research, " : ""}${song ? "lyrics" : writeOwn ? "plan" : "script and plan"}${claude.price ? `; ${claude.price}` : ""})`,
    !song && `${modelName(s.voice_model)} (voice)`,
    `${modelName(s.image_model)} (pictures)`,
    s.format === "motion" && `${modelName(s.video_model)} (clips)`,
    (song || s.music) && `${modelName(s.music_model)} (${song ? "singing" : "music"})`,
  ].filter(Boolean).join(", ");

  return (
    <div className="grid h-full grid-cols-1 max-lg:overflow-y-auto lg:grid-cols-[minmax(0,1fr)_360px]">
      <div className="p-6 scrollbar-quiet lg:min-h-0 lg:overflow-y-auto">
        <div className="flex max-w-4xl flex-col gap-8">
          <ChannelBar
            channels={channels ?? []}
            channel={channel}
            onPick={(id) => applyChannel(channels?.find((c) => c.id === id))}
            current={{ theme, style, notes: s.notes, defaults: { ...s, voice: { ...s.voice, tier,
              ...(voiceTouched && voiceId ? { voice_id: voiceId } : {}) } } }}
            onSaved={applyChannel}
            onDeleted={() => applyChannel(undefined)}
            onReset={theme !== THEME || style !== STYLE || voiceTouched || Object.keys(edited).length > 0 ? backToDefaults : undefined}
          />

          <section className="flex flex-col gap-3">
            <div className="flex flex-wrap items-baseline justify-between gap-3">
              <h2 className="type-title text-lg">What&rsquo;s the episode about?</h2>
              <div className="w-72 max-w-full shrink-0">
                <Segmented
                  label="Script"
                  value={writeOwn ? "own" : "claude"}
                  options={["claude", "own"] as const}
                  render={(v) => (v === "claude" ? "Claude writes it" : song ? "I have lyrics" : "I have a script")}
                  onChange={(v) => setWriteOwn(v === "own")}
                />
              </div>
            </div>
            {writeOwn ? (
              <>
                <input
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="Title"
                  aria-label="Title"
                  className="h-10 rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 text-sm outline-none focus:border-tungsten/60"
                />
                <textarea
                  value={script}
                  onChange={(e) => setScript(e.target.value)}
                  rows={10}
                  aria-label={song ? "Lyrics" : "Script"}
                  placeholder={song ? "One paragraph per verse or chorus, one sung line per line. Start a paragraph with [Chorus] to name it."
                                    : "Paste the narration exactly as it should be read. Plain paragraphs; no scene labels."}
                  className="resize-y rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 py-2 text-sm leading-relaxed outline-none placeholder:text-faint focus:border-tungsten/60"
                />
                <p className="tabular text-2xs text-faint">
                  {song ? `${script.split("\n").filter((l) => l.trim() && !/^\[.*\]$/.test(l.trim())).length} sung lines`
                        : `${script.trim().split(/\s+/).filter(Boolean).length} words, about ${minutes.toFixed(1)} min read aloud`}
                </p>
              </>
            ) : (
              <>
                <TopicPicker theme={theme} channelId={channelId} topic={topic} onTopic={setTopic} notes={s.notes} />
                <Field label="Write it from links"
                       hint={`Articles or PDFs anyone can open, one per line, up to ${MAX_LINKS}. A long PDF costs more to read. With a link, the topic can stay empty.`}>
                  <textarea
                    value={linkText}
                    onChange={(e) => setLinkText(e.target.value)}
                    rows={2}
                    aria-label="Links to write it from"
                    aria-invalid={Boolean(linkProblem)}
                    placeholder="https://…"
                    spellCheck={false}
                    className="resize-y rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 py-2 text-sm leading-relaxed outline-none placeholder:text-faint focus:border-tungsten/60"
                  />
                </Field>
                <Toggle label="Research it on the web first" checked={s.research} onChange={(v) => patch({ research: v })}
                        hint="Claude searches, notes the facts with their sources, and writes only from those. You see them beside the script, and the posting texts list the sources." />
                <Field label="Notes for the writer" hint="Standing guidance: who it's for, the tone, what to leave out. A channel keeps them for every episode.">
                  <textarea
                    value={s.notes}
                    onChange={(e) => patch({ notes: e.target.value })}
                    maxLength={1000}
                    rows={2}
                    aria-label="Notes for the writer"
                    className="resize-y rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 py-2 text-sm leading-relaxed outline-none focus:border-tungsten/60"
                  />
                </Field>
              </>
            )}
          </section>

          <section className="flex flex-col gap-3">
            <h2 className="type-title text-lg">Theme</h2>
            <Segmented
              label="Theme"
              value={theme}
              options={catalog.themes.map((t) => t.id)}
              render={(v) => catalog.themes.find((t) => t.id === v)?.label}
              onChange={(v) => { setTheme(v); if (!SONG_THEMES.includes(v) && s.format === "song") patch({ format: "stills" }); }}
            />
            <p className="text-xs text-muted">{themeInfo?.summary}</p>
          </section>

          <section className="flex flex-col gap-3">
            <h2 className="type-title text-lg">Style</h2>
            <OptionRow label="Style" className="grid grid-cols-[repeat(auto-fill,minmax(min(176px,calc(50%-6px)),1fr))] gap-3">
              {catalog.styles.map((st) => (
                <StyleCard key={st.id} style={st} selected={st.id === style} onSelect={() => setStyle(st.id)} />
              ))}
            </OptionRow>
            <p className="text-2xs text-faint">The captions in each card are drawn the way that style burns them in.</p>
          </section>
        </div>
      </div>

      <aside className="flex flex-col gap-5 border-t border-line-soft p-5 scrollbar-quiet lg:min-h-0 lg:overflow-y-auto lg:border-t-0 lg:border-l">
        <Field label="Format" hint={FORMAT_HINT[s.format]}>
          <Segmented label="Format" value={s.format}
                     options={SONG_THEMES.includes(theme) ? (["stills", "motion", "song"] as const) : (["stills", "motion"] as const)}
                     render={(v) => FORMAT_LABEL[v]} onChange={(v) => patch({ format: v })} />
        </Field>
        {!writeOwn && (
          <Field label="Length">
            <Slider value={s.minutes} min={0.5} max={5} step={0.5}
                    onChange={(v) => patch({ minutes: v, ...(s.max_seconds != null ? { max_seconds: Math.round(v * 60) } : {}) })}
                    format={(v) => `${v} min`} />
            {!song && (
              <Toggle label="Hold to the length"
                      hint={`Once the narration is voiced, the exact length is known: more than a tenth over ${Math.round(s.minutes * 60)} s, it stops before ${s.format === "motion" ? "the clips" : "the cut"} so you can shorten it.`}
                      checked={s.max_seconds != null}
                      onChange={(v) => patch({ max_seconds: v ? Math.round(s.minutes * 60) : null })} />
            )}
          </Field>
        )}
        <Field label="Aspect">
          <AspectPicker value={s.aspect_ratio} options={["16:9", "9:16"]}
                        onChange={(v) => patch({ aspect_ratio: v as EpisodeSettings["aspect_ratio"] })} />
        </Field>
        {!song && <div className="space-y-2">
          <VoicePicker label="Narrator" value={voiceId}
                       hint={voiceTouched ? undefined : "The theme's voice. Pick another to keep it."}
                       onChange={(v) => { setVoiceTouched(true); patch({ voice: { ...s.voice, voice_id: v } }); }} />
          <Segmented label="Voice quality" value={tier} options={["standard", "turbo"] as const}
                     render={(v) => (v === "standard" ? "v4" : "v4 Turbo, half price")}
                     onChange={(v) => patch({ voice: { ...s.voice, tier: v } })} />
        </div>}
        {!song && (
          <Field label="Star" hint="A saved character, drawn from its pictures so it looks the same in every shot it's in.">
            <Select
              value={s.character ?? ""}
              onChange={(v) => patch({ character: v || null })}
              options={[
                { value: "", label: characters?.length ? "None" : "No saved characters yet" },
                ...(characters ?? []).map((c) => ({ value: c.slug, label: `${c.name} (@${c.slug})` })),
                // a channel's saved star that was since deleted: shown, so it can be seen and cleared
                ...(s.character && characters && !characters.some((c) => c.slug === s.character)
                  ? [{ value: s.character, label: `@${s.character} (no longer saved)` }] : []),
              ]}
            />
          </Field>
        )}
        <div className="flex flex-col gap-3">
          {!song && (
            <Toggle label="Open without narration" hint={`${OPEN_SECONDS} seconds of picture and sound first, then the narrator.`}
                    checked={s.open_seconds > 0} onChange={(v) => patch({ open_seconds: v ? OPEN_SECONDS : 0 })} />
          )}
          {!song && <Toggle label="Music" hint="A score ducked under the voice." checked={s.music} onChange={(v) => patch({ music: v })} />}
          {s.format === "motion" && (
            <Toggle label="Clip sound" hint="Each clip made with its own sound (animals, weather, footsteps), kept under the voice. It can cost more."
                    checked={s.clip_sound} onChange={(v) => patch({ clip_sound: v })} />
          )}
          <Toggle label="Captions" hint={song ? "The lyrics, burned in line by line. An SRT is saved too."
                                              : "Burned in, with the spoken word highlighted. An SRT is saved too."}
                  checked={s.captions} onChange={(v) => patch({ captions: v })} />
          <Toggle label="AI label" hint={`“${s.ai_label || AI_LABEL}”, small in a corner from start to end.`} checked={Boolean(s.ai_label)}
                  onChange={(v) => patch({ ai_label: v ? AI_LABEL : "" })} />
          <Toggle label="Thumbnail" hint="Three options to pick from at the end." checked={s.thumbnail}
                  onChange={(v) => patch({ thumbnail: v })} />
          <Toggle label="Posting texts" hint="Titles, a description, a caption and hashtags, ready to copy when it's done."
                  checked={s.posting_kit} onChange={(v) => patch({ posting_kit: v })} />
          {!writeOwn && (
            <Toggle label={song ? "Review the lyrics first" : "Review the script first"} hint="Read and edit it before any images are made."
                    checked={s.review_script} onChange={(v) => patch({ review_script: v })} />
          )}
          {s.format === "motion" && (
            <Toggle label="Look at the pictures first" hint="It stops once they're drawn, before any clip is paid for."
                    checked={s.review_pictures} onChange={(v) => patch({ review_pictures: v })} />
          )}
        </div>
        <details className="group text-sm">
          <summary className="cursor-pointer text-xs text-muted hover:text-chalk">Models and quality</summary>
          <div className="mt-3 flex flex-col gap-4">
            <Field label="Images">
              <Select value={s.image_model} options={imageModels.map((m) => ({ value: m.id, label: m.name }))}
                      onChange={(v) => patch({ image_model: v, image_params: {} })} />
            </Field>
            {s.format === "motion" && (
              <Field label="Animation">
                <Select value={s.video_model} options={videoModels.map((m) => ({ value: m.id, label: m.name }))}
                        onChange={(v) => patch({ video_model: v, video_params: {}, footage: null })} />
              </Field>
            )}
            {filmed && (
              <Field label="Clip size"
                     hint={linesOf(filmed) < linesOf(s.resolution)
                       ? `Filmed at ${filmed} and scaled up to ${s.resolution}.${footage.sizes.length > 1 ? " Bigger clips are sharper and cost more." : ` ${film?.name} films no bigger.`}`
                       : "A bigger clip is sharper and costs more."}>
                <Segmented label="Clip size" value={filmed} options={footage.sizes} onChange={(v) => patch({ footage: v })} />
              </Field>
            )}
            <Field label="Resolution">
              <Segmented label="Resolution" value={s.resolution} options={["720p", "1080p"] as const}
                         onChange={(v) => patch({ resolution: v })} />
            </Field>
            <Field label="Language">
              <input value={s.language} onChange={(e) => patch({ language: e.target.value })} aria-label="Language"
                     className="h-10 rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 text-sm outline-none focus:border-tungsten/60" />
            </Field>
          </div>
        </details>

        <div className="mt-auto space-y-3">
          <p className="text-2xs leading-relaxed text-faint">Made with {madeWith}.</p>
          <p className="text-xs leading-relaxed text-muted">
            {linkProblem ?? problem ? (
              <span className="text-fault">{linkProblem ?? problem}</span>
            ) : !body ? (
              writeOwn ? "Paste a script to see the cost." : "Give it a topic or a link to see the cost."
            ) : estimate.data ? (
              <>
                About {minutes.toFixed(1)} min in {blocks} {song ? "sections" : "blocks"}, {estimate.data.generations} takes
                {estimate.data.estimate_usd === 0 ? ", free on mock routes." : `, about ${usd(estimate.data.estimate_usd)}.`}
                {estimate.data.live_estimate_usd != null && estimate.data.estimate_usd === 0 &&
                  ` Live it would cost about ${usd(estimate.data.live_estimate_usd)}.`}
                {writing > 0 && ` Claude’s writing is about ${usd(writing)} of that.`}
              </>
            ) : (
              "Estimating…"
            )}
          </p>
          {confirm != null ? (
            <div className="flex gap-2">
              <Button tone="ghost" onClick={() => setConfirm(null)}>Cancel</Button>
              <Button tone="primary" className="flex-1" onClick={() => void go(confirm)} disabled={startRun.isPending}>
                Start for {usd(confirm)}
              </Button>
            </div>
          ) : (
            <Button tone="primary" size="lg" className="w-full" onClick={() => void go()}
                    disabled={!body || Boolean(problem) || startRun.isPending}>
              Make the episode
            </Button>
          )}
        </div>
      </aside>
    </div>
  );
}

function TopicPicker({ theme, channelId, topic, onTopic, notes }: {
  theme: string; channelId: string; topic: string; onTopic: (t: string) => void; notes: string;
}) {
  const suggest = useSuggestTopics();
  const claude = useClaudeCost("faceless.topics");
  const [ideas, setIdeas] = useState<TopicIdea[]>([]);
  async function ask() {
    try {
      const res = await suggest.mutateAsync({ theme, channel_id: channelId || null, notes });
      setIdeas(res.topics);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Claude couldn't suggest topics");
    }
  }
  return (
    <div className="flex flex-col gap-3">
      <div className="flex gap-2">
        <input
          value={topic}
          onChange={(e) => onTopic(e.target.value)}
          placeholder="A topic, a question, or a story idea"
          aria-label="Topic"
          className="h-11 min-w-0 flex-1 rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 text-sm outline-none placeholder:text-faint focus:border-tungsten/60"
        />
        <Button tone="quiet" onClick={() => void ask()} disabled={suggest.isPending}>
          {suggest.isPending ? <LoaderCircle className="size-4 animate-spin" aria-hidden /> : <Lightbulb className="size-4" aria-hidden />}
          Suggest
        </Button>
      </div>
      <p className="text-2xs text-faint">Suggest asks {claude.text}.</p>
      {ideas.length > 0 && (
        <ul className="grid gap-2 sm:grid-cols-2">
          {ideas.map((idea) => (
            <li key={idea.title}>
              <button
                type="button"
                onClick={() => onTopic(idea.title)}
                className={cn(
                  "flex w-full flex-col gap-1 rounded-[var(--radius-control)] border px-3 py-2.5 text-left transition-colors",
                  topic === idea.title ? "border-tungsten/60 bg-raised" : "border-line-soft hover:border-line",
                )}
              >
                <span className="text-sm text-chalk">{idea.title}</span>
                <span className="text-2xs leading-snug text-faint">{idea.angle}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ChannelBar({ channels, channel, onPick, current, onSaved, onDeleted, onReset }: {
  channels: Channel[];
  channel: Channel | undefined;
  onPick: (id: string) => void;
  current: { theme: string; style: string; notes: string; defaults: EpisodeSettings };
  onSaved: (c: Channel) => void;
  onDeleted: () => void;
  onReset?: () => void; // something is set differently from a new page
}) {
  const save = useSaveChannel();
  const remove = useDeleteChannel();
  const { data: episodes } = useChannelEpisodes(channel?.id);
  const [naming, setNaming] = useState<"new" | "rename" | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [name, setName] = useState("");
  // notes live on the channel itself; everything else is an episode default
  const defaults = Object.fromEntries(Object.entries(current.defaults).filter(([k]) => k !== "notes"));

  async function store(id?: string) {
    try {
      const c = await save.mutateAsync({ id, name: id ? channel!.name : name.trim(), theme: current.theme,
                                         style: current.style, notes: current.notes, defaults });
      onSaved(c);
      setNaming(null);
      toast(id ? `Saved these settings to ${c.name}` : `Channel ${c.name} created`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not save the channel");
    }
  }

  async function rename(c: Channel) {
    try {
      // only its name: what's on screen now isn't saved with it
      await save.mutateAsync({ id: c.id, name: name.trim(), theme: c.theme, style: c.style, notes: c.notes,
                               defaults: c.defaults as Partial<EpisodeSettings> });
      setNaming(null);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not rename the channel");
    }
  }

  return (
    <section className="flex flex-col gap-3 rounded-[var(--radius-panel)] bg-panel p-4">
      <div className="flex flex-wrap items-center gap-3">
        <label htmlFor="channel" className="text-xs text-muted">Channel</label>
        <select
          id="channel"
          value={channel?.id ?? ""}
          onChange={(e) => onPick(e.target.value)}
          className="h-9 min-w-48 rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 text-sm text-chalk outline-none focus:border-tungsten/60"
        >
          <option value="">No channel (one-off episode)</option>
          {channels.map((c) => (
            <option key={c.id} value={c.id}>{c.name}</option>
          ))}
        </select>
        <div className="ml-auto flex gap-2">
          {!channel && onReset && (
            <Button size="sm" tone="ghost" onClick={onReset} title="Theme, style, voice, notes and settings">
              Back to the defaults
            </Button>
          )}
          {channel && (
            <Button size="sm" tone="ghost" onClick={() => void store(channel.id)} disabled={save.isPending}>
              Save settings to channel
            </Button>
          )}
          {channel && (
            <>
              <Button size="sm" tone="ghost" onClick={() => { setName(channel.name); setNaming("rename"); }}>Rename</Button>
              <Button size="sm" tone="ghost" onClick={() => setDeleting(true)}>Delete</Button>
            </>
          )}
          <Button size="sm" tone="quiet" onClick={() => { setName(""); setNaming("new"); }}>New channel</Button>
        </div>
      </div>
      {channel && (
        <p className="text-2xs text-faint">
          {channel.episodes === 0 ? "No episodes yet." : `${channel.episodes} episode${channel.episodes === 1 ? "" : "s"}.`}{" "}
          Theme, style, voice, notes and settings below come from the channel.
          {channel.episodes > 0 && " Claude is told what its latest episodes were about, so a new one doesn’t repeat them, and people and places that come back look the same."}
        </p>
      )}
      {episodes && episodes.length > 0 && (
        <ul className="flex flex-col gap-1">
          {episodes.map((e) => (
            <li key={e.id}>
              <Link href={`/runs/${e.id}`} className="flex items-center gap-3 rounded-[4px] px-2 py-1 text-xs hover:bg-raised">
                <span className="min-w-0 flex-1 truncate text-chalk">{e.title.replace(/^Faceless: /, "")}</span>
                <span className={cn("shrink-0", statusTone(e.status))}>{RUN_STATUS_TEXT[e.status] ?? e.status}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      <Dialog
        open={naming !== null}
        onClose={() => setNaming(null)}
        title={naming === "rename" ? "Rename the channel" : "New channel"}
        footer={(
          <>
            <Button tone="ghost" onClick={() => setNaming(null)}>Cancel</Button>
            <Button tone="primary" onClick={() => void (naming === "rename" && channel ? rename(channel) : store())}
                    disabled={!name.trim() || save.isPending}>
              {naming === "rename" ? "Rename" : "Create channel"}
            </Button>
          </>
        )}
      >
        {naming === "new" && (
          <p className="mb-3">A channel remembers the theme, style, voice, notes and settings you have now, so every episode matches, and what its episodes were about, so none repeats.</p>
        )}
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Channel name"
          aria-label="Channel name"
          maxLength={120}
          autoFocus
          className="h-10 w-full rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 text-sm text-chalk outline-none focus:border-tungsten/60"
        />
      </Dialog>
      {channel && (
        <Dialog
          open={deleting}
          onClose={() => setDeleting(false)}
          title={`Delete ${channel.name}?`}
          footer={(
            <>
              <Button tone="ghost" onClick={() => setDeleting(false)}>Keep it</Button>
              <Button tone="danger" disabled={remove.isPending} onClick={() => remove.mutate(channel.id, {
                onSuccess: () => { setDeleting(false); onDeleted(); toast(`Deleted ${channel.name}`); },
                onError: (err) => toast.error(err instanceof Error ? err.message : "Couldn't delete the channel"),
              })}>
                Delete the channel
              </Button>
            </>
          )}
        >
          <p>Its saved settings and notes go. Its episodes stay in Runs, and their files in your library.</p>
        </Dialog>
      )}
    </section>
  );
}
