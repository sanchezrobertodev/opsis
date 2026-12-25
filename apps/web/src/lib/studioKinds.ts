import type { ModelDetail, ModelSummary } from "./api";

/** The creative studios that share the Create form. Each picks the model modes it shows by their ops. */
export type StudioKind = "video" | "image" | "edit" | "motion";

export type EditOp = {
  op: string;
  label: string;
  summary: string;
};

/** Edit Video operations, in the order the picker shows them. Ops with no model in the registry are hidden. */
export const EDIT_OPS: EditOp[] = [
  { op: "instruction_edit", label: "Change with words", summary: "Describe the change: add snow, swap the jacket, make it night." },
  { op: "frame_edit", label: "Change a frame", summary: "Bring one frame changed your way; the whole clip follows it." },
  { op: "restyle", label: "Restyle", summary: "Keep the motion and timing, give it a whole new look." },
  { op: "relight", label: "Relight", summary: "New light and grade on the same footage." },
  { op: "extend", label: "Extend", summary: "Keep the clip going from where it ends." },
  { op: "reframe", label: "Reframe", summary: "Recompose for another shape, like vertical for shorts." },
  { op: "upscale", label: "Upscale", summary: "More resolution and detail." },
  { op: "interpolate", label: "Smooth motion", summary: "A higher frame rate, or slow motion without stutter." },
  { op: "bg_remove", label: "Remove background", summary: "Cut the subject out of its surroundings." },
  { op: "add_sound", label: "Add sound", summary: "Sound effects and ambience that match the picture." },
  { op: "stabilize", label: "Stabilize", summary: "Steady shaky footage." },
  { op: "trim", label: "Trim", summary: "Keep just the part you want." },
  { op: "retime", label: "Change speed", summary: "Speed up or slow down, sound included." },
  { op: "reverse", label: "Reverse", summary: "Play it backwards." },
  { op: "loop", label: "Loop", summary: "Repeat it, or play it forward and back." },
];

export const KINDS: Record<StudioKind, { output: "video" | "image"; ops: string[]; preferred: string }> = {
  video: { output: "video", ops: ["t2v", "i2v", "flf2v", "multi_ref", "multi_shot"], preferred: "veo-3.1" },
  image: { output: "image", ops: ["t2i", "i2i", "multi_ref"], preferred: "nano-banana-3" },
  edit: { output: "video", ops: EDIT_OPS.map((o) => o.op), preferred: "video-tools" },
  motion: { output: "video", ops: ["motion_transfer"], preferred: "kling-3.0-motion-control" },
};

export function modeMatches(mode: { ops: string[] }, ops: string[]) {
  return mode.ops.some((o) => ops.includes(o));
}

/** The model a saved id runs on: that one, or the one that took over when it was removed. */
export function modelFor(models: ModelSummary[], id: string) {
  return models.find((m) => m.id === id) ?? models.find((m) => m.replaces?.includes(id));
}

/** A saved id as people read it: the model's name, or for one that was removed its own words, "kling-3.0" as "Kling 3.0",
 * spelled like the model that took over ("gpt-image-2.5" as "GPT Image 2.5"). */
export function modelName(models: ModelSummary[], id: string) {
  const model = modelFor(models, id);
  if (model?.id === id) return model.name;
  const spelled = model?.name.split(" ") ?? [];
  return id.split("-").map((w) => spelled.find((s) => s.toLowerCase() === w) ?? w.charAt(0).toUpperCase() + w.slice(1)).join(" ");
}

/** Models with at least one mode doing one of `ops`, for this studio's output type. */
export function modelsFor(models: ModelSummary[], kind: StudioKind, ops: string[] = KINDS[kind].ops) {
  return models.filter(
    (m) => m.output_type === KINDS[kind].output && m.modes.some((mode) => modeMatches(mode, ops)),
  );
}

/** The model a form starts on: one this computer can run now for free when there is one, else the form's pick. */
export function defaultModel(models: ModelSummary[], preferred?: string): string | undefined {
  return (models.find((m) => m.id === preferred && m.local_ready) ?? models.find((m) => m.local_ready)
    ?? models.find((m) => m.id === preferred) ?? models[0])?.id;
}

/** The model Create video animates a picture with: the one picked there, unless it only takes words. */
export function modelForPicture(models: ModelSummary[], picked?: string) {
  const able = modelsFor(models, "video").filter((m) => m.modes.some((mode) => mode.animates));
  return (picked && modelFor(able, picked)) || able.find((m) => m.id === defaultModel(able, KINDS.video.preferred));
}

const LINES: Record<string, number> = { "2k": 1440, "4k": 2160 };
/** A size's lines: "720p" is 720. */
export const linesOf = (size: string) => LINES[size.toLowerCase()] ?? parseInt(size, 10);

/** The size a film set to `size` is filmed at on a model with these to pick from (recipes/common.py:fit_size). */
export function fitSize(options: string[], size: string): string {
  const sizes = options.filter(linesOf).sort((a, b) => linesOf(a) - linesOf(b));
  return options.includes(size) ? size : sizes.find((o) => linesOf(o) >= linesOf(size)) ?? sizes.at(-1) ?? size;
}

/** The sizes a model can film a video of up to 1080 lines at, small to large, and the one it uses unasked. Nothing
 * bigger than it takes to fill 1080, nor smaller than 720 unless that's the model's own; empty when it has no choice
 * of size. */
export function footageSizes(model: ModelDetail): { sizes: string[]; own: string | null } {
  for (const p of model.parameters) {
    if (p.type !== "enum" || !p.options.length || !p.options.every((o) => /^\d+[pk]$/i.test(String(o)))) continue;
    const own = p.default == null ? null : String(p.default);
    const sizes = p.options.map(String).sort((a, b) => linesOf(a) - linesOf(b));
    const enough = sizes.find((s) => linesOf(s) >= 1080);
    return { own, sizes: sizes.filter((s) => s === own || (linesOf(s) >= 720 && (!enough || linesOf(s) <= linesOf(enough)))) };
  }
  return { sizes: [], own: null };
}
