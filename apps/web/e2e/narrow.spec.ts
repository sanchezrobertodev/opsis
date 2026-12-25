import { readFileSync } from "node:fs";
import path from "node:path";
import { type APIRequestContext, expect, type Page, test } from "@playwright/test";
import { STUDIOS } from "../src/lib/studios";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";
const headers = { origin: "http://localhost:3000" };
const PHONE = { viewport: { width: 375, height: 812 }, hasTouch: true, isMobile: true };

async function upload(request: APIRequestContext, name: string, mimeType: string): Promise<string> {
  const buffer = readFileSync(path.resolve(__dirname, "../../../fixtures", name));
  const r = await request.post(`${API}/uploads`, { headers, multipart: { file: { name: path.basename(name), mimeType, buffer } } });
  return (await r.json()).id;
}

async function project(request: APIRequestContext, kind: "cinema" | "jutsu3d", title: string, change: (doc: Doc) => Doc) {
  const made = await (await request.post(`${API}/projects`, { headers, data: { title, kind } })).json();
  const saved = await request.put(`${API}/projects/${made.id}`, { headers, data: { version: made.version, document: change(made.document) } });
  expect(saved.ok()).toBe(true);
  return `/${kind}/${made.id}`;
}
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- each kind of project has its own document
type Doc = any;

const film = (request: APIRequestContext) => project(request, "cinema", "A film on a phone, before filming", (d) => ({ ...d, scenes: [
  { id: "cone", heading: "EXT. PIER - DAWN", summary: "", shots: ["The lamp goes out", "She climbs the stair", "The lamp burns again"]
    .map((action, i) => ({ id: `s${["one", "two", "tre"][i]}`, action })) }] }));

const blocking = (request: APIRequestContext) => project(request, "jutsu3d", "A scene on a phone", (d) => {
  const box = d.objects.find((o: Doc) => o.kind !== "camera") ?? d.objects[0];
  return { ...d, timeline: { ...d.timeline, tracks: [{ object_id: box.id, keys: [{ t: 0 }, { t: 2 }] }] } };
});

/** What's wrong with how the page fits its window, in words; nothing when it fits. */
const misfits = (page: Page) => page.evaluate(() => {
  const main = document.querySelector("main")!;
  const all = [main, ...main.querySelectorAll<HTMLElement>("*")].filter((e) => e.getClientRects().length && !["TEXTAREA", "SELECT"].includes(e.tagName));
  const found: string[] = [];
  const title = document.querySelector("header h1")!;
  if (title.scrollWidth > title.clientWidth || title.scrollHeight > title.clientHeight) found.push(`the title "${title.textContent}" is cut`);
  const scrolls = (e: HTMLElement) => /auto|scroll/.test(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight + 1;
  const boxes = all.filter(scrolls);
  for (const [i, a] of boxes.entries()) {
    for (const b of boxes.slice(i + 1)) {
      const [p, q] = [a.getBoundingClientRect(), b.getBoundingClientRect()];
      if (!a.contains(b) && p.left < q.right && q.left < p.right) found.push(`boxes ${Math.round(p.height)} and ${Math.round(q.height)} px high scroll one above the other`);
    }
  }
  const edge = document.documentElement.clientWidth;
  // a row that's meant to scroll sideways (Settings' sections) holds what sticks out of it
  const held = (e: Element | null): boolean => !!e && e !== main && (/auto|scroll|hidden|clip/.test(getComputedStyle(e).overflowX) || held(e.parentElement));
  for (const e of all) if (e.getBoundingClientRect().right > edge + 1 && !held(e)) found.push(`${e.tagName} "${(e.textContent ?? "").trim().slice(0, 30)}" runs off the side`);
  for (const e of all) if (scrolls(e) && e.scrollWidth > e.clientWidth + 1) found.push(`${e.clientWidth} px of page scrolls sideways to ${e.scrollWidth}`);
  return [...new Set(found)].slice(0, 5);
});

async function everyPageFits(page: Page, request: APIRequestContext) {
  const pages = [...STUDIOS.map((s) => s.href), "/settings/spending", "/settings/providers", "/settings/local",
                 await film(request), await blocking(request)];
  const wrong: Record<string, string[]> = {};
  for (const at of pages) {
    await page.goto(at);
    await expect(page.locator("header h1")).not.toHaveText("Studio");
    await page.waitForLoadState("networkidle").catch(() => undefined);
    const found = await misfits(page);
    if (found.length) wrong[at] = found;
  }
  expect(wrong).toEqual({});
}

test("A window of 900 pixels: every page is one scroll that fits, and the 3D scene is on top", async ({ page, request }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 900, height: 700 });
  await everyPageFits(page, request);
  await page.goto(await blocking(request));
  const scene = page.locator("main canvas").first();
  await expect.poll(async () => (await scene.boundingBox())?.height).toBeGreaterThan(300);
  expect((await scene.boundingBox())!.y).toBeLessThan((await page.getByRole("button", { name: "+ Box" }).boundingBox())!.y);
});

