import { readFileSync } from "node:fs";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";

/** Claude's plan is on the storyboard and saved: the film's version then (a slow plan finds the script saved already). */
async function planSaved(page: Page) {
  await expect(page.getByRole("button", { name: /A kite lifts off the beach\./ })).toBeVisible();
  const status = page.getByText(/^Saved, version/);
  await expect(status).toBeVisible();
  return Number((await status.textContent())!.replace(/\D/g, ""));
}

test("Cinema: script, Claude's shot plan, film every shot, pick takes, export the cut", async ({ page }) => {
  test.setTimeout(180_000);
  await page.goto("/cinema");
  await page.getByRole("button", { name: "New film" }).click();
  await page.getByLabel("Title").fill(`e2e film ${Date.now()}`);
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page).toHaveURL(/\/cinema\/[0-9a-f-]+$/);

  await page.getByRole("radio", { name: "Script" }).click();
  await page.getByLabel("Script").fill("A kite lifts off the beach. It climbs into the wind.");
  await page.getByRole("button", { name: "Plan shots with Claude" }).click();
  await page.getByRole("button", { name: "Use this plan" }).click();

  await planSaved(page);
  await page.getByRole("button", { name: /^Film 2 unfilmed shots/ }).click();

  for (const action of ["A kite lifts off the beach.", "It climbs into the wind."]) {
    await page.getByRole("button", { name: new RegExp(action.replace(".", "\\.")) }).click();
    await page.getByRole("button", { name: "Use this take" }).first().click({ timeout: 90_000 });
    await expect(page.getByRole("button", { name: "In the cut" })).toBeVisible();
  }

  await expect(page.getByRole("button", { name: /^Film 0 unfilmed shots/ })).toBeVisible();  // both picked
  await page.getByRole("radio", { name: "Cut" }).first().click();
  // fade into the second shot, open on a title card, then export: the film is as long as the preview
  await page.getByLabel("Timeline").getByRole("button", { name: /^02 / }).click();
  await page.getByRole("region", { name: "Selected item" }).getByRole("radio", { name: "Fade" }).click();
  await page.getByRole("button", { name: "Title card" }).click();
  await page.getByLabel("Title", { exact: true }).fill("The Kite");
  await expect(page.getByLabel("Timeline").getByRole("button", { name: /The Kite/ })).toBeVisible();
  const length = (await page.getByLabel("Film length").textContent())!;
  await page.getByRole("button", { name: "Export the film" }).click();
  await expect(page.getByText(`Exported, ${length}.`)).toBeVisible({ timeout: 60_000 });
  await page.reload(); // still there on another visit
  await page.getByRole("radio", { name: "Cut" }).first().click();
  await expect(page.getByText(`Exported, ${length}.`)).toBeVisible();
});

