import assert from "node:assert/strict";
import { test } from "node:test";
import type { ModelSummary } from "./api.ts";
import { modelName } from "./studioKinds.ts";

const models = [
  { id: "kling-4.0", name: "Kling 4.0", replaces: ["kling-3.0", "kling-o3-edit"] },
  { id: "gpt-image-2.6", name: "GPT Image 2.6", replaces: ["gpt-image-2.5"] },
] as ModelSummary[];

test("a take keeps the name of the model that made it, also once that model is gone", () => {
  const names = ["kling-4.0", "kling-3.0", "kling-o3-edit", "gpt-image-2.5", "hunyuan-world-panorama"].map((id) => modelName(models, id));
  assert.deepEqual(names, ["Kling 4.0", "Kling 3.0", "Kling O3 Edit", "GPT Image 2.5", "Hunyuan World Panorama"]);
});
