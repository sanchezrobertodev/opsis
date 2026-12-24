import { readFileSync } from "node:fs";
import path from "node:path";
import { type APIRequestContext, expect, type Page, test } from "@playwright/test";

const FIXTURES = path.resolve(__dirname, "../../../fixtures");
const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";

/** A file sent straight to the library: its id. */
async function uploaded(request: APIRequestContext, file: string, mimeType: string): Promise<string> {
  const sent = await request.post(`${API}/uploads`, { multipart: {
    file: { name: path.basename(file), mimeType, buffer: readFileSync(path.join(FIXTURES, file)) } } });
  return (await sent.json()).id;
}

async function useIn(page: Page, asset: string, place: string | RegExp) {
  await page.goto(`/library?asset=${asset}`);
  await page.getByRole("button", { name: "Use in…" }).click();
  await page.getByRole("dialog", { name: /^Use this/ }).getByRole("button", { name: place }).click();
}

test("Use in…: a picture opens in a studio and in a template, already in place", async ({ page, request }) => {
  const picture = await uploaded(request, "images/person.jpg", "image/jpeg");
  await useIn(page, picture, /^Lipsync/);
  await expect(page).toHaveURL(/\/lipsync$/);
  await expect(page.getByRole("group", { name: "Who speaks: a picture or a clip" }).locator("img")).toBeVisible();

  await useIn(page, picture, /^Talking photo/);
  const form = page.getByRole("dialog", { name: "Talking photo" });
  await expect(form.getByRole("group", { name: "A portrait" }).locator("img")).toBeVisible();
  await expect(form.getByRole("combobox", { name: "Voice" })).toHaveValue(""); // left open: the default one speaks
  await page.keyboard.press("Escape"); // nothing was typed, so it closes without asking
  await expect(form).toBeHidden();
  await page.reload(); // closed for good
  await expect(page.getByRole("button", { name: /Talking photo/ })).toBeVisible();
  await expect(form).toBeHidden();
});

test("Use in…: a clip opens in Object swap, and goes into a film with a sound beside it", async ({ page, request }) => {
  const clip = await uploaded(request, "videos/clip_3s_720p.mp4", "video/mp4");
  await useIn(page, clip, /^Object swap/);
  await expect(page).toHaveURL(/\/swap$/);
  await expect(page.getByRole("button", { name: "Select on this frame" })).toBeVisible();

  const title = `e2e use in ${Date.now()}`;
  const film = await (await request.post(`${API}/projects`, { data: { title } })).json();
  await useIn(page, clip, title);
  await expect(page.getByText(`Added to ${title}`)).toBeVisible();
  await expect(page).toHaveURL(/\/library$/); // another one can follow
  await useIn(page, await uploaded(request, "audio/line.mp3", "audio/mpeg"), title);
  await page.getByRole("button", { name: "Open the film" }).last().click();
  await expect(page).toHaveURL(new RegExp(`/cinema/${film.id}$`));
  await page.getByRole("radio", { name: "Cut" }).click();
  await expect(page.getByLabel("Film length")).toHaveText(/^0?0:0[35]/);
  await expect(page.getByText("line.mp3").first()).toBeVisible();
});