test("Cinema: a cut with a transition, words, matched colours and subtitles", async ({ page, request }) => {
  test.setTimeout(180_000);
  const headers = { origin: "http://localhost:3000" };
  const clip = async (name: string) => (await (await request.post(`${API}/uploads`, { headers, multipart: { file: {
    name, mimeType: "video/mp4", buffer: readFileSync(path.resolve(__dirname, "../../../fixtures/videos", name)) } } })).json()).id;
  const shots = [{ id: "sone", action: "A figure on the pier", take_asset_id: await clip("person_3s.mp4") },
                 { id: "stwo", action: "The lamp comes on", take_asset_id: await clip("clip_3s.mp4") }];
  const line = await (await request.post(`${API}/generations`, { headers, data: { model_id: "eleven-v4", mode: "tts",
    prompt: "Who goes there?" } })).json();
  let voice = line;
  await expect.poll(async () => { voice = await (await request.get(`${API}/generations/${line.id}`)).json(); return voice.status; },
                    { timeout: 60_000 }).toBe("succeeded");
  const film = await (await request.post(`${API}/projects`, { headers, data: { kind: "cinema", title: `e2e cut ${Date.now()}`,
    document: { scenes: [{ id: "cone", heading: "EXT. HARBOUR", shots }],
                cut: { audio: [{ id: "avoice", track: "dialogue", asset_id: voice.assets[0].id, start: 0 }] } } } })).json();
  await page.goto(`/cinema/${film.id}`);
  await page.getByRole("radio", { name: "Cut", exact: true }).click();
  await page.getByRole("button", { name: "Text over the picture" }).click(); // at the start, on the first shot
  const words = page.getByRole("region", { name: "Selected text" });
  await words.getByLabel("Words").fill("The harbour");
  await words.getByRole("radio", { name: "Top right" }).click();
  await words.getByRole("radio", { name: "Large" }).click();
  await expect(words.getByLabel("Moves with shot 01")).toBeChecked();
  await page.getByRole("radio", { name: "On the picture" }).click();
  for (const shown of ["The harbour", "Who goes there?"]) { // on the preview, as the export will have them
    await expect(page.locator("[data-remotion-canvas], .__remotion-player").getByText(shown)).toBeVisible();
  }

  const timeline = page.getByLabel("Timeline");
  const plain = (await page.getByLabel("Film length").textContent())!;
  await timeline.getByRole("button", { name: /^02 / }).click();
  const shot = page.getByRole("region", { name: "Selected item" });
  await shot.getByRole("radio", { name: "Slide" }).click();
  await expect(page.getByLabel("Film length")).not.toHaveText(plain); // they overlap while one slides over the other
  await shot.getByText("Colour", { exact: true }).click();
  await shot.getByLabel("Match to another shot").selectOption({ label: "Shot 01: A figure on the pier" });
  await expect(shot.getByText("Colour (changed)")).toBeVisible();

  const length = (await page.getByLabel("Film length").textContent())!;
  await page.getByRole("button", { name: "Export the film" }).click();
  await expect(page.getByText(`Exported, ${length}.`)).toBeVisible({ timeout: 60_000 });
  await page.getByRole("link", { name: "Open the export" }).click();
  await expect(page.getByRole("link", { name: "Clean version" })).toBeVisible();
  const captions = await page.getByRole("link", { name: "Captions file" }).getAttribute("href");
  expect(await (await request.get(captions!)).text()).toContain("Who goes there?");
});

