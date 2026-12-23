import { expect, test } from "@playwright/test";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";

test("Faceless: a channel saved with a voice since retired shows the one that speaks now", async ({ page, request }) => {
  const name = `Old voice ${Date.now()}`;
  const channel = await (await request.post(`${API}/faceless/channels`, { data: {
    name, theme: "history", style: "poster-vector", defaults: { voice: { voice_id: "JBFqnCBsd6RMkjVDRZzb" } } } })).json();
  await page.goto("/faceless");
  await expect(page.getByLabel("Narrator")).toHaveValue("6WwXjDDEMyNmFG95zycZ"); // storytelling's own
  await page.getByLabel("Narrator").selectOption("BNgbHR0DNeZixGQVzloa");
  await page.getByLabel("Channel", { exact: true }).selectOption({ label: name });
  await expect(page.getByLabel("Narrator")).toHaveValue("6WwXjDDEMyNmFG95zycZ");
  await request.delete(`${API}/faceless/channels/${channel.id}`);
});

test("Faceless: suggested topic, edited script, approval, finished captioned episode", async ({ page }) => {
  test.setTimeout(180_000);
  await page.goto("/faceless");

  await page.getByRole("button", { name: "Suggest" }).click();
  await page.getByRole("button", { name: /^The keeper of the last lighthouse/ }).click();
  await expect(page.getByLabel("Topic")).toHaveValue("The keeper of the last lighthouse");

  await page.getByRole("radio", { name: "Poster vector" }).click();
  await page.getByRole("switch", { name: "Thumbnail" }).click();
  await page.getByRole("switch", { name: "Music" }).click();
  await expect(page.getByText(/free on mock routes/)).toBeVisible();
  await page.getByRole("button", { name: "Make the episode" }).click();

  await expect(page).toHaveURL(/\/runs\//);
  const script = page.getByLabel("Script");
  await expect(script).toBeVisible();
  await script.fill("The keeper climbed the stairs. She lit the lamp one last time. Then the ships came home.");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByRole("button", { name: "Save changes" })).toBeHidden();
  await page.getByRole("button", { name: "Use this script" }).click();

  await expect(page.getByText(/^Done, /)).toBeVisible({ timeout: 150_000 });
  await expect(page.getByText(/^\d+ blocks/)).toBeVisible();
  await expect(page.locator("main video").first()).toBeVisible();
  await expect(page.getByText("Burn in captions")).toBeVisible();
});
