import { type APIRequestContext, expect, type Page, test } from "@playwright/test";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";
const headers = { origin: "http://localhost:3000" };

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- each kind of project has its own document
type Doc = any;
async function project(request: APIRequestContext, kind: "cinema" | "jutsu3d", title: string, change: (doc: Doc) => Doc) {
  const made = await (await request.post(`${API}/projects`, { headers, data: { title, kind } })).json();
  const saved = await request.put(`${API}/projects/${made.id}`, { headers, data: { version: made.version, document: change(made.document) } });
  expect(saved.ok()).toBe(true);
  return { id: made.id as string, at: `/${kind}/${made.id}` };
}
const blocking = (request: APIRequestContext) => project(request, "jutsu3d", "A scene by keyboard", (d) => {
  const box = d.objects.find((o: Doc) => o.kind !== "camera") ?? d.objects[0];
  return { ...d, timeline: { ...d.timeline, tracks: [{ object_id: box.id, keys: [{ t: 0 }, { t: 2 }] }] } };
});

/** Sliders and menus on the page that a screen reader would announce without a name. */
const nameless = (page: Page) => page.locator("main input, main select, main textarea").evaluateAll((all) => all
  .filter((e) => (e as HTMLInputElement).type !== "file" && !(e as HTMLInputElement).labels?.length && !e.getAttribute("aria-label")?.trim())
  .map((e) => e.outerHTML.slice(0, 120)));

test("A row of options is one Tab stop, and the arrow keys pick in it", async ({ page }) => {
  await page.goto("/faceless");
  const theme = page.getByRole("radiogroup", { name: "Theme" });
  await expect(theme.getByRole("radio", { name: "Storytelling" })).toBeChecked();
  await expect(theme.locator("[role=radio][tabindex='0']")).toHaveText("Storytelling");
  await theme.getByRole("radio", { name: "Storytelling" }).focus();
  await page.keyboard.press("ArrowLeft");
  await expect(theme.getByRole("radio", { name: "Kids" })).toBeChecked();
  await expect(theme.getByRole("radio", { name: "Kids" })).toBeFocused();
  await page.keyboard.press("Home");
  await page.keyboard.press("ArrowUp"); // round to the last one
  await expect(theme.getByRole("radio").last()).toBeChecked();
  await page.keyboard.press("Tab"); // on to the styles, at the chosen one
  const styles = page.getByRole("radiogroup", { name: "Style" });
  const chosen = await styles.getByRole("radio", { checked: true }).innerText();
  await styles.getByRole("radio", { checked: true }).focus();
  await page.keyboard.press("ArrowRight");
  await expect(styles.getByRole("radio", { checked: true })).toBeFocused();
  expect(await styles.getByRole("radio", { checked: true }).innerText()).not.toBe(chosen);
});

test("The arrow keys never switch the studio to billed routes; Enter does", async ({ page }) => {
  const asked: unknown[] = [];
  await page.route(`${API}/budget`, async (route) => {
    const real = await (await route.fetch({ method: "GET", postData: null })).json();
    if (route.request().method() !== "GET") asked.push(route.request().postDataJSON());
    await route.fulfill({ json: { ...real, provider_modes: ["mock", "mixed", "live"], llm_modes: ["mock", "live"] } });
  });
  await page.goto("/settings");
  const modes = page.getByRole("radiogroup", { name: "Generation mode" });
  await modes.getByRole("radio", { name: "Mock" }).focus();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  await expect(modes.getByRole("radio", { name: "Live" })).toBeFocused();
  await page.keyboard.press("Shift+Tab"); // out of the row, not back to Mock
  await expect(modes.locator(":focus")).toHaveCount(0);
  await page.keyboard.press("Tab"); // and in again at what's picked
  await expect(modes.getByRole("radio", { name: "Mock" })).toBeFocused();
  await page.keyboard.press("ArrowLeft"); // round to the last one
  await expect(modes.getByRole("radio", { name: "Live" })).toBeFocused();
  await page.waitForTimeout(300);
  expect(asked).toEqual([]);
  await page.keyboard.press("Enter");
  await expect.poll(() => asked).toEqual([{ provider_mode: "live" }]); // answered here, never sent to the studio
});

test("Every slider and menu has a name", async ({ page, request }) => {
  const scene = await blocking(request);
  const film = await project(request, "cinema", "A film by keyboard", (d) => ({ ...d, scenes: [
    { id: "cone", heading: "EXT. PIER - DAWN", summary: "", shots: [{ id: "sone", action: "The lamp goes out" }] }] }));
  const missing: Record<string, string[]> = {};
  for (const at of ["/create/video", "/create/image", "/faceless", "/swap", "/lipsync", "/sequence", "/worlds", "/settings", "/settings/spending", film.at, scene.at]) {
    await page.goto(at);
    await page.waitForLoadState("networkidle").catch(() => undefined);
    const found = await nameless(page);
    if (found.length) missing[at] = found;
  }
  expect(missing).toEqual({});

  await expect(page.getByRole("slider", { name: "Room light" })).toBeVisible();
  await page.getByRole("button", { name: "+ Point light" }).click();
  await expect(page.getByRole("slider", { name: "Strength" })).toBeVisible();
  await page.goto("/faceless");
  await expect(page.getByRole("slider", { name: "Length" })).toHaveAttribute("aria-valuetext", "1 min");
  await page.goto(film.at);
  await expect(page.getByRole("slider", { name: "Takes per shot" })).toBeVisible();
});

test("3D blocking: Space presses the button reached with Tab, plays after a click, and Delete takes one key", async ({ page, request }) => {
  await page.goto((await blocking(request)).at);
  await expect(page.getByRole("button", { name: "Play" })).toBeVisible();
  const mode = page.getByRole("radiogroup", { name: "Gizmo" });
  await page.getByRole("button", { name: "Through the camera" }).focus();
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Tab"); // here by keyboard now
  await page.keyboard.press("Space");
  await expect(page.getByRole("button", { name: "Through the camera" })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: "Play" })).toBeVisible(); // it didn't start playing
  await mode.getByRole("radio", { name: "Rotate" }).click();
  await page.keyboard.press("Space");
  await expect(page.getByRole("button", { name: "Pause" })).toBeVisible();
  await page.getByRole("button", { name: "Pause" }).click();

  await page.getByRole("button", { name: /^Key at 2 s/ }).focus();
  await page.keyboard.press("Delete");
  await expect(page.getByRole("button", { name: /^Key at 2 s/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^Key at 0 s/ })).toHaveCount(1); // the object and its other key stay
});
