import { expect, test } from "@playwright/test";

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
