import type { Asset } from "./api";
import type { Take } from "./cinema";

/** What a model finishes a quick version by: the draft's id at its provider, and until when it's kept there. */
export type Draft = { id: string; until: string };

export const draftOf = (asset?: Pick<Asset, "metadata"> | null): Draft | null =>
  (asset?.metadata as { draft?: Draft } | undefined)?.draft ?? null;

const DAY = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "long" });
export const untilDay = (until: string) => DAY.format(new Date(until));

const SETTLED = ["succeeded", "failed", "canceled"];

/** A picked take that's a draft, or was lip-synced onto one: until when it can be finished, whether that's going on,
 * and the clip it became. Null for a take that's already whole. */
export function inFull(picked: string | null, takes: Take[]): { until: string; working: boolean; made?: Asset } | null {
  const same = takes.filter((t) => t.asset && t.asset.id === picked);
  const take = same.find((t) => t.generation_id) ?? same[0]; // another shot's take stands in this one's list as well
  const under = take?.made_by === "lipsync" ? takes.find((t) => t.asset?.id === take.parent_asset_id) : take;
  const draft = draftOf(under?.asset);
  if (!draft) return null;
  const from = (parent: string | undefined, by: string) => takes.filter((t) => parent && t.made_by === by && t.parent_asset_id === parent);
  const full = from(under!.asset!.id, "finish");
  // the same lines, that is: others said over the same draft are another take's
  const last = under === take ? full : full.flatMap((t) => from(t.asset?.id, "lipsync")).filter((t) => t.lip_sync === take!.lip_sync);
  return { until: draft.until, working: [...full, ...last].some((t) => !SETTLED.includes(t.status)),
           made: last.find((t) => t.asset)?.asset ?? undefined };
}
