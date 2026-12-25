import assert from "node:assert/strict";
import { test } from "node:test";
import type { ModelDetail, ModelSummary } from "./api.ts";
import { fitSize, footageSizes, modelForPicture, modelName } from "./studioKinds.ts";

const models = [
  { id: "kling-4.0", name: "Kling 4.0", replaces: ["kling-3.0", "kling-o3-edit"] },
  { id: "gpt-image-2.6", name: "GPT Image 2.6", replaces: ["gpt-image-2.5"] },
] as ModelSummary[];

test("a take keeps the name of the model that made it, also once that model is gone", () => {
  const names = ["kling-4.0", "kling-3.0", "kling-o3-edit", "gpt-image-2.5", "hunyuan-world-panorama"].map((id) => modelName(models, id));
  assert.deepEqual(names, ["Kling 4.0", "Kling 3.0", "Kling O3 Edit", "GPT Image 2.5", "Hunyuan World Panorama"]);
});

test("a picture is animated by the model picked for it, or by one that can when that one only takes words", () => {
  const video = (id: string, animates: boolean, more = {}) => ({ id, output_type: "video", ...more,
    modes: [{ id: "t2v", ops: ["t2v"], animates: false }, ...(animates ? [{ id: "i2v", ops: ["i2v"], animates }] : [])] });
  const all = [video("words-only", false), video("kling-4.0", true, { replaces: ["kling-3.0"] }), video("veo-3.1", true)] as unknown as ModelSummary[];
  const picks = ["kling-4.0", "kling-3.0", "words-only", undefined].map((id) => modelForPicture(all, id)?.id);
  assert.deepEqual(picks, ["kling-4.0", "kling-4.0", "veo-3.1", "veo-3.1"]);
  assert.equal(modelForPicture([...all, video("local", true, { local_ready: true })] as unknown as ModelSummary[], "words-only")?.id, "local");
  assert.equal(modelForPicture([], "kling-4.0"), undefined);
});

test("an episode's clips can be filmed at the sizes that suit it, and the model's own", () => {
  const model = (options: string[], own: string) => ({ parameters: [
    { type: "enum", name: "aspect_ratio", options: ["16:9", "9:16"], default: "16:9" },
    { type: "enum", name: "resolution", options, default: own }] }) as unknown as ModelDetail;
  assert.deepEqual(footageSizes(model(["720p", "1080p", "4k"], "720p")), { own: "720p", sizes: ["720p", "1080p"] });
  assert.deepEqual(footageSizes(model(["480p", "768p", "2k", "4k"], "480p")), { own: "480p", sizes: ["480p", "768p", "2k"] });
  assert.deepEqual(footageSizes(model(["360p", "480p", "720p"], "720p")), { own: "720p", sizes: ["720p"] });
  assert.deepEqual(footageSizes({ parameters: [] } as unknown as ModelDetail), { own: null, sizes: [] });
});

test("a film's size is the nearest one its model makes that's as big, else its biggest", () => {
  assert.equal(fitSize(["480p", "1080p"], "720p"), "1080p");
  assert.equal(fitSize(["1080p", "480p", "auto"], "4k"), "1080p");
  assert.equal(fitSize(["480p", "720p"], "480p"), "480p");
});