test("Cinema: light and feeling on a shot, a scene in one take, then continue a take", async ({ page }) => {
  test.setTimeout(180_000);
  await page.goto("/cinema");
  await page.getByRole("button", { name: "New film" }).click();
  await page.getByLabel("Title").fill(`e2e one take ${Date.now()}`);
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page).toHaveURL(/\/cinema\/[0-9a-f-]+$/);

  await page.getByRole("radio", { name: "Script" }).click();
  await page.getByLabel("Script").fill("A kite lifts off the beach. It climbs into the wind.");
  await page.getByRole("button", { name: "Plan shots with Claude" }).click();
  await page.getByRole("button", { name: "Use this plan" }).click();
  await planSaved(page);

  // the director's lighting console and emotion wheel on the first shot
  await page.getByRole("button", { name: /A kite lifts off the beach\./ }).click();
  await page.getByRole("button", { name: "Lighting", exact: true }).click();
  await page.getByRole("button", { name: "Light from left" }).click();
  await expect(page.getByRole("button", { name: "Key light", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Performance", exact: true }).click();
  await page.getByRole("radio", { name: "Joy", exact: true }).click();
  await expect(page.getByText("the subject feels joy")).toBeVisible();
  await page.getByRole("button", { name: "Add a line" }).click();
  await page.getByLabel("Line 1", { exact: true }).fill("Up it goes!");
  // the plan put its character in the cast, so a new line starts as theirs; the narrator is one pick away
  await expect(page.getByLabel("Who says line 1")).toHaveValue(/^@lead(-\d+)?$/);
  await page.getByLabel("Who says line 1").selectOption("Narrator");
  await expect(page.getByLabel("Who says line 1")).toHaveValue("Narrator");

  // both shots in one multi-shot call, cut back into a take per shot
  await page.getByRole("button", { name: /^Film as one take/ }).click();
  await expect(page.getByText(/cut from a scene take/)).toBeVisible({ timeout: 90_000 });
  await page.getByRole("button", { name: "Use this take" }).first().click();
  await expect(page.getByRole("button", { name: "In the cut" })).toBeVisible();

  await page.getByLabel("What happens next").fill("It loops once and dives toward the sand");
  await page.getByRole("button", { name: "Continue the take" }).click();
  await expect(page.getByText(/continued from take 1/)).toBeVisible({ timeout: 90_000 });

  // the line again over the take in the cut, in a voice picked for it: nothing is filmed
  await page.getByRole("combobox", { name: "Voice of line 1" }).selectOption({ index: 1 });
  await page.getByRole("radio", { name: "Lines" }).click();
  await page.getByRole("button", { name: "Say the lines" }).click();
  await expect(page.getByText(/lip-synced from take 1/)).toBeVisible({ timeout: 90_000 });
});

test("Cinema storyboard: duplicate, drag to reorder, split, and what each shot costs", async ({ page }) => {
  test.setTimeout(120_000);
  await page.goto("/cinema");
  await page.getByRole("button", { name: "New film" }).click();
  await page.getByLabel("Title").fill(`e2e storyboard ${Date.now()}`);
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page).toHaveURL(/\/cinema\/[0-9a-f-]+$/);
  await page.getByRole("radio", { name: "Script" }).click();
  await page.getByLabel("Script").fill("A kite lifts off the beach. It climbs into the wind.");
  await page.getByRole("button", { name: "Plan shots with Claude" }).click();
  await page.getByRole("button", { name: "Use this plan" }).click();
  await planSaved(page);

  // each card says how long the shot is and about what filming it costs on the paid routes
  const cards = page.locator("section ol > li");
  await expect(page.getByText(/^about \$\d/).first()).toBeVisible({ timeout: 15_000 });

  await page.getByRole("button", { name: /It climbs into the wind\./ }).click();
  await page.getByRole("button", { name: "Duplicate shot" }).click();
  await expect(page.getByRole("heading", { name: "Shot 03" })).toBeVisible();
  await page.getByLabel("What happens").fill("The string snaps");
  await expect(page.getByRole("button", { name: /^Film 3 unfilmed shots/ })).toBeVisible();

  // the copy moves to the front with the keyboard, by its handle
  await page.getByRole("button", { name: "Move shot 03" }).focus();
  await page.keyboard.press("Space");
  for (const key of ["ArrowLeft", "ArrowLeft"]) {
    await page.waitForTimeout(250);
    await page.keyboard.press(key);
  }
  await page.waitForTimeout(250);
  await page.keyboard.press("Space");
  await expect(cards.first()).toContainText("The string snaps");

  // splitting a shot makes a second part that continues the first
  await page.getByRole("button", { name: /The string snaps/ }).click();
  await page.getByRole("button", { name: "Split shot" }).click();
  await page.getByRole("region", { name: "Split the shot" }).getByRole("button", { name: "Split" }).click();
  await expect(page.getByRole("heading", { name: "Shot 02" })).toBeVisible();
  await expect(page.getByRole("radio", { name: "From last" })).toHaveAttribute("aria-checked", "true");
  await expect(page.getByRole("button", { name: /^Film 4 unfilmed shots/ })).toBeVisible();

  // a deleted shot comes back where it was, after a save too, and what was written meanwhile stays
  await expect(page.getByText(/^Saved, version/)).toBeVisible();
  await page.getByRole("button", { name: "Delete shot" }).click();
  await page.getByRole("button", { name: /It climbs into the wind\./ }).click();
  await page.getByLabel("What happens").fill("It climbs into the storm.");
  await expect(page.getByText(/^Saved, version/)).toBeVisible();
  await expect(page.getByRole("button", { name: /^Film 3 unfilmed shots/ })).toBeVisible();
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.getByRole("heading", { name: "Shot 02" })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Film 4 unfilmed shots/ })).toBeVisible();
  await expect(cards.nth(1)).toContainText("The string snaps");
  await expect(cards.nth(3)).toContainText("It climbs into the storm.");
});

