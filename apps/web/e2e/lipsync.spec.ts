import { readFileSync } from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";

const FIXTURES = path.resolve(__dirname, "../../../fixtures");
const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";

test("Lipsync: a picture speaks a script, compared on two models, then side by side with the original", async ({ page }) => {
  test.setTimeout(120_000);
  await page.goto("/lipsync");

  const who = page.getByRole("group", { name: "Who speaks: a picture or a clip" });
  await who.locator('input[type="file"]').setInputFiles(path.join(FIXTURES, "images", "keyframe.png"));
  await expect(who.locator("img")).toBeVisible();  // decorative inside its full-size button

  await page.getByLabel("What they say").fill("The lamp has burned every night for forty years. Tonight it goes dark.");
  await expect(page.getByRole("combobox", { name: "Voice" })).toBeVisible();
  // the preferred talking-portrait model is picked; add a second to compare
  await expect(page.getByRole("button", { name: /^Kling Avatar 2.0/ })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: /^InfiniteTalk/ }).click();
  await expect(page.getByText(/^3 generations, about \$/)).toBeVisible();
  await page.getByRole("button", { name: "Make it speak" }).click();

  await expect(page.getByRole("heading", { name: "Pick the take you like" })).toBeVisible({ timeout: 90_000 });
  await page.getByRole("button", { name: "Keep InfiniteTalk" }).click();
  await expect(page.getByLabel("The talking take")).toBeVisible({ timeout: 30_000 });

  await page.getByRole("radio", { name: "Side by side" }).click();
  await expect(page.getByAltText("The original picture")).toBeVisible();
  await expect(page.getByLabel("The talking take")).toBeVisible();

  await page.reload(); // what was filled in and what it made are still there
  await expect(page.getByLabel("The talking take")).toBeVisible();
  await expect(page.getByLabel("What they say")).toHaveValue(/^The lamp has burned/);
});

test("Lipsync: a saved character speaks in their own voice", async ({ page, request }) => {
  test.setTimeout(120_000);
  const name = `Speaker ${Date.now()}`;
  const picture = await request.post(`${API}/uploads`, { multipart: {
    file: { name: "speaker.jpg", mimeType: "image/jpeg", buffer: readFileSync(path.join(FIXTURES, "images", "person.jpg")) } } });
  const made = await request.post(`${API}/elements`, { data: {
    kind: "character", name, images: [{ asset_id: (await picture.json()).id, view: "front" }],
    voice: { model_id: "eleven-v4", params: { voice_id: "g7LVvkPWALzPxOQbF6OE" } } } });
  const { slug } = await made.json();

  await page.goto("/lipsync");
  await page.getByLabel("Or one of your characters").selectOption(slug);
  await expect(page.getByRole("combobox", { name: "Voice" })).toHaveValue("");
  await expect(page.getByRole("combobox", { name: "Voice" }).locator("option").first()).toHaveText(`${name}’s own voice`);
  await page.getByLabel("What they say").fill("I kept the light.");
  await page.getByRole("button", { name: /^Make it speak · \$/ }).click();
  await expect(page.getByLabel("The talking take")).toBeVisible({ timeout: 90_000 });

  const run = (await page.getByRole("link", { name: "See every step" }).getAttribute("href"))!.split("/").pop();
  const { input } = await (await request.get(`${API}/pipelines/${run}`)).json();
  expect(input).toMatchObject({ character: slug, voice: { voice_id: "g7LVvkPWALzPxOQbF6OE" } });
});

test("Lipsync: a clip re-synced to a recording offers only lipsync models", async ({ page }) => {
  test.setTimeout(120_000);
  await page.goto("/lipsync");
  await page.getByRole("group", { name: "Who speaks: a picture or a clip" }).locator('input[type="file"]')
    .setInputFiles(path.join(FIXTURES, "videos", "clip_3s.mp4"));
  await expect(page.getByRole("button", { name: /^Sync lipsync-3/ })).toBeVisible();
  await expect(page.getByRole("button", { name: /^VEED Fabric/ })).toHaveCount(0);

  await page.getByRole("radio", { name: "Use a recording" }).click();
  await page.getByRole("group", { name: "Recorded speech" }).locator('input[type="file"]')
    .setInputFiles(path.join(FIXTURES, "audio", "line.mp3"));
  // picked unasked: the local InfiniteTalk dub is only offered first while ComfyUI is running with its files
  await expect(page.getByRole("button", { name: /^Sync lipsync-3/ })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Make it speak" }).click();
  await expect(page.getByLabel("The talking take")).toBeVisible({ timeout: 90_000 });
});
