import { expect, type Page, test } from "@playwright/test";

const API = "http://127.0.0.1:8400";
const PROPS = ["x", "y", "z", "f_dc_0", "f_dc_1", "f_dc_2", "opacity", "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3"];

/** A tiny Gaussian-splat world: a row of dots in front of the viewer, in the common 3DGS PLY layout. */
function splat() {
  const dots = Array.from({ length: 200 }, (_, i) => [(i - 100) / 25, 0, 4, 1, 0, 0, 3, -2, -2, -2, 1, 0, 0, 0]);
  const header = `ply\nformat binary_little_endian 1.0\nelement vertex ${dots.length}\n`
    + PROPS.map((p) => `property float ${p}\n`).join("") + "end_header\n";
  return Buffer.concat([Buffer.from(header), Buffer.from(new Float32Array(dots.flat()).buffer)]);
}

/** How many of a still's pixels are red, like the dots: a depth pass is grey all over. */
async function redPixels(page: Page, pass: string) {
  const still = page.getByRole("listitem").filter({ has: page.getByRole("link", { name: new RegExp(`^${pass}`) }) }).locator("img");
  const src = await still.getAttribute("src", { timeout: 30_000 });
  return page.evaluate(async (url) => {
    const bmp = await createImageBitmap(await (await fetch(url!, { credentials: "include" })).blob());
    const ctx = new OffscreenCanvas(bmp.width, bmp.height).getContext("2d")!;
    ctx.drawImage(bmp, 0, 0);
    const { data } = ctx.getImageData(0, 0, bmp.width, bmp.height);
    let red = 0;
    for (let i = 0; i < data.length; i += 4) if (data[i] - Math.max(data[i + 1], data[i + 2]) > 40) red++;
    return red;
  }, src);
}

test("Worlds: a panorama is made, looked around in and saved as a location", async ({ page }) => {
  test.setTimeout(120_000);
  const place = `e2e harbour ${Date.now()}`;
  await page.goto("/worlds");
  await page.getByRole("combobox", { name: "Model" }).selectOption("iris360-pro");
  await page.getByLabel("Describe it").fill(`${place}, fishing boats at the quay, a lighthouse`);
  await page.getByRole("radio", { name: "2048" }).click();
  await expect(page.getByText(/^Free mock run; live it would cost about \$0\.060?$/)).toBeVisible();
  await page.getByRole("button", { name: "Make the place" }).click();

  await expect(page.getByRole("heading", { level: 1, name: new RegExp(place) })).toBeVisible({ timeout: 90_000 });
  await expect(page.getByRole("region", { name: "Panoramas" }).getByRole("button", { name: new RegExp(place) }))
    .toBeVisible();

  await page.getByRole("button", { name: "Grab this view" }).click();
  await expect(page.getByRole("list", { name: "Grabbed views" }).getByRole("img")).toHaveCount(1, { timeout: 15_000 });

  await page.getByRole("button", { name: "Save as a location" }).click();
  const dialog = page.getByRole("dialog", { name: "Save as a location" });
  await expect(dialog.getByLabel("Name")).toHaveValue(place);
  await dialog.getByRole("button", { name: "Save location" }).click();
  await expect(page.getByText(/Mention it as @/)).toBeVisible();
});

