import { expect, test } from "@playwright/test";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";

test("Faceless: a channel saved with a voice since retired shows the one that speaks now", async ({ page, request }) => {
  const name = `Old voice ${Date.now()}`;
  const channel = await (await request.post(`${API}/faceless/channels`, { data: {
    name, theme: "history", style: "poster-vector", defaults: { voice: { voice_id: "JBFqnCBsd6RMkjVDRZzb" } } } })).json();
  await page.goto("/faceless");
  await expect(page.getByLabel("Narrator")).toHaveValue("6WwXjDDEMyNmFG95zycZ"); // storytelling's own
  await page.getByLabel("Narrator").selectOption("BNgbHR0DNeZixGQVzloa");
  await page.getByLabel("Channel", { exact: true }).selectOption({ label: name });
  await expect(page.getByLabel("Narrator")).toHaveValue("6WwXjDDEMyNmFG95zycZ");
  await request.delete(`${API}/faceless/channels/${channel.id}`);
});

test("Faceless: suggested topic, edited script, approval, finished captioned episode", async ({ page, request }) => {
  test.setTimeout(180_000);
  const series = `Lamps ${Date.now()}`;
  const channel = await (await request.post(`${API}/faceless/channels`, { data: {
    name: series, theme: "storytelling", style: "poster-vector", notes: "Sober." } })).json();
  await page.addInitScript(() => Object.assign(navigator, { // a phone, which hands files to its apps
    canShare: () => true,
    share: async (d: ShareData) => { document.title = `Shared ${d.files![0].name}, ${d.files![0].type}`; } }));
  await page.goto("/faceless");
  await page.getByLabel("Channel", { exact: true }).selectOption({ label: series });
  await expect(page.getByLabel("Notes for the writer")).toHaveValue("Sober.");
  await page.getByLabel("Notes for the writer").fill("Sober and short.");

  await page.getByRole("button", { name: "Suggest" }).click();
  await page.getByRole("button", { name: /^The keeper of the last lighthouse/ }).click();
  await expect(page.getByLabel("Topic")).toHaveValue("The keeper of the last lighthouse");

  const label = page.getByRole("switch", { name: "AI label" });
  await page.getByRole("radio", { name: "Wildlife documentary" }).click();
  await expect(label).toBeChecked(); // it could pass for real footage
  await page.getByRole("radio", { name: "Poster vector" }).click();
  await expect(label).not.toBeChecked();
  await page.getByRole("switch", { name: "Thumbnail" }).click();
  await page.getByRole("switch", { name: "Music" }).click();
  const links = page.getByRole("textbox", { name: "Links to write it from" });
  await links.fill("example.net/lamps");
  await expect(page.getByText("Not the link of a public web page: example.net/lamps")).toBeVisible();
  await expect(page.getByRole("button", { name: "Make the episode" })).toBeDisabled();
  await links.fill("https://example.net/lamps");
  await page.getByRole("switch", { name: "Research it on the web first" }).click();
  await expect(page.getByText(/Made with .*\(research, script and plan;/)).toBeVisible();
  await expect(page.getByText(/free on mock routes/)).toBeVisible();
  await page.getByRole("button", { name: "Make the episode" }).click();

  await expect(page).toHaveURL(/\/runs\//);
  const script = page.getByLabel("Script");
  await expect(script).toBeVisible();
  const read = page.getByRole("listitem").filter({ hasText: "What it’s written from: 3 sources" });
  await expect(read.getByRole("link", { name: "A page on example.net" })).toHaveAttribute("href", "https://example.net/lamps");
  await expect(read.getByText("- The record is incomplete. [3]")).toBeVisible(); // to check the script against
  await script.fill("The keeper climbed the stairs. She lit the lamp one last time. Then the ships came home. "
    + "Nobody in the harbour ever saw who put it out again. In the morning the stairs were dry.");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByRole("button", { name: "Save changes" })).toBeHidden();
  await page.getByRole("button", { name: "Use this script" }).click();

  await expect(page.getByText(/^Done, /)).toBeVisible({ timeout: 150_000 });
  await expect(page.getByText(/^\d+ blocks/)).toBeVisible();
  await expect(page.locator("main video").first()).toBeVisible();
  await expect(page.getByText("Burn in captions")).toBeVisible();

  // saved under its own name, handed to another app, and posted with Claude's texts
  const saved = page.waitForEvent("download");
  await page.getByRole("link", { name: "Captions file" }).click();
  expect((await saved).suggestedFilename()).toMatch(/^\S.* \(captions file\)\.srt$/);
  await page.getByRole("button", { name: "Share" }).click();
  await page.getByRole("button", { name: "Ready: share it" }).click();
  await expect(page).toHaveTitle(/^Shared \S.*\.mp4, video\/mp4$/);
  const post = page.getByRole("region", { name: "Post it" });
  await expect(post.getByRole("button", { name: /^Copy #?\S/ })).toHaveCount(5); // three titles, a description, a caption
  await expect(post.getByText(/Sources:\nA page on example\.net: https:\/\/example\.net\/lamps/)).toBeVisible();
  await page.getByRole("button", { name: "Post to YouTube" }).click();
  const youtube = page.getByRole("dialog", { name: "Post to YouTube" });
  await expect(youtube.getByLabel("Description")).toHaveValue(/Sources:\nA page on example\.net: [\s\S]*\n\n#\w+ #/);
  await expect(youtube.getByLabel("Tags, with commas between them")).toHaveValue(/^\w+, \w+/);
  await youtube.getByRole("button", { name: /^Or: .*the whole story/ }).click(); // another of its titles
  await expect(youtube.getByLabel("Title")).toHaveValue(/: the whole story$/);
  await youtube.getByRole("radiogroup", { name: "Is it made for kids?" }).getByRole("radio", { name: "No" }).click();
  await youtube.getByRole("button", { name: "Post it" }).click();

  // then where its viewers leave, and what the series learns from that
  const viewers = page.getByRole("region", { name: "Where viewers leave" });
  await expect(viewers.getByText(/^\d+% of the views are still on after the first shot\./)).toBeVisible();
  const chart = viewers.getByRole("img", { name: /^The share of the views still watching/ });
  await chart.hover();
  await expect(viewers.getByText(/^\d+% still watching at 0:\d\d$/)).toBeVisible();
  await viewers.getByText("Shot by shot").click();
  await expect(viewers.getByRole("row").filter({ hasText: "The keeper climbed the stairs." })).toHaveCount(1);
  await viewers.getByRole("button", { name: "What can the next episode learn?" }).click();
  await viewers.getByLabel(`A lesson for ${series}`).fill("Start with the storm.");
  await page.reload(); // it was paid for: leaving the page doesn't lose it
  await expect(viewers.getByLabel(`A lesson for ${series}`)).toHaveValue("Start with the storm.");
  await viewers.getByRole("button", { name: "Keep it for its next episodes" }).click();
  await expect(viewers.getByRole("status")).toContainText(`It’s in ${series}’s notes now`);
  await post.getByRole("button", { name: "Write Posting texts again" }).click();
  await page.getByRole("dialog").getByRole("button", { name: /^Write again · \$/ }).click();
  await expect(page.getByRole("dialog")).toBeHidden();
  await expect(page.getByText(/^Done, /)).toBeVisible();
  await expect(post).toBeVisible();

  await page.goto("/faceless"); // what was typed over the channel's notes there learned it too
  await expect(page.getByLabel("Notes for the writer")).toHaveValue("Sober and short.\nStart with the storm.");
  const learned = await (await request.get(`${API}/faceless/channels/${channel.id}`)).json();
  expect(learned.notes).toBe("Sober.\nStart with the storm.");

  // a lesson that's kept while another channel is being set up stays out of that one's notes
  const other = await (await request.post(`${API}/faceless/channels`, { data: {
    name: `${series} other`, theme: "storytelling", style: "poster-vector", notes: "" } })).json();
  await page.goBack(); // which asks the API again: the browser's own copies don't know the other channel
  await viewers.getByRole("button", { name: "What can the next episode learn?" }).click();
  await viewers.getByLabel(`A lesson for ${series}`).fill("End on the light.");
  let go = () => {};
  const held = new Promise<void>((done) => { go = done; });
  await page.route(`${API}/faceless/channels/${channel.id}`, async (route) => {
    if (route.request().method() === "PATCH") await held;
    await route.continue();
  });
  const saving = page.waitForRequest((r) => r.method() === "PATCH");
  await viewers.getByRole("button", { name: "Keep it for its next episodes" }).click();
  await saving;
  await page.getByRole("link", { name: "Faceless studio" }).click();
  await page.getByLabel("Channel", { exact: true }).selectOption({ label: other.name });
  await page.getByLabel("Notes for the writer").fill("Loud.");
  const learnedToo = page.waitForResponse(async (r) => r.url() === `${API}/faceless/channels` && (await r.text()).includes("End on the light."));
  go();
  await learnedToo;
  await expect(page.getByLabel("Notes for the writer")).toHaveValue("Loud.");
  for (const c of [channel, other]) await request.delete(`${API}/faceless/channels/${c.id}`);
});

test("Faceless: animated clips wait until you've looked at the pictures", async ({ page }) => {
  test.setTimeout(180_000);
  await page.goto("/faceless");
  await page.getByRole("radio", { name: "I have a script" }).click();
  await page.getByRole("textbox", { name: "Script" }).fill("The griffin wakes. It climbs to the ledge. Then it drops into the wind.");
  await page.getByRole("radio", { name: "Animated clips" }).click();
  await expect(page.getByRole("switch", { name: "Look at the pictures first" })).toBeChecked();
  await page.getByRole("switch", { name: "Open without narration" }).click();
  await page.getByRole("switch", { name: "Thumbnail" }).click();
  await page.getByRole("switch", { name: "Music" }).click();
  await page.getByRole("button", { name: "Make the episode" }).click();

  await page.getByRole("button", { name: "Use this script" }).click({ timeout: 60_000 });

  // the question comes first, above the steps it's about
  const first = page.locator("main ol > li").first();
  await expect(first).toContainText("Look at the pictures before the clips are made", { timeout: 60_000 });
  await expect(first.getByRole("button", { name: "See Opening image full size" })).toBeVisible();
  await expect(first.getByText("No narration.")).toHaveCount(1); // the opening's
  await expect(first.getByText(/^The griffin wakes\./)).toBeVisible();
  await expect(first.getByLabel("Narration 1", { exact: true })).toBeVisible();
  await expect(page.getByText("Clip 1", { exact: true })).toHaveCount(0);

  // one picture made again with other words: the question stays, and the first one can be brought back
  await first.getByRole("button", { name: "Make Image 1 again" }).click();
  const again = page.getByRole("dialog", { name: "Make Image 1 again" });
  await again.getByLabel("What it’s made from").fill("The griffin alone on the ledge at dawn");
  await again.getByRole("button", { name: /^Make again · \$/ }).click();
  await expect(again).toBeHidden();
  await expect(first).toContainText("Look at the pictures before the clips are made");
  await first.getByRole("button", { name: "Make Image 1 again" }).click({ timeout: 60_000 });
  await expect(again.getByLabel("What it’s made from")).toHaveValue("The griffin alone on the ledge at dawn");
  await expect(again.getByRole("button", { name: "Go back to it · free" })).toBeVisible();
  await page.keyboard.press("Escape");

  await expect(first.getByText(/Going on makes \d+ takes, about \$[\d.]+ when live\./)).toBeVisible();
  await first.getByRole("button", { name: /^Make the clips · \$/ }).click();
  await expect(page.getByText(/^Done, /)).toBeVisible({ timeout: 150_000 });
  await expect(page.getByText("Opening clip")).toBeVisible();

  // the finished video changed in place
  await page.getByText("Change this video").click();
  await page.getByRole("switch", { name: "Captions" }).click();
  await page.getByRole("switch", { name: "AI label" }).click();
  await page.getByRole("button", { name: "Update the video · free" }).click();
  await expect(page.getByText(/^This is how it was before the change/)).toBeVisible();
  await expect(page.getByText(/^This is how it was before the change/)).toBeHidden({ timeout: 60_000 });
  await expect(page.getByText(/^Done, /)).toBeVisible();
  await expect(page.getByText("Add the label")).toBeVisible();
});

test("Faceless: what's set up is kept when you leave, each tab its own, until it's set back", async ({ page, context }) => {
  await page.goto("/faceless");
  await page.getByRole("radio", { name: "Poster vector" }).click();
  await page.getByLabel("Notes for the writer").fill("Maritime history only.");
  await page.getByRole("switch", { name: "Music" }).click();
  await page.goto("/library");
  const other = await context.newPage();
  await other.goto("/faceless");
  await expect(other.getByRole("radio", { name: "Poster vector" })).toBeChecked(); // a new tab starts from it
  await page.goto("/faceless");
  await page.getByLabel("Topic").fill("The last lightship");
  await other.getByLabel("Topic").fill("The last lighthouse");
  await other.getByLabel("Notes for the writer").fill("Sober.");
  await other.reload();
  await expect(other.getByLabel("Topic")).toHaveValue("The last lighthouse");
  await page.reload(); // neither tab replaced the other's
  await expect(page.getByLabel("Topic")).toHaveValue("The last lightship");
  await expect(page.getByLabel("Notes for the writer")).toHaveValue("Maritime history only.");
  await expect(page.getByRole("switch", { name: "Music" })).not.toBeChecked();

  await page.getByRole("button", { name: "Back to the defaults" }).click();
  await expect(page.getByRole("radio", { name: "Poster vector" })).not.toBeChecked();
  await expect(page.getByLabel("Notes for the writer")).toHaveValue("");
  await expect(page.getByRole("switch", { name: "Music" })).toBeChecked();
  await expect(page.getByLabel("Topic")).toHaveValue("The last lightship");
  await expect(page.getByRole("button", { name: "Back to the defaults" })).toHaveCount(0);
});

test("Faceless: a channel keeps its notes, and is renamed and deleted", async ({ page, request }) => {
  const name = `e2e tides ${Date.now()}`;
  await page.goto("/faceless");
  await page.getByLabel("Notes for the writer").fill("Maritime history only.");
  await page.getByRole("button", { name: "New channel" }).click();
  await page.getByRole("dialog", { name: "New channel" }).getByLabel("Channel name").fill(name);
  await page.getByRole("button", { name: "Create channel" }).click();
  await expect(page.getByLabel("Channel", { exact: true })).toHaveValue(/.+/);

  await page.getByRole("button", { name: "Rename" }).click();
  const rename = page.getByRole("dialog", { name: "Rename the channel" });
  await rename.getByLabel("Channel name").fill(`${name} II`);
  await rename.getByRole("button", { name: "Rename" }).click();
  await expect(rename).toBeHidden(); // saved: a reload before that would cut the save off
  await page.reload();
  await page.getByLabel("Channel", { exact: true }).selectOption({ label: `${name} II` });
  await expect(page.getByLabel("Notes for the writer")).toHaveValue("Maritime history only.");
  const id = await page.getByLabel("Channel", { exact: true }).inputValue(); // changed on another device
  await request.patch(`${API}/faceless/channels/${id}`, { data: { notes: "Start with the storm." } });
  await page.reload();
  await expect(page.getByLabel("Notes for the writer")).toHaveValue("Start with the storm.");

  await page.getByRole("button", { name: "Delete" }).click();
  await page.getByRole("button", { name: "Delete the channel" }).click();
  await expect(page.getByLabel("Channel", { exact: true })).toHaveValue("");
  await expect(page.getByRole("option", { name: `${name} II` })).toHaveCount(0);
  await expect(page.getByLabel("Notes for the writer")).toHaveValue("Start with the storm.");
});

test("Faceless: animated clips have a size to film at, which stills don't", async ({ page }) => {
  await page.goto("/faceless");
  await page.getByText("Models and quality").click();
  const size = page.getByRole("radiogroup", { name: "Clip size" });
  await page.getByRole("radio", { name: "Animated clips" }).click();
  await page.locator("select", { hasText: "Veo 3.1" }).selectOption({ label: "Kling 4.0" });
  await expect(size.getByRole("radio", { name: "720p" })).toBeChecked(); // the model's own
  await expect(page.getByText(/^Filmed at 720p and scaled up to 1080p\./)).toBeVisible();
  await size.getByRole("radio", { name: "1080p" }).click();
  await expect(page.getByText(/scaled up to/)).toHaveCount(0);
  await page.getByRole("radio", { name: "Narrated stills" }).click();
  await expect(page.getByText("Clip size")).toHaveCount(0);
});
