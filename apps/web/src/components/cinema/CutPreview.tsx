"use client";

import { Player, type PlayerRef } from "@remotion/player";
import { linearTiming, TransitionSeries, type TransitionPresentation,
         type TransitionPresentationComponentProps } from "@remotion/transitions";
import { fade } from "@remotion/transitions/fade";
import { slide } from "@remotion/transitions/slide";
import { wipe } from "@remotion/transitions/wipe";
import { type CSSProperties, forwardRef, type ReactNode, useId, useState } from "react";
import { AbsoluteFill, Audio, Html5Video, Img, Sequence, useCurrentFrame, useVideoConfig } from "remotion";
import { type CutText, FPS, type Place, type TitleCard, type Track, type Transition } from "@/lib/cut";

/** One item on the picture track, in frames (see lib/cut.ts:sequence). */
export type PreviewItem = {
  key: string; frames: number; overlapIn: number; overlapOut: number; transition: Transition;
  /** `grade`: its colours (lib/grade.ts), when they aren't as filmed. */
  take?: { src: string; trimBefore: number; volume: number; grade?: number[] };
  card?: TitleCard;
  /** The picture that stands in for a shot that isn't filmed. */
  still?: string;
};
/** One clip on an audio track, in frames. */
export type PreviewSound = {
  key: string; track: Track; src: string; from: number; frames: number; trimBefore: number; volume: number;
  fadeIn: number; fadeOut: number;
};
/** Words over the picture, in frames. */
export type PreviewText = Pick<CutText, "text" | "place" | "size" | "color"> & { key: string; from: number; frames: number };
export type PreviewCue = { text: string; from: number; frames: number };
type FilmProps = { items: PreviewItem[]; sounds: PreviewSound[]; duck: boolean; texts: PreviewText[];
                   /** Subtitles on the picture: null when it gets none (the low texts then sit lower). */
                   cues: PreviewCue[] | null };

const DUCKED = 0.35; // about what the export's compressor takes off the music under speech

/** 0..1 over a fade in at the start and a fade out at the end of `frames`. */
function ramp(f: number, frames: number, fadeIn: number, fadeOut: number) {
  const up = fadeIn > 0 ? Math.min(1, (f + 1) / fadeIn) : 1;
  const down = fadeOut > 0 ? Math.min(1, (frames - f) / fadeOut) : 1;
  return Math.max(0, Math.min(up, down));
}

function CardView({ card }: { card: TitleCard }) {
  // sized like the export's card (studio/media/timeline.py:draw_card): title 1/11 of the height, subtext 1/24
  return (
    <AbsoluteFill style={{ background: card.background, color: card.color, alignItems: "center", justifyContent: "center",
                           fontFamily: "Arial, Helvetica, sans-serif", fontWeight: 700, textAlign: "center",
                           whiteSpace: "pre-line", gap: "3.3%" }}>
      {/* wrapped at the same width as the export's card (CARD_TEXT_WIDTH) */}
      <div style={{ fontSize: "9.1cqh", lineHeight: 1.15, maxWidth: "86%", overflowWrap: "anywhere" }}>{card.text}</div>
      {card.subtext && <div style={{ fontSize: "4.2cqh", lineHeight: 1.2, maxWidth: "86%", overflowWrap: "anywhere" }}>
        {card.subtext}</div>}
    </AbsoluteFill>
  );
}

const smoothstep = (from: number, to: number, x: number) => {
  const t = Math.min(1, Math.max(0, (x - from) / (to - from)));
  return t * t * (3 - 2 * t);
};

/** Out to a colour and in from it, by the same curve as ffmpeg's fadeblack and fadewhite: the first picture goes fast, the
 * second comes slowly. */