test("3D files that can't be loaded say so instead of taking the page down", async ({ page, request }) => {
  const name = `e2e lost ${Date.now()}`;
  const headers = { origin: "http://localhost:3000" };
  const upload = async (file: string, buffer: Buffer) => (await (await request.post(`${API}/uploads`, { headers,
    multipart: { file: { name: file, mimeType: "application/octet-stream", buffer } } })).json()).id as string;
  const model = await upload(`${name}.glb`, Buffer.from("glTF, and nothing after it"));
  const world = await upload(`${name}.ply`, splat());
  const scene = await (await request.post(`${API}/projects`, { headers, data: { kind: "jutsu3d", title: name, document: {
    objects: [{ kind: "model", name: "Old lamp", asset_id: model }, { kind: "world", name: "Old yard", asset_id: world }] } } })).json();
  await page.route("**/*.ply", (route) => route.fulfill({ status: 404 }));

  await page.goto(`/jutsu3d/${scene.id}`);
  await expect(page.getByText(/^Old lamp couldn't be loaded/)).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(/^Old yard couldn't be loaded/)).toBeVisible({ timeout: 15_000 });
  const outliner = page.getByRole("region", { name: "Outliner" });
  await outliner.getByRole("button", { name: /^Old lamp/ }).click(); // no paid rigging for a file that can't be read
  await expect(page.getByText(/^Its file couldn’t be read/)).toBeVisible({ timeout: 15_000 });
  await outliner.getByRole("button", { name: /^Old yard/ }).click();
  await page.getByLabel("Name", { exact: true }).pressSequentially(" by the sea"); // said once, not at every letter
  await expect(page.getByText(/^Old yard.* couldn't be loaded/)).toHaveCount(1);

  await page.goto("/worlds");
  await page.getByRole("region", { name: "Worlds" }).getByRole("button", { name: new RegExp(name) }).click();
  await expect(page.getByText(/^This world’s file couldn’t be loaded/)).toBeVisible({ timeout: 15_000 });
});

test("3D blocking: a render gives up on a world whose download stalls", async ({ page, request }) => {
  const name = `e2e stalled ${Date.now()}`;
  const headers = { origin: "http://localhost:3000" };
  const world = await (await request.post(`${API}/uploads`, { headers,
    multipart: { file: { name: `${name}.ply`, mimeType: "application/octet-stream", buffer: splat() } } })).json();
  const scene = await (await request.post(`${API}/projects`, { headers, data: { kind: "jutsu3d", title: name, document: {
    objects: [{ id: "cam", kind: "camera", name: "Camera" }, { kind: "world", name: "Old yard", asset_id: world.id }],
    active_camera_id: "cam" } } })).json();
  await page.clock.install();
  const asked = page.waitForRequest("**/*.ply");
  await page.route("**/*.ply", () => {}); // never answered
  await page.goto(`/jutsu3d/${scene.id}`);
  await asked;
  const render = page.getByRole("button", { name: "Render", exact: true });
  await render.click();
  await expect(render).toBeHidden(); // it shows how far it is instead
  await page.clock.fastForward(61_000);
  await expect(page.getByText("Some of the scene is still loading. Try again in a moment.")).toBeVisible();
  await expect(render).toBeEnabled();
});

test("Worlds: an uploaded splat world opens and is filmed in 3D blocking", async ({ page, request }) => {
  const place = `e2e yard ${Date.now()}`;
  const up = await request.post(`${API}/uploads`, { headers: { origin: "http://localhost:3000" },
    multipart: { file: { name: `${place}.ply`, mimeType: "application/octet-stream", buffer: splat() } } });
  expect(up.ok(), await up.text()).toBeTruthy();

  await page.goto("/worlds");
  await page.getByRole("region", { name: "Worlds" }).getByRole("button", { name: new RegExp(place) }).click();
  await page.getByRole("button", { name: "Film it in 3D blocking" }).click();
  await expect(page).toHaveURL(/\/jutsu3d\/[0-9a-f-]{36}$/, { timeout: 15_000 });
  await expect(page.getByRole("region", { name: "Outliner" }).getByRole("button", { name: new RegExp(`^${place}`) }))
    .toBeVisible();

  // the picture shows the world's dots; its depth pass leaves them out, as splats have no surface
  await page.getByRole("radio", { name: "Stills at camera keys" }).click();
  await page.getByRole("button", { name: "Render", exact: true }).click();
  expect(await redPixels(page, "Picture")).toBeGreaterThan(50);
  expect(await redPixels(page, "Depth")).toBe(0);
});
