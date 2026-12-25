import { type APIRequestContext, expect, test } from "@playwright/test";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";
const headers = { origin: "http://localhost:3000" };

/** A scene with a camera and one model that stands still (a GLB without clips). */
async function sceneWithModel(request: APIRequestContext, name: string) {
  const text = JSON.stringify({ asset: { version: "2.0" }, scene: 0, scenes: [{ nodes: [0] }], nodes: [{ name: "still" }] });
  const json = Buffer.from(text.padEnd(Math.ceil(text.length / 4) * 4));
  const head = Buffer.alloc(20);
  head.write("glTF", 0);
  head.writeUInt32LE(2, 4);
  head.writeUInt32LE(head.length + json.length, 8);
  head.writeUInt32LE(json.length, 12);
  head.write("JSON", 16);
  const model = await (await request.post(`${API}/uploads`, { headers, multipart: {
    file: { name: `${name}.glb`, mimeType: "model/gltf-binary", buffer: Buffer.concat([head, json]) } } })).json();
  const scene = await (await request.post(`${API}/projects`, { headers, data: { kind: "jutsu3d", title: name, document: {
    objects: [{ id: "cam", kind: "camera", name: "Camera", transform: { position: [0, 1.6, 5] } },
              { id: "courier", kind: "model", name: "Courier", asset_id: model.id }],
    active_camera_id: "cam" } } })).json();
  return { scene, modelId: model.id as string };
}

test("3D blocking: a new scene is edited, saved, rendered and made real from its angles", async ({ page }) => {
  test.setTimeout(150_000);
  await page.goto("/jutsu3d");
  await page.getByRole("button", { name: "New scene" }).click();
  await page.getByRole("dialog").getByRole("textbox").fill(`e2e rooftop ${Date.now()}`);
  await page.getByRole("dialog").getByRole("button", { name: /Create|Start/ }).click();
  await expect(page).toHaveURL(/\/jutsu3d\/[0-9a-f-]{36}$/);

  // the starter scene: a camera, a figure and the sun
  const outliner = page.getByRole("region", { name: "Outliner" });
  await expect(outliner.getByRole("button", { name: /^Camera/ })).toBeVisible();
  await expect(outliner.getByRole("button", { name: /^Figure/ })).toBeVisible();
  await page.getByRole("button", { name: "+ Box" }).click();
  await expect(outliner.getByRole("button", { name: /^Box/ })).toBeVisible();
  await expect(page.getByText(/Saved, version 2/)).toBeVisible({ timeout: 10_000 });

  // Make it real: the angle at the camera's key is rendered, redrawn and animated (all on the mock)
  await page.keyboard.press("Escape"); // nothing selected: the scene's own panels show
  const real = page.getByRole("region", { name: "Make it real" });
  await real.getByRole("button", { name: "Render the angles" }).click();
  await expect(real.getByRole("list", { name: "Inputs" }).locator("img")).toHaveCount(1, { timeout: 30_000 });
  await real.getByLabel("What it looks like").fill("A rain-soaked rooftop at night, a courier in a yellow jacket");
  await expect(real.getByText(/free mock run/i)).toBeVisible();
  await real.getByRole("button", { name: "Make it real" }).click();
  const made = real.getByRole("list", { name: "Made from this scene" });
  await expect(made.locator("video")).toHaveCount(1, { timeout: 90_000 });

  // Real: LTX-2.5 takes its look from the finished first frame, so that one is always redrawn
  await real.getByRole("radio", { name: "Real" }).click();
  const opening = real.getByLabel("Redraw the first frame and open on it");
  await opening.uncheck();
  await real.getByLabel("Video model").selectOption({ label: "LTX-2.5 layout to render" });
  await expect(opening).toBeChecked();
  await expect(opening).toBeDisabled();
});

test("3D blocking: a rigged model takes its place whatever is selected, also when the scene was saved elsewhere", async ({ page, request }) => {
  const { scene, modelId } = await sceneWithModel(request, `e2e courier ${Date.now()}`);
  let saved!: () => void;
  const savedElsewhere = new Promise<void>((done) => { saved = done; });
  await page.route(/\/generations\/[0-9a-f-]{36}$/, async (route) => { await savedElsewhere; await route.continue(); });

  await page.goto(`/jutsu3d/${scene.id}`);
  const courier = page.getByRole("region", { name: "Outliner" }).getByRole("button", { name: /^Courier/ });
  await courier.click();
  await page.getByRole("button", { name: "Rig it for animation" }).click();
  await page.getByRole("button", { name: /^Rig the character/ }).click();
  await expect(page.getByText("Rigging the character…")).toBeVisible();
  await page.getByRole("region", { name: "Outliner" }).getByRole("button", { name: /^Camera/ }).click();
  const elsewhere = await request.put(`${API}/projects/${scene.id}`, { headers,
    data: { version: scene.version, document: { ...scene.document, settings: { ...scene.document.settings, ambient: 1 } } } });
  expect(elsewhere.ok()).toBeTruthy();
  saved();

  await expect(page.getByText(/^This scene was saved somewhere else/)).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText("Saved, version 3")).toBeVisible({ timeout: 15_000 });
  const { document } = await (await request.get(`${API}/projects/${scene.id}`)).json();
  expect(document.objects[1].asset_id).not.toBe(modelId);
  expect(document.settings.ambient).toBe(1); // what the other tab saved stays
});

test("3D blocking: a render waits for a model that's still loading", async ({ page, request }) => {
  const { scene } = await sceneWithModel(request, `e2e slow ${Date.now()}`);
  let load!: () => void;
  const loaded = new Promise<void>((done) => { load = done; });
  await page.route("**/*.glb", async (route) => { await loaded; await route.continue(); });
  const renders: string[] = [];
  page.on("request", (r) => { if (r.method() === "POST" && r.url().endsWith("/renders")) renders.push(r.url()); });

  await page.goto(`/jutsu3d/${scene.id}`);
  await page.getByRole("radio", { name: "Stills at camera keys" }).click();
  await page.getByRole("button", { name: "Render", exact: true }).click();
  await page.waitForTimeout(2_000);
  expect(renders).toEqual([]);
  load();
  await expect(page.getByText(/^Rendered 2 passes/)).toBeVisible({ timeout: 30_000 });
  expect(renders).toHaveLength(1);
});