test("Cinema: the storyboard plays as a film before it's filmed, and lengths change while watching", async ({ page, request }) => {
  const headers = { origin: "http://localhost:3000" };
  const upload = async (name: string, mimeType: string) => (await (await request.post(`${API}/uploads`, { headers, multipart: { file: {
    name, mimeType, buffer: readFileSync(path.resolve(__dirname, "../../../fixtures", mimeType.split("/")[0] + "s", name)) } } })).json()).id;
  const shots = [{ id: "sone", action: "A figure on the pier", take_asset_id: await upload("clip_3s.mp4", "video/mp4") },
                 { id: "stwo", action: "They turn around", hero_asset_id: await upload("person.jpg", "image/jpeg"), duration: 5,
                   lines: [{ who: "Narrator", text: "Who goes there?" }] },
                 { id: "sthree", action: "The lamp comes on", duration: 5 }];
  // Cinema Studio takes 5 s, but on Veo it films 6
  const film = await (await request.post(`${API}/projects`, { headers, data: { kind: "cinema", title: `e2e play ${Date.now()}`,
    document: { settings: { model_id: "cinema-studio", model_params: { engine: "veo" } },
                scenes: [{ id: "cone", heading: "EXT. HARBOUR", shots }] } } })).json();
  await page.goto(`/cinema/${film.id}`);
  await page.getByRole("button", { name: "Play the storyboard" }).click();
  const player = page.getByRole("dialog", { name: "Storyboard" });
  const canvas = player.locator(".__remotion-player");
  await expect(player.getByText(/^0:15\.0 in 3 shots\. 2 aren’t filmed yet/)).toBeVisible();
  const shot = (n: number) => player.getByRole("button", { name: `Shot 0${n},` });
  await expect(shot(2)).toHaveAttribute("aria-current", "true", { timeout: 15_000 }); // it plays on its own
  await player.getByLabel("Length").focus();
  await expect(player.getByRole("button", { name: "Play video" })).toBeAttached(); // and stops while a shot is changed
  await shot(2).click();
  await expect(canvas.getByText("Who goes there?")).toBeVisible(); // what will be said, over the picked frame
  await shot(3).click();
  await expect(canvas.getByText("The lamp comes on")).toBeVisible(); // no frame: its description
  await expect(player.getByLabel("Length").getByRole("option")).toHaveText(["4 s", "6 s", "8 s"]);
  await player.getByLabel("Length").selectOption("8");
  await expect(player.getByText(/^0:17\.0 in 3 shots/)).toBeVisible();
  await player.getByRole("button", { name: "Edit the shot" }).click();
  await expect(player).toBeHidden();
  await expect(page.getByRole("heading", { name: "Shot 03" })).toBeVisible();
  await expect(page.getByLabel("Length", { exact: true })).toHaveValue("8");
});

test("Cinema: pick an opening and a closing frame, then film from one to the other", async ({ page }) => {
  test.setTimeout(150_000);
  await page.goto("/cinema");
  await page.getByRole("button", { name: "New film" }).click();
  await page.getByLabel("Title").fill(`e2e frames ${Date.now()}`);
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page).toHaveURL(/\/cinema\/[0-9a-f-]+$/);
  await page.getByRole("radio", { name: "Script" }).click();
  await page.getByLabel("Script").fill("A kite lifts off the beach.");
  await page.getByRole("button", { name: "Plan shots with Claude" }).click();
  await page.getByRole("button", { name: "Use this plan" }).click();
  await planSaved(page);

  await page.getByRole("button", { name: /A kite lifts off the beach\./ }).click();
  await page.getByRole("button", { name: /^Make 4( ·|$)/ }).first().click();
  await page.getByRole("button", { name: "Opening frame option", exact: true }).first().click({ timeout: 60_000 });
  const closing = page.getByRole("region", { name: "Closing frame" });
  const asked = page.waitForRequest((r) => r.method() === "POST" && r.url().endsWith("/pipelines"));
  await closing.getByRole("button", { name: /^Make 4( ·|$)/ }).click();
  expect((await asked).postDataJSON().input.shots[0].start_asset_id).toBeTruthy(); // drawn from the opening one
  await closing.getByRole("button", { name: "Closing frame option", exact: true }).first().click({ timeout: 60_000 });
  await expect(closing.getByRole("button", { name: "Closing frame option", exact: true })).toHaveCount(4);
  await expect(page.getByText("Ends on the picked closing frame.")).toBeVisible();

  await page.getByRole("button", { name: /^Film \d( ·|$)/ }).click();
  await expect(page.getByRole("button", { name: "Use this take" }).first()).toBeVisible({ timeout: 90_000 });
});

