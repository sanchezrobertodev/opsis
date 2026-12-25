import { readFileSync } from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";
const FIXTURES = path.resolve(__dirname, "../../../fixtures");
const PICTURE = path.join(FIXTURES, "images", "keyframe.png");
const CLIP = path.join(FIXTURES, "videos", "clip_3s.mp4");

test("a file is uploaded, named and tagged in the library, found again, and opened by its link", async ({ page }) => {
  const name = `e2e griffin feather ${Date.now()}`;
  await page.goto("/library");
  await page.getByLabel("Files to upload").setInputFiles(PICTURE);
  await expect(page.getByText("Added 1 file to your library")).toBeVisible();

  await page.getByRole("button", { name: /^image keyframe/ }).first().click();
  const file = page.getByRole("dialog");
  await expect(file.getByRole("button", { name: "Close" })).toBeFocused(); // not the name, as if to rename it
  await file.getByLabel("Name").fill("typed by mistake");
  await file.getByLabel("Name").press("Escape");
  await expect(file.getByLabel("Name")).toHaveValue(/^keyframe/);
  await file.getByLabel("Name").fill(name);
  await file.getByLabel("Name").press("Enter");
  await file.getByLabel("Add a tag").fill("nest");
  await file.getByLabel("Add a tag").press("Enter");
  await expect(file.getByRole("button", { name: "Remove the tag nest" })).toBeVisible();
  const link = page.url();
  expect(link).toMatch(/\/library\?asset=[0-9a-f-]{36}$/);
  await file.getByRole("button", { name: "Close" }).click();
  await expect(file).toBeHidden(); // on a slow machine it still covers the search box for a moment
  await expect(page).toHaveURL(/\/library$/);

  await page.getByLabel("Search your library").fill(`nest ${name.slice(-8)}`);
  await expect(page).toHaveURL(/\/library\?q=nest/);
  await expect(page.getByRole("button", { name: `image ${name}` })).toBeVisible();
  await expect(page.locator("main ul > li")).toHaveCount(1);
  await page.reload(); // the address keeps the search
  await expect(page.getByLabel("Search your library")).toHaveValue(/^nest/);
  await expect(page.locator("main ul > li")).toHaveCount(1);

  await page.goto(link);
  await expect(page.getByRole("dialog").getByLabel("Name")).toHaveValue(name);
  await page.goto("/library?asset=00000000-0000-0000-0000-000000000000");
  await expect(page.getByText("That file isn't in your library any more.")).toBeVisible();
  await expect(page).toHaveURL(/\/library$/);
});

test("a new file joins a long library without loading its older pages again", async ({ page, request }) => {
  const upload = async () => (await request.post(`${API}/uploads`, { headers: { origin: "http://localhost:3000" }, multipart: { file: {
    name: "long.png", mimeType: "image/png", buffer: readFileSync(PICTURE) } } })).json();
  const one = await upload();
  const file = (n: number) => ({ ...one, id: `00000000-0000-0000-0000-00000000000${n}`, title: `long ${n}`, created_at: `2026-12-0${n}T10:00:00Z` });
  const asked: (string | null)[] = [];
  let newest = [file(4), file(3)];
  await page.route("**/assets?*", (route) => {
    const cursor = new URL(route.request().url()).searchParams.get("cursor");
    asked.push(cursor);
    return route.fulfill({ json: cursor ? { items: [file(2), file(1)], next_cursor: null } : { items: newest, next_cursor: "older" } });
  });
  await page.goto("/library");
  await page.getByRole("button", { name: "Load more" }).click();
  const tiles = page.locator("main ul > li");
  await expect(tiles).toHaveCount(4);
  newest = [file(5), ...newest];
  await upload(); // the server says a file came in
  await expect(tiles).toHaveCount(5);
  await expect(tiles.first().getByRole("button", { name: "image long 5" })).toBeVisible();
  await expect(tiles.last().getByRole("button", { name: "image long 1" })).toBeVisible();
  expect(asked.filter(Boolean)).toEqual(["older"]);
});

test("Cinema: a clip and a picture of your own go into a film", async ({ page }) => {
  await page.goto("/cinema");
  await page.getByRole("button", { name: "New film" }).click();
  await page.getByLabel("Title").fill(`e2e own clip ${Date.now()}`);
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page).toHaveURL(/\/cinema\/[0-9a-f-]+$/);

  const picker = page.getByRole("dialog", { name: "Choose from your library" });
  await page.getByRole("radio", { name: "Cut" }).click();
  await page.getByRole("button", { name: "Clip from library" }).click();
  await picker.getByLabel("Files to upload").setInputFiles(CLIP);
  await expect(page.getByLabel("Film length")).toHaveText(/^0?0:03/);

  await page.getByRole("radio", { name: "Storyboard" }).click();
  await page.locator("section ol > li").first().getByRole("button", { name: /clip_3s/ }).click();
  const takes = page.getByRole("region", { name: "Takes" });
  await expect(takes.getByText("From your library")).toBeVisible();
  const opening = page.getByRole("region", { name: "Opening frame" });
  await opening.getByRole("button", { name: "From library" }).click();
  await picker.getByLabel("Files to upload").setInputFiles(PICTURE);
  await expect(opening.getByRole("button", { name: "Opening frame option", exact: true })).toHaveCount(1);
  await expect(page.getByText("Starts from the picked opening frame.")).toBeVisible();
  await expect(page.getByText(/^Saved, version/)).toBeVisible();

  await page.reload(); // both come back with the saved film
  await page.getByRole("radio", { name: "Storyboard" }).click();
  await page.locator("section ol > li").first().getByRole("button", { name: /clip_3s/ }).click();
  await expect(takes.getByText("From your library")).toBeVisible();
  await expect(opening.getByRole("button", { name: "Opening frame option", exact: true })).toHaveCount(1);
});