function Through({ children, presentationDirection, presentationProgress, passedProps }:
                 TransitionPresentationComponentProps<{ color: string }>) {
  const left = 1 - presentationProgress;
  const next = (1 - smoothstep(0.2, 1, left)) * presentationProgress;
  if (presentationDirection === "entering") return <AbsoluteFill style={{ opacity: next }}>{children}</AbsoluteFill>;
  const opacity = next < 1 ? (smoothstep(0.8, 1, left) * left) / (1 - next) : 0; // the next picture covers it
  return (
    <AbsoluteFill style={{ background: passedProps.color }}>
      <AbsoluteFill style={{ opacity }}>{children}</AbsoluteFill>
    </AbsoluteFill>
  );
}

/** The export's transitions (media/timeline.py:XFADE). */
function presentationOf(t: Transition): TransitionPresentation<Record<string, unknown>> {
  const made = t === "slide" ? slide({ direction: "from-right" }) : t === "wipe" ? wipe({ direction: "from-right" })
    : t === "black" || t === "white" ? { component: Through, props: { color: t } } : fade();
  return made as unknown as TransitionPresentation<Record<string, unknown>>;
}

/** Pixels of a picture 1080 across its short side, which the export's sizes are given in. */
const px = (n: number) => `${n / 10.8}cqmin`;
const TEXT_PX = { small: 34, medium: 56, large: 96 };
const SUBTITLE_PX = [44, 58]; // bigger on a phone (film_look)
const EM = 1.117; // what the export counts as a font's size is its line, taller than its em by this in Arial

function useTall() {
  const { width, height } = useVideoConfig();
  return height > width;
}

/** Words where and as the export writes them (media/captions.py: _clear, texts_ass, to_ass). */
function Words({ text, place, size, color = "#ffffff", bold, line, lift = 0, style }: {
  text: string; place: Place; size: number; color?: string; bold: boolean; line: number; lift?: number;
  style?: CSSProperties;
}) {
  const tall = useTall();
  const [row, side] = place === "middle" || place === "top" || place === "bottom" ? [place, "center"] : place.split("-");
  return (
    <div style={{
      position: "absolute", left: tall ? "10cqw" : px(80), right: tall ? "10cqw" : px(80),
      ...(row === "middle" ? { top: "50%", transform: "translateY(-50%)" }
        : row === "top" ? { top: tall ? "14cqh" : px(60) }
        : { bottom: `calc(${tall ? "35cqh" : px(140)} + ${px(lift)})` }),
      textAlign: side as CSSProperties["textAlign"], textWrap: "balance", whiteSpace: "pre-line", color,
      fontFamily: "Arial, Helvetica, sans-serif", fontWeight: bold ? 700 : 400, fontSize: px(size / EM), lineHeight: EM,
      paintOrder: "stroke fill", WebkitTextStroke: `${px(2 * line)} rgb(0 0 0 / 0.7)`,
      textShadow: `${px(line)} ${px(line)} 0 rgb(0 0 0 / 0.45)`, ...style,
    }}>{text}</div>
  );
}

function FilmText({ text, lift }: { text: PreviewText; lift: number }) {
  const f = useCurrentFrame();
  const size = TEXT_PX[text.size];
  const soft = FPS / 4; // a quarter of a second in and out
  return <Words text={text.text} place={text.place} size={size} color={text.color} bold line={size / 24}
                lift={lift} style={{ opacity: Math.max(0, Math.min(1, f / soft, (text.frames - f) / soft)) }} />;
}

function TakeView({ take, frames, fadeIn, fadeOut }: {
  take: NonNullable<PreviewItem["take"]>; frames: number; fadeIn: number; fadeOut: number;
}) {
  const id = useId();
  const g = take.grade;
  return (
    <AbsoluteFill style={{ background: "black" }}>
      {g && (
        <svg width="0" height="0" style={{ position: "absolute" }} aria-hidden>
          <filter id={id} colorInterpolationFilters="sRGB">
            <feColorMatrix values={[...[0, 4, 8].flatMap((r) => [g[r], g[r + 1], g[r + 2], 0, g[r + 3]]), 0, 0, 0, 1, 0].join(" ")} />
          </filter>
        </svg>
      )}
      <Html5Video src={take.src} trimBefore={take.trimBefore} pauseWhenBuffering
                  volume={(f) => take.volume * ramp(f, frames, fadeIn, fadeOut)}
                  style={{ width: "100%", height: "100%", objectFit: "contain", filter: g && `url(#${CSS.escape(id)})` }} />
    </AbsoluteFill>
  );
}