test("Cinema: lengths follow the film's model, scenes move and come back, and what renders can be stopped", async ({ page, request }) => {
  const headers = { origin: "http://localhost:3000" };
  const film = await (await request.post(`${API}/projects`, { headers, data: { kind: "cinema", title: `e2e lengths ${Date.now()}`,
    document: { settings: { model_id: "veo-3.1", takes_per_shot: 1 }, scenes: [
      { id: "cone", heading: "EXT. PIER", shots: [{ id: "sone", action: "A pier at dawn [[mock:slow]]", duration: 5 }] },
      { id: "ctwo", heading: "INT. BOAT", shots: [{ id: "stwo", action: "Ropes on a deck [[mock:slow]]", duration: 30 }] }] } } })).json();
  await page.goto(`/cinema/${film.id}`);

  // Veo makes 4, 6 and 8 s: a 5 s shot is filmed at 6
  const pier = page.getByRole("button", { name: /A pier at dawn/ });
  await expect(pier).toContainText("6 s");
  await pier.click();
  await expect(page.getByLabel("Length")).toHaveValue("6");
  await expect(page.getByText("Veo 3.1 doesn’t make 5 s")).toBeVisible();
  // what that can't settle says which shot it is, where the shots are filmed from
  await page.getByRole("button", { name: "Film settings", exact: true }).click();
  await page.getByRole("radio", { name: "1080p" }).click();
  await expect(page.getByRole("status").filter({ hasText: "“Shot 1”: Veo 3.1 renders 1080p and 4K only at 8 seconds." })).toBeVisible();
  await page.getByRole("radio", { name: "720p" }).click();
  await expect(page.getByText(/“Shot 1”/)).toHaveCount(0);

  const headings = page.getByLabel("Scene heading");
  await page.getByRole("button", { name: "Move the scene later" }).first().click();
  await expect(headings.first()).toHaveValue("INT. BOAT");
  await page.getByRole("button", { name: "Delete the scene" }).first().click();
  await expect(headings).toHaveCount(1);
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(headings.first()).toHaveValue("INT. BOAT");
  await expect(headings).toHaveCount(2);

  // the 30 s of another model are 8 s here, and split as such
  await page.getByRole("button", { name: /Ropes on a deck/ }).click();
  await page.getByRole("button", { name: "Split shot" }).click();
  const split = page.getByRole("region", { name: "Split the shot" });
  await expect(split.getByLabel("Lengths")).toHaveValue("4");
  await split.getByRole("button", { name: "Split" }).click();
  await expect(page.getByLabel("Length")).toHaveValue("4"); // the second part's
  await expect(page.getByText(/^Saved, version/)).toBeVisible();
  const saved = await (await request.get(`${API}/projects/${film.id}`)).json();
  expect(saved.document.scenes[0].shots.map((s: { duration: number }) => s.duration)).toEqual([4, 4]);

  await page.getByRole("button", { name: /^Film 3 unfilmed shots/ }).click();
  await page.getByRole("button", { name: /^Rendering 1$/ }).click();
  const running = page.getByRole("dialog", { name: "In progress" });
  await running.getByRole("button", { name: /^Cancel / }).click();
  await expect(running.getByText("Nothing is rendering.")).toBeVisible();
});

