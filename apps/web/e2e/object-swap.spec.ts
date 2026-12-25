import { expect, test } from "@playwright/test";

test("Object swap: click the object on a frame, find it, swap it, keep the rest as filmed", async ({ page }) => {
  test.setTimeout(120_000);
  await page.goto("/swap");

  const clip = page.getByRole("group", { name: "Clip" });
  await clip.getByRole("button", { name: "From library" }).click();
  const dialog = page.getByRole("dialog", { name: "Choose from your library" });
  // not a clip other tests upload: it's too small for the editor
  await dialog.getByRole("listitem").filter({ hasNotText: "clip_3s" }).first().getByRole("button").click();
  await expect(dialog).toBeHidden();

  await page.getByRole("button", { name: "Select on this frame" }).click();
  const frame = page.getByRole("img", { name: "Clicks on the frame" });
  await expect(page.getByAltText("The frame to select on")).toHaveJSProperty("complete", true);
  await frame.scrollIntoViewIfNeeded();
  const box = (await frame.boundingBox())!;
  await page.mouse.click(box.x + box.width * 0.5, box.y + box.height * 0.5);
  await expect(page.getByText(/^Click more of the object/)).toBeVisible();
  await page.keyboard.down("Alt");  // Alt-click marks what isn't the object
  await page.mouse.click(box.x + box.width * 0.9, box.y + box.height * 0.1);
  await page.keyboard.up("Alt");
  await page.getByRole("button", { name: "Find the object" }).click();
  await expect(page.getByText(/^Highlighted is what will change/)).toBeVisible({ timeout: 60_000 });

  await page.getByLabel("Replace it with", { exact: true }).fill("Replace it with a small potted cactus");
  await expect(page.getByText(/free on mock routes/)).toBeVisible();
  await page.goto("/library"); // the clip, the selection (it's paid for) and what to put there are kept
  await page.goto("/swap");
  await expect(page.getByText(/^Highlighted is what will change/)).toBeVisible();
  await expect(page.getByLabel("Replace it with", { exact: true })).toHaveValue("Replace it with a small potted cactus");
  await page.getByRole("button", { name: "Swap it" }).click();
  await expect(page).toHaveURL(/\/runs\//);
  await expect(page.getByText(/^Done, /)).toBeVisible({ timeout: 90_000 });
  await expect(page.getByText(/keep the rest as filmed/)).toBeVisible();
  await expect(page.locator("main video").first()).toBeVisible();
});

test("Object swap: a replaced model kept from before is its successor, once, and a late frame stays with its clip", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("form-drafts", JSON.stringify({ version: 1,
    state: { swap: { models: ["kling-o3-edit", "kling-4.0"] } } })));
  await page.goto("/swap");
  await expect(page.getByRole("checkbox", { name: /^Kling 4\.0/ })).toBeChecked();
  await expect(page.getByRole("checkbox", { checked: true })).toHaveCount(1);

  const clip = page.getByRole("group", { name: "Clip" });
  const dialog = page.getByRole("dialog", { name: "Choose from your library" });
  const pick = async (n: number) => {
    await clip.getByRole("button", { name: "From library" }).click();
    await dialog.getByRole("listitem").nth(n).getByRole("button").click();
    await expect(dialog).toBeHidden();
  };
  let grab!: () => void;
  const grabbed = new Promise<void>((done) => { grab = done; });
  await page.route("**/frames", async (route) => { await grabbed; await route.continue(); });
  await pick(0);
  const answer = page.waitForResponse((r) => r.url().endsWith("/frames"));
  await page.getByRole("button", { name: "Select on this frame" }).click();
  await clip.getByRole("button", { name: /^Remove / }).click();
  await pick(1);
  grab();
  await answer;
  await expect(page.getByRole("button", { name: "Select on this frame" })).toBeEnabled();
  await page.waitForTimeout(500);
  await expect(page.getByAltText("The frame to select on")).toHaveCount(0);
});
