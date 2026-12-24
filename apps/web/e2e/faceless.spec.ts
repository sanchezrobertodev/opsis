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

test("Faceless: what's set up is kept when you leave, each tab its own, until it's set back", async ({ page, context }) => {
  await page.goto("/faceless");
  await page.getByRole("radio", { name: "Poster vector" }).click();
  await page.getByLabel("Notes for the writer").fill("Maritime history only.");
  await page.getByRole("switch", { name: "Music" }).click();
  await page.goto("/library");
  const other = await context.newPage();
  await other.goto("/faceless");
  await expect(other.getByRole("radio", { name: "Poster vector" })).toBeChecked(); // a new tab starts from it
  await page.goto("/faceless");
  await page.getByLabel("Topic").fill("The last lightship");
  await other.getByLabel("Topic").fill("The last lighthouse");
  await other.getByLabel("Notes for the writer").fill("Sober.");
  await other.reload();
  await expect(other.getByLabel("Topic")).toHaveValue("The last lighthouse");
  await page.reload(); // neither tab replaced the other's
  await expect(page.getByLabel("Topic")).toHaveValue("The last lightship");
  await expect(page.getByLabel("Notes for the writer")).toHaveValue("Maritime history only.");
  await expect(page.getByRole("switch", { name: "Music" })).not.toBeChecked();

  await page.getByRole("button", { name: "Back to the defaults" }).click();
  await expect(page.getByRole("radio", { name: "Poster vector" })).not.toBeChecked();
  await expect(page.getByLabel("Notes for the writer")).toHaveValue("");
  await expect(page.getByRole("switch", { name: "Music" })).toBeChecked();
  await expect(page.getByLabel("Topic")).toHaveValue("The last lightship");
  await expect(page.getByRole("button", { name: "Back to the defaults" })).toHaveCount(0);
});

test("Faceless: a channel keeps its notes, and is renamed and deleted", async ({ page }) => {
  const name = `e2e tides ${Date.now()}`;
  await page.goto("/faceless");
  await page.getByLabel("Notes for the writer").fill("Maritime history only.");
  await page.getByRole("button", { name: "New channel" }).click();
  await page.getByRole("dialog", { name: "New channel" }).getByLabel("Channel name").fill(name);
  await page.getByRole("button", { name: "Create channel" }).click();
  await expect(page.getByLabel("Channel", { exact: true })).toHaveValue(/.+/);

  await page.getByRole("button", { name: "Rename" }).click();
  const rename = page.getByRole("dialog", { name: "Rename the channel" });
  await rename.getByLabel("Channel name").fill(`${name} II`);
  await rename.getByRole("button", { name: "Rename" }).click();
  await page.reload();
  await page.getByLabel("Channel", { exact: true }).selectOption({ label: `${name} II` });
  await expect(page.getByLabel("Notes for the writer")).toHaveValue("Maritime history only.");

  await page.getByRole("button", { name: "Delete" }).click();
  await page.getByRole("button", { name: "Delete the channel" }).click();
  await expect(page.getByLabel("Channel", { exact: true })).toHaveValue("");
  await expect(page.getByRole("option", { name: `${name} II` })).toHaveCount(0);
});
