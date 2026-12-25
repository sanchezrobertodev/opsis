// Which picked takes can still be made in full, and what they became (the web's `pnpm test`).
import assert from "node:assert/strict";
import { test } from "node:test";
import type { Take } from "./cinema.ts";
import { inFull, untilDay } from "./drafts.ts";

const UNTIL = "2027-01-07T12:00:00Z";
const take = (id: string, made_by = "model", parent: string | null = null, draft = false, status = "succeeded", said = "hello") => ({
  generation_id: `g-${id}`, shot_key: "sone", made_by, parent_asset_id: parent, output_type: "video", status,
  lip_sync: made_by === "lipsync" ? said : null,
  asset: status === "succeeded" ? { id, metadata: draft ? { draft: { id: "at-the-provider", until: UNTIL } } : {} } : null,
}) as unknown as Take;

test("a draft can be finished until it has been", () => {
  const draft = take("draft", "model", null, true);
  assert.deepEqual(inFull("draft", [draft]), { until: UNTIL, working: false, made: undefined });
  assert.equal(inFull("draft", [take("x", "finish", "draft", false, "in_progress"), draft])?.working, true);
  assert.equal(inFull("draft", [take("x", "finish", "draft", false, "failed"), draft])?.working, false);
  assert.equal(inFull("draft", [take("full", "finish", "draft"), draft])?.made?.id, "full");
  assert.equal(inFull("full", [take("full", "finish", "draft"), draft]), null);
  assert.equal(inFull(null, [draft]), null);
});

test("an end that's close is shown with its time", () => {
  const inHours = (h: number) => untilDay(new Date(Date.now() + h * 3_600_000).toISOString());
  assert.match(inHours(1), /\d:\d\d/);
  assert.doesNotMatch(inHours(14 * 24), /:/);
});

test("lines lip-synced onto a draft are said again over the finished clip", () => {
  const spoken = [take("said", "lipsync", "draft"), take("draft", "model", null, true)];
  assert.deepEqual(inFull("said", spoken), { until: UNTIL, working: false, made: undefined });
  const full = [take("full", "finish", "draft"), ...spoken];
  assert.deepEqual(inFull("said", full), { until: UNTIL, working: false, made: undefined }); // its lines are missing still
  assert.equal(inFull("said", [take("y", "lipsync", "full", false, "queued"), ...full])?.working, true);
  assert.equal(inFull("said", [take("whole", "lipsync", "full"), ...full])?.made?.id, "whole");
  // other lines over the same draft: neither stands in for the other
  const both = [take("whole", "lipsync", "full"), take("other", "lipsync", "draft", false, "succeeded", "goodbye"), ...full];
  assert.deepEqual(inFull("other", both), { until: UNTIL, working: false, made: undefined });
  assert.equal(inFull("said", both)?.made?.id, "whole");
});