/** A picture for as long as its shot will be, pushed in slowly so it doesn't look like a film that stopped. */
function StillView({ src, frames }: { src: string; frames: number }) {
  const f = useCurrentFrame();
  const [lost, setLost] = useState(false); // the film plays on without a picture that won't load
  return (
    <AbsoluteFill style={{ background: "black", overflow: "hidden" }}>
      {!lost && <Img src={src} pauseWhenLoading onError={() => setLost(true)} style={{
        width: "100%", height: "100%", objectFit: "contain", transform: `scale(${1 + (0.06 * f) / frames})` }} />}
    </AbsoluteFill>
  );
}

/** The film as the export makes it: items with cuts or transitions, words over them, and the tracks under them. */
export function Film({ items, sounds, duck, texts, cues }: FilmProps) {
  const tall = useTall();
  const subtitle = SUBTITLE_PX[tall ? 1 : 0];
  const speech = sounds.filter((s) => s.track === "dialogue");
  const underSpeech = (frame: number) => speech.some((s) => frame >= s.from && frame < s.from + s.frames);
  const series: ReactNode[] = [];
  items.forEach((item, i) => {
    if (i > 0 && item.overlapIn > 0) {
      series.push(<TransitionSeries.Transition key={`into-${item.key}`} presentation={presentationOf(item.transition)}
                                               timing={linearTiming({ durationInFrames: item.overlapIn })} />);
    }
    series.push(
      <TransitionSeries.Sequence key={item.key} durationInFrames={item.frames}>
        {item.card ? <CardView card={item.card} /> : item.still ? <StillView src={item.still} frames={item.frames} />
          : item.take && <TakeView take={item.take} frames={item.frames} fadeIn={item.overlapIn} fadeOut={item.overlapOut} />}
      </TransitionSeries.Sequence>,
    );
  });
  return (
    <AbsoluteFill style={{ background: "black", containerType: "size" }}>
      <TransitionSeries>{series}</TransitionSeries>
      {texts.map((t) => (
        <Sequence key={t.key} from={t.from} durationInFrames={t.frames} layout="none">
          {/* clear of two lines of subtitles */}
          <FilmText text={t} lift={cues && t.place.startsWith("bottom") ? 2.5 * subtitle : 0} />
        </Sequence>
      ))}
      {cues?.map((c, i) => (
        <Sequence key={i} from={c.from} durationInFrames={c.frames} layout="none">
          <Words text={c.text} place="bottom" size={subtitle} bold={tall} line={4} />
        </Sequence>
      ))}
      {sounds.map((s) => (
        <Sequence key={s.key} from={s.from} durationInFrames={Math.max(1, s.frames)} layout="none">
          <Audio src={s.src} trimBefore={s.trimBefore} pauseWhenBuffering
                 volume={(f) => s.volume * ramp(f, s.frames, s.fadeIn, s.fadeOut)
                   * (duck && s.track === "music" && underSpeech(s.from + f) ? DUCKED : 1)} />
        </Sequence>
      ))}
    </AbsoluteFill>
  );
}

/** The preview player: the same frames, order, transitions and words the export renders. */
export const CutPlayer = forwardRef<PlayerRef, FilmProps & { frames: number; width: number; height: number; autoPlay?: boolean }>(
  function CutPlayer({ frames, width, height, autoPlay, ...film }, ref) {
    return (
      <Player ref={ref} component={Film} inputProps={film} durationInFrames={Math.max(1, frames)} fps={FPS}
              compositionWidth={width} compositionHeight={height} controls acknowledgeRemotionLicense
              numberOfSharedAudioTags={8} autoPlay={autoPlay}
              style={{ width: "100%", aspectRatio: `${width} / ${height}`, background: "black" }} />
    );
  },
);
