import { readFileSync } from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";
const CLIP = path.resolve(__dirname, "../../../fixtures/videos/clip_3s.mp4");
const CHANNEL = { client: true, return_url: "http://localhost:3000/settings/youtube", channel: "Griffin Tales", live: true };

test("YouTube: what Google sends back connects the channel once and leaves the address", async ({ page }) => {
  // Google and YouTube are answered for here, so the test never leaves the machine
  const sent: unknown[] = [];
  await page.route("**/youtube/connect", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: CHANNEL });
  });
  // what the page asked before that is answered after it, and still knows of no channel
  const pause = (ms: number) => new Promise((done) => setTimeout(done, ms));
  let answered = false;
  await page.route(`${API}/youtube`, async (route) => {
    const before = await route.fetch();
    await pause(500);
    await route.fulfill({ response: before }).catch(() => {}); // the page gave up on it
    await pause(200);
    answered = true;
  }, { times: 1 });
  await page.goto("/settings/youtube?state=xyz&code=4%2Fabc&scope=youtube.upload");
  await expect.poll(() => answered).toBe(true);
  await expect(page.getByText("Griffin Tales", { exact: true })).toBeVisible({ timeout: 1000 });
  await expect(page).toHaveURL(/\/settings\/youtube$/);
  expect(sent).toEqual([{ code: "4/abc", state: "xyz" }]);

  await page.goto("/settings/youtube?error=access_denied&state=xyz");
  await expect(page.getByText("Google wasn’t given permission, so nothing changed")).toBeVisible();
  // without a client there's nothing to sign in with; the client is given this studio's own address
  await expect(page.getByRole("button", { name: "Connect your channel" })).toBeDisabled();
  await expect(page.getByText(/^http.*:3000\/settings\/youtube$/)).toBeVisible();
  await expect(page.getByRole("list", { name: "Your Google client" }).getByText("YouTube client ID")).toBeVisible();
  expect(sent).toHaveLength(1);
});

test("YouTube: one that's up already is posted again only once the form has said so", async ({ page, request }) => {
  const clip = await (await request.post(`${API}/uploads`, { multipart: {
    file: { name: "The griffin.mp4", mimeType: "video/mp4", buffer: readFileSync(CLIP) } } })).json();
  const up = { id: crypto.randomUUID(), asset_id: clip.id, status: "posted", sent: 1, mock: false, title: "The griffin",
    description: "It wakes.", tags: [], privacy: "public", publish_at: null, made_for_kids: false, synthetic: true,
    url: "https://youtu.be/video-0", note: null, created_at: "2026-12-25T10:00:00Z" };
  let channel = "Griffin Tales";
  await page.route(`${API}/youtube`, (route) => route.fulfill({ json: { ...CHANNEL, channel } }));
  await page.route("**/youtube/posts?*", (route) => route.fulfill({ json: [
    { ...up, id: crypto.randomUUID(), mock: true, url: null }, // a stand-in made since
    { ...up, id: crypto.randomUUID(), status: "failed", url: null }, up] }));
  await page.route("**/youtube/posts", (route) => {
    channel = "Another";
    return route.fulfill({ status: 409, json: { detail: "it would go to Another on YouTube now" } });
  });
  await page.goto(`/library?asset=${clip.id}`);
  await page.getByRole("button", { name: "Post to YouTube" }).click();
  const form = page.getByRole("dialog", { name: "Post to YouTube" });
  await expect(form.getByText("It’s on YouTube already. Posting it again makes a second video there.")).toBeVisible();
  const asked = page.waitForRequest((r) => r.method() === "POST" && r.url().endsWith("/youtube/posts"));
  await form.getByRole("button", { name: "Post it again" }).click();
  expect((await asked).postDataJSON()).toMatchObject({ channel: "Griffin Tales", again: true });
  await expect(form.getByText("It goes to Another.")).toBeVisible(); // switched in another tab: look again
});

test("YouTube: a video from the library is posted once it's been looked over", async ({ page, request }) => {
  const clip = await (await request.post(`${API}/uploads`, { multipart: {
    file: { name: "The griffin.mp4", mimeType: "video/mp4", buffer: readFileSync(CLIP) } } })).json();
  await page.goto(`/library?asset=${clip.id}`);
  await page.getByRole("button", { name: "Post to YouTube" }).click();
  const form = page.getByRole("dialog", { name: "Post to YouTube" });
  await expect(form.getByLabel("Title")).toHaveValue("The griffin.mp4");
  await form.getByLabel("Title").fill("The griffin");
  const go = form.getByRole("button", { name: "Post it" });
  await expect(form.getByText("Say whether it’s made for kids.")).toBeVisible(); // never assumed
  await form.getByRole("radiogroup", { name: "Is it made for kids?" }).getByRole("radio", { name: "No" }).click();
  await form.getByLabel("Description").fill("é".repeat(2501)); // YouTube counts bytes
  await expect(form.getByText("The description is 2 too long.")).toBeVisible();
  await expect(go).toBeDisabled();
  await form.getByLabel("Description").fill("It wakes.");
  await form.getByRole("radio", { name: "Later" }).click();
  await expect(form.getByText("Say when it goes public: some time from now.")).toBeVisible();
  await form.getByLabel("When it goes public").fill("2999-01-01T09:00");
  await expect(form.getByRole("switch", { name: "Say it’s made with AI" })).toBeChecked();
  page.once("dialog", (d) => void d.dismiss()); // what was typed isn't dropped by a stray Escape
  await page.keyboard.press("Escape");
  await expect(form.getByLabel("Description")).toHaveValue("It wakes.");
  const asked = page.waitForRequest((r) => r.method() === "POST" && r.url().endsWith("/youtube/posts"));
  await go.click();
  expect((await asked).postDataJSON()).toMatchObject({ title: "The griffin", privacy: "private", made_for_kids: false,
    synthetic: true, publish_at: new Date("2999-01-01T09:00").toISOString(), channel: null, again: false });
  await expect(form).toBeHidden();
  await expect(page.getByText("A stand-in for a post: Generation wasn’t live, so nothing went to YouTube.")).toBeVisible();
});