test("Cinema: change one moment of a take, have it follow a changed frame, and add sound", async ({ page, request }) => {
  test.setTimeout(180_000);
  const headers = { origin: "http://localhost:3000" };
  const film = await (await request.post(`${API}/projects`, { headers, data: { kind: "cinema", title: `e2e edits ${Date.now()}`,
    document: { settings: { model_id: "kling-4.0" }, scenes: [{ id: "cone", heading: "EXT. YARD", shots: [
      { id: "sone", action: "Rain on a tin roof", duration: 6 }] }] } } })).json();
  await request.post(`${API}/pipelines`, { headers, data: { recipe: "cinema_takes", input: { project_id: film.id,
    model_id: "kling-4.0", takes: 1, shots: [{ key: "sone", prompt: "Rain on a tin roof", duration: 6 }] } } });
  await page.goto(`/cinema/${film.id}`);
  await page.getByRole("button", { name: /Rain on a tin roof/ }).click();
  await page.getByRole("button", { name: "Use this take" }).click({ timeout: 90_000 });

  await page.getByRole("radio", { name: "Edit", exact: true }).click();
  await page.getByLabel("What to change").fill("The rain turns to snow");
  await page.getByLabel("Edit with").selectOption("kling-4.0");
  await page.getByRole("switch", { name: "Only one moment" }).click();
  await page.getByLabel("From", { exact: true }).fill("2");
  await expect(page.getByLabel("To", { exact: true })).toHaveValue("5"); // Kling edits 3 s or more
  await page.getByRole("button", { name: /^Edit the take/ }).click();
  await expect(page.getByText(/one moment changed in take 1/)).toBeVisible({ timeout: 90_000 });

  // the frame is drawn and shown in the film before the take that follows it is paid for
  await page.getByRole("switch", { name: "Only one moment" }).click();
  await page.getByRole("switch", { name: "Change one frame first" }).click();
  await page.getByLabel("The frame at").fill("3");
  await page.getByLabel("What to change").fill("The roof is bright red");
  await page.getByRole("button", { name: /^Edit the take/ }).click();
  await page.getByRole("button", { name: /^Waiting for you/ }).click({ timeout: 90_000 });
  const underway = page.getByRole("dialog", { name: "In progress" });
  await expect(underway.getByText(/^1 picture\. Going on makes/)).toBeVisible();
  await underway.getByRole("button", { name: /^Change the take/ }).click();
  await expect(underway.getByText("Nothing is rendering.")).toBeVisible({ timeout: 90_000 });
  await page.keyboard.press("Escape");
  await expect(page.getByText(/edited from take 1/)).toBeVisible();

  await page.getByRole("radio", { name: "Sound", exact: true }).click();
  await expect(page.getByText("Keeps the speech the take already has.")).toBeVisible();
  await page.getByRole("button", { name: /^Add sound/ }).click();
  await expect(page.getByText(/sound added to take 1/)).toBeVisible({ timeout: 90_000 });
});

test("Cinema: drafts in the cut are finished as the same clips, once", async ({ page, request }) => {
  test.setTimeout(180_000);
  const headers = { origin: "http://localhost:3000" };
  const shots = ["Rain on a tin roof", "A gutter overflows"].map((action, i) => ({ id: `s${i}aa`, action, duration: 4 }));
  const film = await (await request.post(`${API}/projects`, { headers, data: { kind: "cinema", title: `e2e drafts ${Date.now()}`,
    document: { settings: { model_id: "kling-4.5", resolution: "480p" }, scenes: [{ id: "cone", heading: "EXT. YARD", shots }] } } })).json();
  await request.post(`${API}/pipelines`, { headers, data: { recipe: "cinema_takes", input: { project_id: film.id, model_id: "kling-4.5",
    takes: 1, params: { resolution: "480p" }, shots: shots.map((s) => ({ key: s.id, prompt: s.action, duration: s.duration })) } } });
  await page.goto(`/cinema/${film.id}`);
  await expect(page.getByRole("radio", { name: "Draft (480p)" })).toBeChecked();
  for (const s of shots) {
    await page.getByRole("button", { name: new RegExp(s.action) }).click();
    await page.getByRole("button", { name: "Use this take" }).click({ timeout: 90_000 });
    await expect(page.getByText("The take in the cut is a draft.")).toBeVisible();
  }

  await page.getByRole("radio", { name: "Cut", exact: true }).click();
  await page.getByRole("button", { name: /^Finish 2 drafts · \$/ }).click();
  await page.getByRole("button", { name: "Use 2 finished takes" }).click({ timeout: 90_000 });
  await expect(page.getByRole("region", { name: "Drafts" })).toBeHidden();
  await page.getByRole("radio", { name: "Storyboard", exact: true }).click();
  await page.getByRole("button", { name: /Rain on a tin roof/ }).click();
  await expect(page.getByText("Take 2, finished from take 1", { exact: true })).toBeVisible();
  await expect(page.getByText("Take 1, draft", { exact: true })).toBeVisible();
});

