import { expect, type Page, test } from "@playwright/test";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";

test("a page whose list can't load says so instead of looking empty", async ({ context }) => {
  test.setTimeout(60_000);
  await Promise.all(([
    ["/create/video", "generations?*", "your takes"], ["/templates", "templates", "the templates"],
    ["/jutsu3d", "projects?*", "your scenes"], ["/settings", "budget", "the settings"],
  ] as const).map(async ([path, call, what]) => {
    const page = await context.newPage();
    // a take an earlier test left rendering would reload the list before the button is pressed
    await page.route(`${API}/events/stream`, (r) => r.abort());
    await page.route(`${API}/${call}`, (r) => r.abort());
    await page.goto(path);
    const failed = page.getByRole("alert").filter({ hasText: `Couldn’t load ${what}` });
    await expect(failed).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(/^No (takes|scenes) yet/)).toHaveCount(0);
    await page.unroute(`${API}/${call}`);
    await failed.getByRole("button", { name: "Try again" }).click();
    await expect(failed).toHaveCount(0);
  }));
});

async function generate(page: Page, prompt: string, options: { duration?: string } = {}) {
  await page.goto("/create/video");
  await page.getByRole("button", { name: /Choose a model|Veo|Kling|Seedance/ }).first().waitFor();
  await page.getByPlaceholder(/Describe the shot/).fill(prompt);
  if (options.duration) {
    await page.getByRole("radiogroup", { name: "Duration (s)" }).getByRole("radio", { name: options.duration }).click();
  }
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  // the new take is the first card in the sheet
  return page.getByRole("article").filter({ hasText: prompt }).first();
}

