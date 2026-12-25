import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";
import { test } from "node:test";
import type { Asset } from "./api.ts";
import type { CinemaDoc } from "./cinema.ts";
import { cutOf, exportInput, placeSounds, sequence, soundFrames, speechOf, toFrames } from "./cut.ts";

// Films (random ones, from a seeded generator, and a few made by hand) with the preview's plan of each. The export's
// side, apps/server/tests/unit/test_cut_parity.py, checks it lays the same films out alike. After a deliberate change
// to the preview: UPDATE_CUT_PARITY=1 pnpm --filter @opsis/web test, then run that server test.
const FILE = new URL("./cut.parity.json", import.meta.url);
type Case = { id: number; doc: CinemaDoc; takes: Record<string, number | null>; sounds: Record<string, number>;
              preview?: ReturnType<typeof previewOf> };

const asset = (id: string, ms: number | null) => ({ id, duration_ms: ms, url: `/media/${id}` }) as Asset;

function previewOf(c: Case) {
  const takes = new Map(Object.entries(c.takes).map(([id, ms]) => [id, asset(id, ms)]));
  const { entries, frames } = sequence(c.doc, takes);
  const placed = placeSounds(cutOf(c.doc), entries);
  const sounds = placed.flatMap((s) => {
    const ms = c.sounds[s.asset_id];
    const at = soundFrames(s, ms === undefined ? undefined : asset(s.asset_id, ms), frames);
    return at.frames > 0 ? [{ id: s.id, ...at }] : [];
  });
  return {
    frames,
    items: entries.map((e) => ({ id: e.item.id, asset: e.asset?.id ?? null, frames: e.frames, overlap: e.overlap,
                                 start: e.start, trimFrom: e.trimFrom, trimBefore: toFrames(e.trimFrom) })),
    placed: placed.map((s) => s.id), // the export's sounds, in its order
    sounds,
    export: entries.length ? exportInput("00000000-0000-0000-0000-000000000001", "Parity", c.doc, entries,
                                         speechOf(cutOf(c.doc), entries, [])) : null,
  };
}

const cases: Case[] = JSON.parse(readFileSync(FILE, "utf8"));

if (process.env.UPDATE_CUT_PARITY) {
  writeFileSync(FILE, JSON.stringify(cases.map((c) => ({ ...c, preview: previewOf(c) }))));
} else {
  test("the preview lays out each film as the parity fixture has it", () => {
    for (const c of cases) assert.deepEqual(previewOf(c), c.preview, `film ${c.id}`);
  });
}