test("a draft made in Create video is finished from its card, once", async ({ page, request }) => {
  const prompt = `e2e draft ${Date.now()}`;
  await request.post(`${API}/generations`, { headers: { origin: "http://localhost:3000" }, data: {
    model_id: "kling-4.5", mode: "t2v", prompt, params: { duration: 3, resolution: "480p" } } });
  await page.goto("/create/video");
  const cards = page.getByRole("article").filter({ hasText: prompt });
  await cards.getByRole("button", { name: /^Finish the draft/ }).click({ timeout: 60_000 });
  await expect(cards).toHaveCount(2);
  await expect(cards.getByText("that draft is finished already: the clip is in your library")).toBeVisible({ timeout: 60_000 });
  await expect(cards.getByRole("button", { name: /^Finish the draft/ })).toHaveCount(0);
  await expect(cards.getByRole("button", { name: /^Generate another take/ })).toHaveCount(1); // of the draft
});

test("Cinema: the AI Director proposes changes as a diff, applied only when asked", async ({ page }) => {
  await page.goto("/cinema");
  await page.getByRole("button", { name: "New film" }).click();
  await page.getByLabel("Title").fill(`e2e director ${Date.now()}`);
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page).toHaveURL(/\/cinema\/[0-9a-f-]+$/);
  await page.getByRole("radio", { name: "Script" }).click();
  await page.getByLabel("Script").fill("A kite lifts off the beach. It climbs into the wind. The string snaps.");
  await page.getByRole("button", { name: "Plan shots with Claude" }).click();
  await page.getByRole("button", { name: "Use this plan" }).click();
  const planned = await planSaved(page);

  await page.getByRole("button", { name: "Director" }).click();
  const director = page.getByRole("complementary", { name: "AI Director" });
  await director.getByLabel("Message the director").fill("Remove shot 2");
  await director.getByLabel("Message the director").press("Enter");
  const changes = director.getByRole("list", { name: "Proposed changes" });
  await expect(changes).toContainText("Removed");
  await expect(changes).toContainText("Shot 2");
  const second = page.getByRole("button", { name: /It climbs into the wind\./ });
  await expect(second).toBeVisible();  // not yet

  await director.getByRole("button", { name: "Apply changes" }).click();
  await expect(director.getByText("Applied")).toBeVisible();
  await expect(page.getByText(`Saved, version ${planned + 1}`)).toBeVisible();
  await expect(second).toHaveCount(0);

  // the conversation carries on, and a discarded answer changes nothing
  await director.getByLabel("Message the director").fill("Make shot 1 tighter");
  await director.getByRole("button", { name: "Send" }).click();
  await expect(director.getByText(/Shot 1 is now a close-up/)).toBeVisible();
  await director.getByRole("button", { name: "Discard" }).click();
  await expect(director.getByText("Discarded")).toBeVisible();
  await expect(page.getByText(`Saved, version ${planned + 1}`)).toBeVisible();
});

test("Cinema: a plan stays until the saved film holds it, and its characters are saved and drawn once", async ({ page, request }) => {
  const headers = { origin: "http://localhost:3000" };
  const film = await (await request.post(`${API}/projects`, { headers, data: { kind: "cinema", title: `e2e plan ${Date.now()}`,
    document: { script: "A kite lifts off the beach. It climbs into the wind." } } })).json();
  const sent: string[] = [];
  page.on("request", (r) => {
    if (r.method() !== "POST") return;
    if (r.url().endsWith("/cast")) sent.push("characters");
    if (r.url().endsWith("/pipelines") && r.postDataJSON().recipe === "cinema_cast") sent.push("portraits");
  });
  await page.goto(`/cinema/${film.id}`);
  await page.getByRole("radio", { name: "Script" }).click();
  await page.getByRole("button", { name: "Plan shots with Claude" }).click();
  const use = page.getByRole("button", { name: "Use this plan" });
  await expect(use).toBeVisible();
  const elsewhere = await request.put(`${API}/projects/${film.id}`, { headers,
    data: { version: film.version, document: { ...film.document, logline: "Saved in another tab" } } });
  expect(elsewhere.ok()).toBeTruthy();

  await use.click(); // this tab's save comes too late, so the film is read again without the plan
  await expect(page.getByText(/^This film was saved somewhere else/)).toBeVisible();
  await page.getByRole("radio", { name: "Script" }).click();
  await expect(page.getByLabel("Logline")).toHaveValue("Saved in another tab");
  await use.click();
  await expect(page.getByText("Saved, version 3")).toBeVisible();
  await expect.poll(() => sent).toEqual(["characters", "portraits"]);
  await page.getByRole("radio", { name: "Script" }).click();
  await expect(use).toHaveCount(0);
});