test("a mock text-to-video take renders as a slate, then plays, then appears in the library", async ({ page }) => {
  const prompt = `e2e: harbor at dawn, gulls overhead ${Date.now()}`;
  const take = await generate(page, prompt, { duration: "4" });

  // slate while it renders
  await expect(take.getByText(/provider's queue|Rendering|Waiting|Sending|Saving/)).toBeVisible();

  // becomes a playable video with the requested length
  const video = take.locator("video");
  await expect(video).toBeVisible();
  await expect(take.getByText("4.0s", { exact: true })).toBeVisible();
  await expect(take.getByText("free", { exact: true })).toBeVisible();

  await page.goto("/library");
  await expect(page.getByRole("button", { name: new RegExp(prompt.slice(0, 30)) }).first()).toBeVisible();
});

test("a moderation failure explains itself instead of failing silently", async ({ page }) => {
  const prompt = `e2e: blocked [[mock:fail=moderation]] ${Date.now()}`;
  const take = await generate(page, prompt);
  await expect(take.getByText("Blocked by the provider's content rules")).toBeVisible();
});

test("a running take can be canceled", async ({ page }) => {
  const prompt = `e2e: long take [[mock:slow]] ${Date.now()}`;
  const take = await generate(page, prompt);
  await take.getByRole("button", { name: "Cancel this take" }).click();
  await expect(take.getByText("Canceled")).toBeVisible();
});

test("a take that's checked again counts as rendering", async ({ page, request }) => {
  const prompt = `e2e: lost on the way [[mock:ambiguous]] ${Date.now()}`;
  await generate(page, prompt);
  const find = async () => (await (await request.get(`${API}/generations?output_type=video&limit=20`)).json()).items
    .find((g: { request: { prompt: string } }) => g.request.prompt === prompt);
  await expect.poll(async () => (await find())?.status).toBe("unknown");
  const { id } = await find();

  // the mock has no job to ask about again, so what the server says then is played here
  let say!: (event: string) => void;
  const said = new Promise<string>((r) => { say = r; });
  let streams = 0;
  await page.route(`${API}/events/stream`, async (r) => {
    if (!streams++) await r.fulfill({ contentType: "text/event-stream", body: await said }); // a second one is left waiting
  });
  let rendering: object[] = [];
  await page.route(/\/generations\?.*status=active/, (r) => r.fulfill({ json: { items: rendering, next_cursor: null } }));
  await page.reload();
  await expect(page.getByRole("article").filter({ hasText: prompt })).toBeVisible();
  const count = page.getByTitle("Generations rendering now");
  await expect(count).toHaveCount(0);
  rendering = [{ id, status: "in_progress", created_at: "2026-12-25T00:00:00Z" }];
  say(`data: ${JSON.stringify({ id: 1, topic: "generation", type: "generation.in_progress", subject_id: id, payload: { status: "in_progress" } })}\n\n`);
  await expect(count).toContainText("1");
  await request.post(`${API}/generations/${id}/resolve-unknown`, { headers: { origin: "http://localhost:3000" } });
});

test("a pinned provider reaches the estimate and says why it can't run in mock mode; Auto runs on the mock", async ({ page }) => {
  // a pin kept from Mixed or Live, as the form remembers it
  await page.addInitScript(() => {
    const d = { prompt: "e2e: a fox in the snow", negativePrompt: "", params: {}, media: {}, takes: 1, direction: {} };
    localStorage.setItem("studio-drafts", JSON.stringify({ version: 3, state: {
      video: { ...d, modelId: "seedance-2.6", routes: { "seedance-2.6": "seedance-2.6@fal" } }, image: d, edit: d, motion: d,
    } }));
  });
  const pinnedEstimate = page.waitForRequest((r) => r.url().endsWith("/registry/estimate")
    && r.postDataJSON()?.route_policy === "pinned:seedance-2.6@fal");
  await page.goto("/create/video");
  await pinnedEstimate;

  const provider = page.getByLabel("Provider", { exact: true });
  await expect(provider).toHaveValue("seedance-2.6@fal");
  await expect(provider.locator("option", { hasText: "fal.ai" })).toBeDisabled();
  await expect(provider.locator("option", { hasText: "fal.ai" })).not.toContainText("mock mode"); // said in full below
  await expect(provider.locator("option", { hasText: "Replicate" })).toContainText("mock mode is on");
  await expect(page.getByText("fal.ai can't run this: mock mode is on")).toBeVisible();
  const generate = page.getByRole("button", { name: "Generate", exact: true });
  await expect(generate).toBeDisabled();

  await provider.selectOption("");
  await expect(page.getByText(/Free mock run/)).toBeVisible();
  const created = page.waitForRequest((r) => r.url().endsWith("/generations") && r.method() === "POST");
  await generate.click();
  expect((await created).postDataJSON().route_policy).toBe("cheapest_healthy");
});

test("every studio has shipped, so none is shown as coming soon", async ({ page }) => {
  const soon = await page.goto("/soon/worlds");
  expect(soon?.status()).toBe(404);
  await page.goto("/create/video");
  await expect(page.getByRole("link", { name: "Worlds" })).toHaveAttribute("href", "/worlds");
});

test("Enhance leaves what's typed after leaving and coming back, and offers its answer", async ({ page }) => {
  let answer!: () => void;
  const answered = new Promise<void>((done) => { answer = done; });
  await page.route("**/llm/enhance", async (route) => { await answered; await route.continue(); });
  await page.goto("/create/video");
  const prompt = page.getByPlaceholder(/Describe the shot/);
  await prompt.fill("a fox");
  await page.getByRole("button", { name: "Enhance", exact: true }).click();
  await expect(prompt).not.toBeEditable();
  await page.getByRole("link", { name: "Library" }).click();
  await expect(prompt).toHaveCount(0);
  await page.getByRole("link", { name: "Create video" }).click();
  await prompt.fill("a fox in the snow");
  answer();
  await expect(page.getByText(/but you changed the prompt meanwhile$/)).toBeVisible();
  await expect(prompt).toHaveValue("a fox in the snow");
  await page.getByRole("button", { name: "Use it" }).click();
  await expect(prompt).not.toHaveValue("a fox in the snow");
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(prompt).toHaveValue("a fox in the snow");
});