test.describe("On a phone", () => {
  test.use(PHONE);

  test("Every page is one scroll that fits, with its title whole", async ({ page, request }) => {
    test.setTimeout(180_000);
    await everyPageFits(page, request);
  });

  test("Dialogs close with a button and still start on their first field", async ({ page }) => {
    await page.goto("/cinema");
    await page.getByRole("button", { name: "New film" }).tap();
    const naming = page.getByRole("dialog", { name: "New film" });
    await expect(naming.getByLabel("Title")).toBeFocused();
    await naming.getByRole("button", { name: "Close" }).tap();
    await expect(naming).toBeHidden();

    await page.goto("/characters");
    await page.getByRole("button", { name: "New from images" }).tap();
    const character = page.getByRole("dialog", { name: "New character" });
    await character.getByLabel("Name").fill("Nobody yet");
    page.once("dialog", (d) => void d.dismiss()); // keep editing
    await character.getByRole("button", { name: "Close" }).tap();
    await expect(character).toBeVisible();
    await expect(character.getByLabel("Name")).toHaveValue("Nobody yet");
    page.once("dialog", (d) => void d.accept());
    await character.getByRole("button", { name: "Close" }).tap();
    await expect(character).toBeHidden();
  });

  test("A shot opens over the storyboard; a finger scrolls by its card and moves it by its handle", async ({ page, request }) => {
    await page.goto(await film(request));
    await page.getByRole("button", { name: /The lamp goes out/ }).tap();
    const words = page.getByLabel("What happens");
    await expect(words).toBeInViewport();
    await expect(page.getByRole("button", { name: "Back to the storyboard" })).toBeFocused();
    await page.getByRole("button", { name: "Back to the storyboard" }).tap();
    await expect(words).toBeHidden();
    await expect(page.getByRole("button", { name: /The lamp goes out/ })).toBeFocused();
    await page.getByRole("button", { name: "Film settings", exact: true }).tap();
    await expect(page.getByRole("button", { name: "Back to the storyboard" })).toBeInViewport();
    await page.getByRole("button", { name: "Back to the storyboard" }).tap();

    const cdp = await page.context().newCDPSession(page);
    const swipe = async (from: { x: number; y: number }, dy: number) => {
      const at = (y: number) => [{ x: from.x, y }];
      await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: at(from.y) });
      for (let i = 1; i <= 12; i++) {
        await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: at(from.y + (dy * i) / 12) });
        await page.waitForTimeout(30);
      }
      await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    };
    const middle = async (name: RegExp) => {
      const b = (await page.getByRole("button", { name }).boundingBox())!;
      return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
    };
    const order = () => page.locator("main ol > li button[aria-pressed]").evaluateAll((all) => all.map((b) => /The lamp goes out|She climbs|burns again/.exec(b.textContent ?? "")?.[0]));
    const start = await order();
    await page.getByRole("button", { name: /The lamp goes out/ }).scrollIntoViewIfNeeded();
    const top = (await middle(/The lamp goes out/)).y;
    await swipe(await middle(/The lamp goes out/), -200);
    await expect.poll(async () => (await middle(/The lamp goes out/)).y).toBeLessThan(top - 100); // the page scrolled
    expect(await order()).toEqual(start);

    // the card at the top, so the drag stays clear of the edge that scrolls the list
    await page.getByRole("button", { name: /The lamp goes out/ }).evaluate((e) => e.scrollIntoView());
    const [handle, second] = [await middle(/^Move shot 01/), await middle(/She climbs/)];
    await swipe(handle, second.y - handle.y + 40);
    await expect.poll(order).toEqual(["She climbs", "The lamp goes out", "burns again"]);
  });

  test("What a mouse finds by hovering is in view: taking a picture out, removing a 3D key", async ({ page, request }) => {
    await upload(request, "images/keyframe.png", "image/png");
    await page.goto("/lipsync");
    await page.getByRole("button", { name: "From library" }).first().tap();
    await page.getByRole("dialog").getByRole("button", { name: /keyframe/ }).first().tap();
    const out = page.getByRole("button", { name: /^Remove keyframe/ });
    await expect(out).toHaveCSS("opacity", "1");
    await out.tap();
    await expect(out).toHaveCount(0);

    await page.goto(await blocking(request));
    const key = page.getByRole("button", { name: /^Key at 2 s/ });
    await key.tap();
    await page.getByRole("button", { name: "Remove this key" }).tap();
    await expect(key).toHaveCount(0);
    await expect(page.getByRole("button", { name: /^Key at 0 s/ })).toHaveCount(1);
  });

  test("Motion control keeps what's picked in view", async ({ page }) => {
    await page.goto("/motion");
    await page.getByRole("button", { name: /^Dolly out/ }).tap();
    await page.getByRole("button", { name: /^Static/ }).last().scrollIntoViewIfNeeded();
    await expect(page.getByText("Dolly out", { exact: true }).last()).toBeInViewport();
    await page.getByRole("button", { name: "Shoot this", exact: true }).tap();
    await expect(page).toHaveURL(/\/create\/video$/);
    await expect(page.getByText("Dolly out").first()).toBeVisible();
  });
});
