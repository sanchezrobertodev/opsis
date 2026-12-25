import { createApiClient, type Schemas } from "@opsis/api-client";

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";

export const api = createApiClient(API_URL);

export type ModelSummary = Schemas["ModelSummary"];
export type ModelDetail = Schemas["ModelDetail"];
export type Mode = Schemas["Mode"];
export type MediaSlot = Schemas["MediaSlot"];
export type Generation = Schemas["GenerationOut"];
export type Asset = Schemas["AssetOut"];
export type Estimate = Schemas["EstimateOut"];
export type Budget = Schemas["BudgetOut"];
export type ProviderKey = Schemas["KeyOut"];
export type Balance = Schemas["BalanceOut"];
export type LocalSetup = Schemas["SetupOut"];
export type LocalSetupJob = Schemas["SetupJobOut"];
export type Param = ModelDetail["parameters"][number];

/** Media paths from the API are relative to the API origin. */
export function mediaUrl(path: string | null | undefined): string | undefined {
  if (!path) return undefined;
  return path.startsWith("http") ? path : `${API_URL}${path}`;
}

/** A link that saves a file under this name. The API is on another port, where a link's own `download` only opens it. */
export const downloadUrl = (asset: Asset, name = asset.title ?? "") =>
  `${mediaUrl(asset.url)}?download=${encodeURIComponent(name)}`;

/** What to call a file, by its kind. */
export const ASSET_KIND: Record<string, string> = {
  audio: "Audio",
  video: "Video",
  image: "Image",
  mask: "Mask",
  mask_video: "Mask clip",
  model3d: "3D model",
  splat: "3D world",
  subtitle: "Transcript",
  lora: "Trained face",
  archive: "Zip",
};

/** A picture of a file, when it has one: a sound or a transcript never does, a 3D model once one is drawn. */
export function pictureOf(a: Pick<Asset, "kind" | "url" | "thumb_url" | "poster_url">): string | undefined {
  return mediaUrl(a.thumb_url ?? a.poster_url ?? (a.kind === "image" || a.kind === "mask" ? a.url : null));
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly body: unknown,
  ) {
    super(describe(body) ?? `Request failed (${status})`);
  }
}

function describe(body: unknown): string | undefined {
  if (!body || typeof body !== "object") return undefined;
  const b = body as { errors?: string[]; message?: string; detail?: unknown };
  if (Array.isArray(b.errors) && b.errors.length) return b.errors.join(" ");
  if (typeof b.message === "string") return b.message;
  if (typeof b.detail === "string") return b.detail;
  // FastAPI's own refusals: a list of {loc: ["body", "notes"], msg}
  if (Array.isArray(b.detail) && b.detail.length) {
    return (b.detail as { loc?: (string | number)[]; msg?: string }[])
      .map((d) => [d.loc?.slice(1).join("."), d.msg].filter(Boolean).join(": ")).join(". ");
  }
  return undefined;
}

/** Fired when the API refused a request for want of its access token: the sign-in gate asks again (shell/SignIn.tsx). */
export const SIGNED_OUT = "opsis:signed-out";

export function refused(status: number): void {
  if (status === 401 && typeof window !== "undefined") window.dispatchEvent(new Event(SIGNED_OUT));
}

/** Why no provider can run a request now, in the most useful route's words: the local engine's, else a real one's. */
export function noRouteReason(candidates: Schemas["CandidateOut"][]): string {
  return candidates.find((c) => c.provider_kind === "local")?.reason
    ?? candidates.find((c) => !c.is_mock)?.reason
    ?? "No provider can run this right now.";
}

/** openapi-fetch returns {data, error, response}; turn errors into exceptions for TanStack Query. */
export async function unwrap<T>(
  call: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await call;
  if (!response.ok) {
    refused(response.status);
    throw new ApiError(response.status, error);
  }
  return data as T;
}

export const ACTIVE_STATUSES = new Set([
  "queued",
  "awaiting_confirmation",
  "blocked_budget",
  "submitting",
  "in_progress",
  "ingesting",
  "unknown",
]);

export function isActive(status: string) {
  return ACTIVE_STATUSES.has(status);
}

/** What a take made through a virtual model (Cinema Studio) was asked for: the studio, its mode and engine. */
export type Via = { model_id: string; name: string; mode: string; engine: string; engine_label: string };

export function viaOf(gen: Pick<Generation, "request">): Via | null {
  return ((gen.request ?? {}) as { via?: Via | null }).via ?? null;
}

/** "Cinema Studio on Kling 4.0" for a take made through a virtual model, else the model's own name. */
export function viaName(gen: Pick<Generation, "request">, modelName: string): string {
  const via = viaOf(gen);
  return via ? `${via.name} on ${modelName}` : modelName;
}
