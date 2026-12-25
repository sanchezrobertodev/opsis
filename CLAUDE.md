# Opsis

A self-hosted, Higgsfield-class AI video studio: Create/Edit Video, Motion Control, Motion Transfer, Object Swap,
Character Creation, World Creation, Faceless Studio, Cinema Studio, 3D Jutsu, Lipsync. It orchestrates third-party
model APIs (fal.ai, Google, Runway, ElevenLabs…), open models on RunPod, and an opt-in local ComfyUI.

- **Setting it up for someone:** `AGENTS.md` (a runbook for agents: steps, checks, ports, what to leave to the person).
- **Plan and releases:** `docs/PLAN.md` (the original plan and the releases since; what's in progress).
- **Original design:** `docs/research/06-architecture-blueprint.md` (2026-10-06, kept as history; not current).
- **Research:** `docs/research/01–05` (Higgsfield features, commercial APIs and pricing, open models and RunPod,
  Higgsfield's live model catalog). Model versions and prices were verified 2026-10-06 and go stale fast;
  re-verify before relying on them.

## Stack
- `apps/web`: Next.js 16 App Router (Turbopack, async `params`), React 19, strict TypeScript, Tailwind v4,
  TanStack Query, Zustand, sonner. UI primitives are hand-built in `src/components/ui/controls.tsx` (native
  elements, no shadcn; `LoadFailed` for a list or page that couldn't load, never its empty text) to keep the grading-suite look; see the tokens in `src/app/globals.css`.
  Next 16 differs from older versions: read `apps/web/node_modules/next/dist/docs/` before using a new API.
- Phones and narrow windows: under `lg` a page is one scroll (`max-lg:overflow-y-auto` on its outer grid,
  `lg:min-h-0 lg:overflow-y-auto` on its columns), never two boxes; a grid needs `grid-cols-1` as its base, or a long
  name widens the page; what a mouse shows by hovering also needs `pointer-coarse:opacity-100`; what drags is
  `touch-pan-y`, or has a `touch-none` handle, so a finger can still scroll. `Dialog` draws its own title and Close.
  `e2e/narrow.spec.ts` checks every page at 375 and 900 px.
- Keyboard and names: a row of options is an `OptionRow` (radios with one Tab stop, where the arrow keys pick; `manual`
  where picking acts at once, like the live switch). A `Slider` or `Select` in a `Field` is named by its label; a `Field`
  holding several gives each `Slider` a `label`. Small text holds 4.5 to 1 on every surface (`lib/contrast.test.mts`);
  `faint` and `fault` never go on a selected tint. `e2e/keyboard.spec.ts` checks the names and keys.
- Speed (web): `lib/realtime.tsx` turns the server's events into what to read again. A paged list is caught up by its
  first page (`refreshLists`; `lib/paged.ts` joins it to the older ones), and what a page would poll uses
  `usePolling(ms)`, every 15 s while the events come. Animate one layer's `transform` and `opacity`: a gradient's angle,
  or a moving layer inside another, draws the page again on every frame. The menu prefetches every page, so a big library
  (three.js) loads where it's used, with `import()`. Cards in long lists are `memo`ed: pass them steady props (`useSteady`).
- `apps/server`: one Python 3.12 package `studio` (uv) with two entrypoints: `api` (FastAPI) and `worker`
  (procrastinate). SQLAlchemy 2 (asyncpg) + Alembic on Postgres 18.
- Local models run only on your own ComfyUI (`comfy_local`). Do not install local models unless the user asks.
- `registry/`: YAML model, provider, director and preset specs. **This is the main extension point.**
- `workflows/comfy/`: ComfyUI API-format workflows + `.map.yaml` injection maps (shared by RunPod and local).
- Storage: **local disk** (`data/media/`) behind a `Storage` interface. Provider inputs go through the InputStager,
  with results cached in `asset_provider_uploads`.

## Keeping what someone typed, paid for or made (web)
- `lib/kept.ts:useKept(key, initial)` is a form value that outlives the page: use it for long text and for anything paid
  that a form still waits to use (Claude's shot plan, a rigging job, an object's mask, Faceless's settings). Each tab keeps
  its own copy, also over a reload, and a new tab starts from what was set last (`tabStorage`, Create's drafts too). Its
  setter also works after the page is gone, so an answer that comes late checks that what it's for is still there.
- Clear a kept value (`undefined`) once it's been used. What goes into a film or a scene is used when the *saved* document
  holds it, since a save can be refused (another tab saved first) and the page left before it's made.
- A model id kept from another day goes through `studioKinds.ts:modelFor`: one replaced since is its successor.
- Fill Create's form from elsewhere only with `lib/draft.ts:fillDraft(studio, patch, note)`: its toast has an Undo.
- A dialog around a form passes `keepOpen`, so Escape or a click outside asks first. A delete that can't be undone asks with
  `ui/Selection.tsx:Confirm` and says what goes with it; a film's shot is deleted at once, with an Undo
  (`lib/cut.ts:restoreShot`).
- What loads a file into a 3D view sits in a `ui/Boundary.tsx`, so a missing or damaged one says so and the rest goes on;
  any other page that breaks shows `app/error.tsx`. While its file is on its way it's `<Loading>` (`SceneObjects.tsx`):
  `renderScene` waits until none is left before the first frame, since renders feed paid models.
- `domain/removal.py:in_use` says what still uses a file, so a delete keeps it: a new place that stores asset ids goes there.

## Non-negotiable rules
- **Mock first.** `PROVIDER_MODE=mock` is the default. Never call a paid route in tests. Live calls only via
  `PROVIDER_MODE=mixed` + `LIVE_ROUTE_ALLOWLIST`, or `scripts/smoke_live.py` with a `--cap`. (A deployment you
  use for real sets `live` in its own `.env`.)
- **Mode switch:** `PROVIDER_MODE` and `LLM_MODE` in `.env` are a ceiling. The Settings switch (Generation:
  Mock / Mixed / Live, Claude: Mock / Live; `budget_policies.provider_mode` / `llm_mode`, `budget/modes.py`) picks that
  or safer and applies at once, with no restart. Read the mode in effect through `modes.current()` /
  `routing_env(session, reg, user_id)`, never `settings.provider_mode` directly.
- **Never auto-resubmit an ambiguous paid submit.** It goes to `unknown`. Adapters raise submit errors through
  `providers/common.py:submit_failure` / `submit_error`: only a connection that never opened is retried; a dropped,
  reset or timed-out exchange, or a 502/504, may have started paid work. fal submits are one plain POST (its SDK
  retries submits). A status call that fails on an accepted job (401, 404) parks it in `unknown`, never failover.
  A paid take past its route's `timeout_s` is asked to stop there and fails over only once a poll says it stopped
  (fal's 202 only asks); until then it's still watched (a result is ingested), and past twice its limit it goes to
  `unknown` with its money held. A take stopped (canceled or failed) while its send was ambiguous keeps its hold too:
  `held` on the take and its run step, released by "Mark checked" (`resolve-unknown`); it can't be deleted until then.
  A held or `unknown` take's hold stops counting, in the totals and the run cap, once the provider's bill for it is
  booked (`budget/reconcile.py`, which books `unknown` takes too; that bill is then the take's only charge). An
  `unknown` take with a provider job id can be asked about again ("Check again", `check-again`: one more poll).
  A cancel the provider can't confirm (its `cancel()` returns False or raises) is charged the estimate. A take whose
  only routes left have an open circuit breaker waits for one (`route_resting`) instead of failing. An attempt keeps
  the route it was sent on (`payload.route`), so a take survives an update that takes that route out of the registry.
  A route's failure counts (`domain/health.py`) are the day's (UTC): the next day's first result starts them again.
- **Ingest every provider output to disk immediately.** Veo deletes after 2 days, Replicate after 1 hour.
- **Status changes go through `domain/fsm.transition()` only.** It writes the status, a `job_events` row and
  `pg_notify` in one transaction.
- **No per-model special cases in core code.** Put the variation in registry YAML (param maps, transforms,
  constraints) or a dialect/transform module.
- Every table row carries `user_id`. Get the user from `deps.current_user()`; never hard-code it.
- Windows: the worker runs on a `SelectorEventLoop`, and ffmpeg runs via `subprocess.run` inside
  `anyio.to_thread.run_sync`, never `asyncio.create_subprocess_exec`.
- Sora 2 is shut down (2026-09-24). Do not add it.
- Before writing `studio/llm/*`, load the `claude-api` skill. Default models: `claude-opus-5-6` (scripts, shot
  plans) and `claude-sonnet-5-6` (enhance, vision review); Settings can pick another (see Claude below).
- OpenMontage is AGPL-3.0. Borrow ideas only; never copy its code.

## Adding a model
1. Draft YAML in `registry/models/<type>/<id>.yaml` (copy a similar model). Include `status`,
   `license_tier`, modes with media slots, params, and ≥1 route with a pricing `verified` date and `source`.
2. Add at least one `examples:` entry, marking the cheapest one `smoke: true`.
3. Run `uv run pytest apps/server/tests/contract -k <id>` and the registry lint (`uv run python scripts/lint_registry.py`).
4. Optional live check: `uv run python scripts/smoke_live.py --routes <route-id> --cap 0.50 --confirm-spend`.
5. Run `pnpm gen` if the API schema changed.
6. When it takes over from a model, delete the old one's YAML and list its id under `replaces`: films, channels, presets
   and runs that name it then use the new model, their params fitted to it. Keep the same mode ids where you can. A
   route's `sunset` (its last day) takes it out of routing, and a model with no route left out of the pickers.

- **A deployment's own models** go in `data/registry/` (`USER_REGISTRY_DIR`; `models/<type>/`, `presets/`,
  `templates/`, `providers/`, laid out like `registry/`) and their ComfyUI graphs in `data/workflows/comfy/`
  (`USER_WORKFLOWS_DIR`): `registry/loader.py:load_registry(root, user_dir)` and `comfy_workflows.workflow_dirs()`
  load them alongside the built-ins, and the holder follows them (and the graphs) like the built-ins, so the server
  needs no rebuild and a `git pull` never conflicts. A spec with a built-in's id, or a graph with a built-in's name,
  **replaces** it, with a warning naming both files; the same id twice in `data/registry/` is an error. Their errors
  never stop the studio from starting: it runs on the built-ins, graphs included (`Registry.user_files`), and `/health` lists them. The registry contract tests
  and `smoke_live.py` include them; the provider-schema baselines (`test_provider_schemas.py`,
  `fetch_provider_schemas.py`) cover built-ins only. `import_comfy_workflow.py` writes there unless `--builtin`.

## Registry expressions and mapping (generic features; use these before writing code)
- Price `quantity`/`formula` and route `eta` see the params, `mode`, `duration`, `input_video_seconds`,
  `input_video_frames`, `input_audio_seconds`, `input_images`, and `<role>_seconds` per input (e.g.
  `driving_video_seconds`; missing inputs count as 0), and of the first clip `input_video_aspect` (long over short
  side, 16:9 if unknown) and `input_video_short` (its short side in px, 720 if unknown), for outputs that keep the
  clip's shape or size. Functions: `max`, `min`, `round`, `ceil`. Rates can match on `mode` too
  (`when: {mode: video_edit, resolution: "720p"}`; the most specific match wins).
- Endpoints can template params: `fal-ai/kling-video/v3/{tier}/motion-control` (map the param `to: null`).
- A media field ending in `[]` is always sent as a list (`media: {input_video: "video_urls[]"}`).
- Adapters that learn the real charge return `usage.cost_usd` (RunPod `output.cost`, Runway credits x $0.01);
  ingest charges that instead of the estimate.
- Studios that share the Create form (Create video/image, Edit video, Motion transfer) pick models and modes
  by op tags; see `apps/web/src/lib/studioKinds.ts`. Tag a new model's modes and it shows up in the right studio.
  Pickers that animate a picture list models by a mode's `animates` in the registry summary (`start_frame_mode`), not
  by the `i2v` tag, which modes that also need a drawn path or a clip carry too.
- `type: paths` params are motion paths drawn on the start frame (`[{points: [[x, y], ...]}]`, 0-1 of the frame
  cropped to the output aspect; one point = pin). The Create form shows the editor under the start frame
  (`MotionPathsField`); a route transform converts them (Wan-Move: `transforms/comfy.py:wan_move_tracks`).
- `type: points` params are clicks on an image (`[[x, y, label]]`, 0-1, label 1 = this, 0 = not this); routes turn
  them into pixels using the input's `width`/`height` on the request media (SAM: `transforms/segment.py`).
- Enum params can carry `labels` (option -> what the user sees) for options that are ids, e.g. voices, and `sizes`
  (option -> `720p`, `1080p`) when options that aren't sizes themselves set how big the output is (Kling Avatar's
  `standard` and `pro`).
  `replaced` (retired option -> its replacement) keeps values saved before an option went working: the request uses the
  new one with a warning, and the pickers show it (ElevenLabs' Default voices, gone after 2026-12-31).
- A run's `footage` (`recipes/common.py:Footage`; Faceless clips, vlogs, music videos) is the size its clips and talking
  shots are filmed at; `film_at` fits it to each model and its rules, in the estimate and the plan alike. Without it a
  model uses its own size (720p mostly) and the cut scales up to `resolution`. It reads the model's own rules only, so a
  virtual model repeats the ones of its engines that tie a size to something (Cinema Studio on Veo).
- Media kinds include `mask` and `mask_video` (white = the selected object), so a matte is never passed where a
  picture is expected. Outputs of `output_type: mask` models are stored with those kinds.
- Ops for audio and selection: `tts`, `sfx`, `music`, `segment`, `track`. Edit modes that can change one object in a
  clip carry `object_replace`; the Object swap recipe picks models by it. Modes where a clip follows one changed frame
  of it carry `frame_edit`, with the picture in `edit_frame` and its time in the param `frame_at`. Models that put sound
  to a clip carry `add_sound`, and the tag `keeps-speech` when the clip's own speech stays in it.
- Enum params with `director: <list>` (e.g. `director: palettes`, `director: styles`) get their options and labels
  from the director library (`registry/director/*.yaml` and `registry/styles/`) when the registry loads.
- `type: shots` params are multi-shot takes (`[{prompt, duration, direction?}]`, op `multi_shot`, mode `prompt: none`).
  The plan compiles each shot's prompt with the take's direction under the shot's own and sets `duration` to the total.
  Routes send them with the `shot_list` transform (Kling `multi_prompt`) or `timed_prompt` (Seedance, one prompt that
  cuts on cue; `prompt_budget: shared` splits the prompt limit between shots).
- `max_shot_chars` on a `shots` param caps each shot's own prompt (fal's Kling 4.0: 512), checked before submit. The
  `middle_images` role holds keyframes between the start and end frames, in order (Kling 4.0: up to 8; Runway takes
  them as `promptImage` `{uri, position}` objects, `transforms/runway.py:kling_4`).
- A route's `output` can carry `meta` (stored on each asset, e.g. `{projection: equirectangular}` marks a 360
  panorama; `GET /assets?projection=equirectangular` lists them) and `extras` (more files the same job returns, each
  its own asset: Marble's panorama and collision mesh next to its splat). Mock routes copy both.
- Drafts: `output.draft` (`{when: {resolution: "480p"}, id, until}`, or `days` when the provider gives no date) marks the
  takes a provider can make in full later. Ingest keeps `{id, until}` on the asset (`metadata.draft`), and a mode with
  a `draft` slot (op `finish`, `prompt: none`) sends that id, not the file. Only the route that made a draft finishes
  it, until that date and once (`domain/generations.py:finish_of`), as the same clip comes out again. `days` also says
  how long a route usually keeps them: a draft goes first to the one that keeps it longest, before price (Kling 4.5:
  14 days on Runway; fal's page says that too, but its answers give an hour).
- `kind: virtual` models (Cinema Studio) have no routes: `virtual.engines` maps each mode to `base-model/mode`, and
  `registry/virtual.py:resolve` swaps the request for the engine's before mentions, compiling, routing and pricing.
  Shared params are fitted (durations rounded, unknown values dropped with a warning); `virtual.director` params
  become shot direction. Generations store the base model and `request.via` names the studio.
- Rules can limit input length while they apply: `max_input_seconds: {video_references: 30}` (Kling 4.0). A route
  can too, for itself: `constraints: {media.input_audio: {max_seconds: 11.8}}` (local InfiniteTalk), so longer inputs
  route elsewhere, and for its prompt: `constraints: {prompt: {max_chars: 1000}}` (Veo on Runway; the compiled prompt,
  counted in UTF-16 units).
- An output can be decoded on our side when the answer isn't a file: `output: {path: rle, kind: mask_video, decode:
  studio.media.rle:mask_video}` (SAM 3 video's per-frame run-length masks become the matte clip at ingest). Mark
  `unpublished: true` when a provider returns a field its published schema doesn't list (the drift check skips it).
- Media slots can require `min_side` (px, both sides) and `min_fps` for pictures and clips (Kling 4.0's edit: 700, 23.9 fps), so a
  clip a provider would refuse is turned away before submit with a clear message.
- Slots can also set `max_pixels` (width × height), `min_aspect` and `max_aspect` (width / height, inclusive).
  These limits require known dimensions and reject oversized or out-of-shape inputs before submission.
- Lipsync models carry the `lipsync` op and take `input_audio`; picture-driven ones also carry `avatar` and take
  `character_image`, clip-driven ones take `input_video`. Price them on `input_audio_seconds`. The mock makes a clip
  as long as the given `input_audio`, playing it.
- `type: sections` params are a song's lyrics (`[{name, lines, duration}]`, mode op `song`): each section's lines are
  sung over its seconds and the song is as long as its sections together (it sets `duration`). Eleven Music's `song`
  mode parks them as `_song`; `transforms/music.py:song_plan` sends them as the composition plan (music_v2_5 chunks,
  the prompt as global styles) and drops the prompt and length, which a plan can't take.
- `prompt.dialogue: true` marks models that speak lines written in their prompt;
  the director writes `direction.dialogue` into their prompt dialect and warns on other models.
- `elements: {voice_role: audio_references, voice_token: "Audio {n}"}` marks models that speak in a voice from a
  recording (MiniMax H3 and H3 Max reference, Seedance 2.6 omni): a mentioned character's voice sample attaches to that
  slot within its limits (and a rule's `max_input_seconds`), and the mention reads "Nova (Image 1; voice Audio 1)".
  The model summary's `voices` flag says so to the web.

## Adding a preset (effects gallery)
- One YAML per preset in `registry/presets/<category>/<id>.yaml`: `model_id`, `mode`, a `prompt` template with
  `{key}` blanks declared in `fields`, `params`, optional `direction` (camera moves and look ids from
  `registry/director/`, a `style` from `registry/styles/`), and `inputs` (media roles the user must bring). The
  registry lint rejects unknown models/modes/params/moves, undeclared or unused blanks, and missing required inputs.
- Rendering returns an ordinary generation request, so presets get the same routing and spend guard.

## Styles
- One YAML per picture style in `registry/styles/<category>/<id>.yaml` (`photo`, `illustration`, `3d`, `painting`,
  `retro`; `director/library.py:StyleItem`): `id` (the file's name), `label`, `category` (its folder), `summary`,
  `photographic`, `prompt`, optional `dialects` and `caption`. The library refuses an id or category that isn't the
  file's name or folder, a duplicate id and lettering words (text, caption, logo, watermark) in a prompt; a broken
  file fails the registry load like a broken model, and running processes keep the last good library. Each style
  needs six samples, `apps/web/public/styles/<id>-{person,place,object}.webp` (256 px) and the same under
  `full/` (768 px); `tests/unit/test_styles.py` checks them.
- A shot's `direction.style` (an id; `GET /director/library` lists `styles`) compiles as a sentence right after the
  prompt (veo, runway, image models, default), a `Style:` line after the prompt line (seedance) or the last cue (kling,
  wan), and is never shed (a multi-shot shot it takes past `max_shot_chars` is refused, saying so). A style that isn't
  `photographic` drops the lens, focal length, aperture and camera body, with a warning. Enhance is told a known style
  is handled, so Claude names no other medium.
- Create image's style gallery (`StylePicker`) and the character designer's Style trait (an id in
  `attributes.traits.style`, never in the description; its portrait is drawn in it, `cinema_cast`'s
  `characters[].style`) pick from all of them. A new category needs `StyleCategory` in `director/library.py`, its
  label in `web/src/lib/styles.ts` and `pnpm gen`. Faceless Studio offers the ones with a `caption` (the look of its
  burned-in captions); a caption font must ship with Windows and have an alias in `infra/server/fonts.conf` (libass
  on a Linux server finds an open stand-in).
- Several styles at once: a `compare` run whose entries each carry a `direction` (laid over the shared one, e.g.
  `{style}`) and a `label` (the take's name in the run and the pick; the model's name when empty), up to 6. An entry
  without a direction plans exactly as before; a catalog style that doesn't exist is refused by `validate()`.
- My styles are style Elements: the description is the look (prompt words; Claude writes at most 200 characters),
  the pictures are its references, `attributes.style = {category, summary}` (PATCH merges `attributes` by key; the
  summary is Claude's and kept only while the look is the one it described, `lib/styles.ts:claudeSummary`).
  `direction.style: "@slug"` names one: `generations.plan()` (so `/registry/estimate`) and `POST /director/compile`
  (which takes `params` too, so a virtual model's preview is its engine's prompt)
  take it out of the compiler's direction and end the prompt with `In the style of @slug.`, so mention resolution
  phrases its look in and attaches up to two of its pictures where the mode takes references (`IMAGES_PER_KIND`). The
  stored request keeps `direction.style`; a multi-shot take names it in its last shot (a shot's own `@slug` style
  isn't handled); a slug that isn't one of the user's styles is a 422 (`compare.resolve()` checks its entries too,
  and its estimate prices the pictures a style attaches). A portrait (`cinema_cast.resolve()`) drops a style renamed
  or deleted since and draws without it, since a designed character's style can't be edited. "Another take" leaves
  out the media its mentions attached (`request.mentions[].attached`, the last copies, `lib/mentions.ts:retryMedia`,
  so the same picture given in a role of its own stays): they attach again.
  `POST /llm/describe-style` (`llm/styles.py`, 1-4 pictures or clips, saves nothing) has Claude's fast model name the
  look; the mock picks one of four by the first picture's hash.
- Web: `StylePicker`'s gallery (`StyleGallery`) lists your saved styles first and under My styles, where New style
  makes one (1-4 pictures, "Describe with Claude", you edit the words, it's saved and picked); Save to Characters
  offers the same for a take's picture. "Try in several styles" beside it (`CompareDialog.tsx:StylesDialog`,
  `lib/styles.ts:stylesRun`) prices and starts the compare run on the current model, mode and settings (titled
  `Styles: <prompt>`; on the cheapest provider and without the Avoid text, which compare doesn't carry). The
  designer's Style trait takes a `@slug` too (`designerStyle`).

## Character designer
- Its vocabulary is data in `registry/characters/` (`studio/characters/traits.py`, `GET /characters/catalog`; reloaded
  when a file, the styles or the registry change; a broken file keeps the last good copy and fails `load_registry` like
  a broken style, so `/health` reports it). `traits.yaml`: the presentations, then a person's and a creature's traits
  in the designer's order, each with options (`by_presentation` adds a presentation's own, like
  outfits; `multi` takes several, saved joined with ", ") and the wording descriptions use (`phrase`: `{o}` the option,
  `{a}` it with a/an; per-option `overrides`). Characters keep the option strings in `attributes.traits`: never rename
  one. Each option needs its tile in both sizes, `apps/web/public/designer/<set>/[full/]<key>-<slug>.webp` (a set per
  presentation, the Presentation row's in `man/`; the slug is the option lowercased, other characters as `-`).
  `starters.yaml`: starter characters (traits, a catalog style, a `voice_model` voice, a summary; portraits in
  `apps/web/public/starters/characters/<id>.webp`); a pick, style or voice that doesn't exist fails the load.
  `tests/unit/test_characters.py` checks the tiles, the portraits and that saved option strings stay.
- The saved description leaves out the expression, so a mention leaves the face to each shot; the designer's own
  pictures get it (`expressionOf`: Try in Create image's takes, and the portrait drawn on saving, `cinema_cast`'s
  `expression`). A first mention carries up to `DESCRIPTION_LIMIT` (300, `director/elements.py`; the web's `LOOK_MAX`)
  of a description, cut after its last whole phrase.
- A locked trait (the lock in its legend) keeps its pick through Randomize (`lib/designer.ts:randomizeTraits`), a
  draft and a starter; switching between a person and a creature keeps only the presentation's and style's locks
  (`keptLocks`). `POST /characters/draft` (`characters/writer.py`; a picture or a sentence, saves nothing) has
  Claude's fast model pick the traits, a name and a catalog style from what shows (never who it is, never heritage);
  purposes `character.from_photo` and `character.from_text`. The mock answers a picture with a starter chosen by its
  hash, a sentence with the options it names.

## Looks and casts (groups)
- A look is a character in an outfit or in another picture style: `elements.looks[slug] = {name (<=40), description
  (<=160, read after the character's own: "wearing a red wool coat and boots")}`; its pictures are the
  `element_assets` rows with that `look` (slug `[a-z0-9][a-z0-9-]{0,23}`, `director/elements.py:LOOK_SLUG`). Routes:
  `PUT`/`DELETE /elements/{id}/looks/{slug}` (deleting takes its pictures off the character; the assets stay), `look`
  on `POST /elements/{id}/images`, and `PATCH /elements/{id}/images/{asset_id}` `{look, view, primary}` (`primary`
  puts it first among the main pictures, or among its look's: the picker's "Make first"; the first main picture is
  also the cover). Adding a look's picture or a grid sheet never makes it the primary picture or the cover. Only
  characters have looks.
- Mentions: `MENTION` and `mentions()` read handles only; `resolve_mentions` uses `MENTION_LOOK` (`@maya:winter`, a
  colon right before a letter or digit, so "@maya: she says" stays plain). A plain mention attaches only main pictures
  (no `look`, never the `expressions`/`poses` sheets, `UNATTACHED_VIEWS`); `@maya:winter` attaches the look's first,
  then main ones up to the character's two, and the first mention reads "Name, description, look description". A
  prompt wears one look per character (the first it names); an unknown look warns and keeps its word in the text.
  `request.mentions[]` carries `look`. Speakers and cast names drop the look (`director/compiler.py:handle_of`); a
  reword or Enhance that drops one counts as dropping the mention (`elements.py:worn`).
- `character_look` (the editor's "Add a look" and "Another style"): `look[NN]` pictures in the image model's
  reference mode (`frame_mode`), drawn from the character's main pictures with the outfit and the same face, or in a
  `style` (a catalog id or a saved `@slug`, sent as `direction.style`; only without one does "a photograph stays a
  photograph"), then `keep[NN]` keeps each as the look's (`add_element_image` with `look`, which makes the look from
  `look_name`/`look_description` when it's new). A look's slug has at most 24 characters, so "Another style"
  shortens a longer style id.
- A cast (group), `ElementKind.cast` (not Cinema Studio's cast), is 2-8 saved characters in order (`element_members`,
  `CAST_SIZE`; characters only, so no nesting): `POST /elements` with `kind: cast` and `members`, `PATCH`
  replaces them, `ElementOut.members` lists `{id, name, handle, cover}`. A character that's deleted or made another
  kind leaves its casts. `@crew` stands for its characters: each attaches `per_member(room, n)` pictures (an even
  share of the room left, one or two), one also mentioned on its own keeps the pictures it got, and the text lists
  them ("Maya (Image 1), Kai (Image 2), <the cast's description>"); one that no picture or identity shows (too little
  room, a model without references) is described after their name, as on their own. `names` maps the cast to the
  list of names and each of its characters to their own label, for direction that names one of them.
- Web: read mentions with `lib/mentions.ts` (`mentionsIn`, `typedMention`/`completeMention` for the PromptBox, which
  suggests a character's looks after `@slug:`; `picturedMentions`/`hasPictures` know what attaches pictures), never a
  regex of your own. Create counts a `refs_native` model's `ref_role` slot as filled when a mention brings pictures,
  and estimates on the prompt's mentions so their pictures are priced. The editor's Looks section (`Looks.tsx`) and
  "Add a look"/"Another style" (`MakePanels.tsx`) start `character_look`; casts are made from the Characters list's
  selection, edited and drafted as a group shot in `Casts.tsx`.

## Profiles, likeness checks and quick actions
- A character's profile (`elements.profile`, `characters/profile.py:ElementProfile`): `personality` (<=300),
  `backstory` (<=600), `speech` (how they talk, <=200) and up to 5 `catchphrases` (<=120 each). Characters only (422
  for other kinds, casts included). `PATCH /elements/{id}` `profile` merges the fields it sends, so saving one never
  wipes the others; `ElementOut.profile` always carries all four. `POST /elements/{id}/profile/draft` has Claude's
  fast model propose one from the name, description, traits and looks (purpose `character.profile`; saves nothing;
  the mock writes one from the name and description).
- Writers get it where they write lines, never in `resolve_mentions` (no picture or video model sees it):
  `profile_block` (Personality, How they talk, Catchphrases; "" when empty; never the backstory) goes into the vlog's
  script (`write_vlog` `profile`), the Faceless star's (`write_script` `star_profile`) and the cast list of the
  cinema plan and the director chat (`planner.cast_text`: a member a line, their profile indented under it;
  `projects.py:_cast` finds them by `handle_of`).
- Likeness check: `POST /elements/{id}/check` `{asset_id}` has Claude's fast model compare a picture, or a clip's
  middle frame, with the character's references (`characters/likeness.py`, purpose `character.check`): the look's
  pictures (up to 4) when the asset's generation mentioned `@handle:look`, else the first two main pictures, never the
  checked asset itself. It answers `{verdict: match|close|different, differences: [{aspect, detail}], summary, model,
  mock, cost_usd}` and keeps the answer on the asset as `metadata.consistency[<element id>]` (with `look` and
  `checked_at`). The mock says `match`, or `different` when the generation's prompt holds `[[mock:inconsistent]]`. An
  asset Claude can't take or a character with no pictures is a 422; Claude's errors are 402/503/502 as elsewhere.
- Quick actions (the character editor's Make section, each priced before it starts): Place in a location puts
  "@char at @place" (same face and outfit, the place's light) in the Create image draft in a reference mode; 3D figure
  starts `character_figure`; Say hello starts `talking_shot` with `character`, a catchphrase (or "Hi, I'm <name>.")
  and one lipsync model.
- `character_figure`: `pose` (the image model's reference mode draws `@handle` head to feet in an A-pose on white;
  skipped when `picture_asset_id` names one of their main pictures) -> `model` (a mode with op `to_3d` whose one
  required slot takes a picture; `tripo-h3.1` by default) -> `rig` (op `rig`, `meshy-rigging` by default; optional, so
  a figure it can't rig is kept unrigged; off by default for a non-human creature) -> `keep` (local op `tag_assets`:
  the GLBs carry `metadata.element_id` and `character`, for finding a character's figures later; nothing reads them
  yet). `resolve()` checks the character and writes its `element_id` into the input.
- `talking_shot` takes `character` (a handle) in place of a picture: `resolve()` fills in their main picture
  (`director/elements.py:PORTRAIT_ORDER`, which face swap shares: any single view before a reference sheet, even a
  sheet marked primary, then the primary one) and, for a script with no voice
  picked, their saved voice, and notes the handle in `resolved_for`. The stored input keeps all three, which
  validation accepts: a revise keeps them even once the character is renamed or deleted, and one naming another
  character takes that one's picture and voice. The talking-photo template and the Lipsync page offer the character as
  the alternative to a portrait, and name no voice until one is picked, so theirs speaks.
- Web: the editor's Profile section (`Profile.tsx`; a draft fills only the empty fields and those a draft wrote, never
  what was saved or typed, `lib/profile.ts`, and nothing is kept until Save) and Make section (`QuickActions.tsx`;
  Place in a location shares `MakePanels.tsx:useReferenceShot` with the cast's group shot; like the group shot, the
  actions wait until the editor's changes are saved, since they leave the page and read the saved character). Take
  cards with one picture or clip, and the asset viewer, offer "Check likeness" for each character with pictures the
  take's `request.mentions` names (`Likeness.tsx`), the answer as a badge.

## Adding a template (guided stories)
- The Templates page (`/templates`, formerly Presets) shows presets and guided templates. A template is one YAML in
  `registry/templates/<id>.yaml`: `recipe`, a fixed recipe `input` whose string values may hold `{key}` blanks from
  `fields`, and `inputs` (`{key, kind, label, optional}`: media whose asset id goes into the input at `key`, or
  `kind: character`, a saved character's handle, picked from a list; `alternative: true` inputs are alternatives: the user
  gives exactly one, or at most one when they're `optional: true` too, and choosing one clears the others). A field with
  `choices: <model>.<param>` (an enum param, e.g. `eleven-v4.voice_id`) is picked from that param's options and labels,
  filled in when the registry loads. An input setting whose blanks were all left empty is left out, so the recipe's own
  choice stands: the voice of the Character vlog and the Talking photo, left open, is the saved character's own. The
  `vlog` and `music_video` recipes take `character` (a
  handle) as well as `character_image`: each frame prompt mentions `@handle`, so the character's pictures attach
  through the usual mention resolution. The character must exist and have a picture: the music video checks when it's
  priced or started (`resolve()`), the vlog in its first Claude step, which also takes their name. Rendering
  (`POST /templates/{id}/render`, `registry/presets.py:render_template`) returns a `RunCreate`; the page estimates and
  starts it like any run. The lint checks the recipe exists, blanks match fields, and two sample inputs, everything
  answered and only what it asks for, pass the recipe's `Input` model and `validate()` (unknown models, wrong lipsync
  modes).

## Pipelines (recipe runs)
- `studio/pipelines/`: a recipe is a **pure planner**. `plan(input, settled_outputs)` returns every step it can
  define now (`generate`, `local`, `llm`, `checkpoint`), keyed by stable keys like `shot[02]`. The engine
  (`engine.reconcile`) diffs that against stored `pipeline_steps` by input hash: new keys are added, changed
  inputs are redone, finished work is kept. Editing a run (`POST /pipelines/{id}/revise`, `engine.revise_run`) reruns
  only what changed. A finished step is redone only when the run's input changed since it was planned (`_run` in its
  input) or a step it depends on was redone after it started, so a deploy that changes the registry or a catalog never
  pays for finished work again (`_adopt_moved_plans`, which also keeps a step the plan now files under another key;
  `revise_run` keeps a take still rendering through a deploy too).
  A step never starts while something upstream of it is being redone. `pipeline.advance` has a queueing lock only and
  serializes on the run row; failovers of a run's takes are re-checked against what's left of its cap at submit.
- Generate steps are normal Generations (`group_id` = run id, `pipeline_step_id` set), capped by the run's
  `cap_usd` (every take must fit in what's left, however cheap: `CreateRequest.max_cost_usd`). When one finishes, `fsm.transition()` marks the run and `pipeline.advance` is deferred after commit
  (`pipelines/hooks.py`); the reaper re-advances runs that look stuck. When a step fails the run ends, but takes
  still rendering finish and are folded into their steps (kept for a retry); the reaper wakes any it missed. Local ops live in `pipelines/ops.py`.
- Add a recipe: subclass `Recipe` in `pipelines/recipes/`, register it in `recipes/__init__.py`, and test it with
  the in-memory `drain()` helper in `tests/integration/test_pipelines.py`. Use `recipes/common.py` to pick
  modes by what they need, never by model id.
- Built-in: `sequence` (last-frame chaining + ffmpeg join; also how any model "extends"), `compare` (fan-out +
  pick checkpoint, up to 6 takes: several models, or one model in several styles with each entry's `direction` and
  `label`), `keyframe` (render a start frame from @character refs, then animate; for models without reference
  images), `faceless`
  (script -> approve -> block plan -> narration + stills or clips -> music -> assembly -> captions -> thumbnail),
  `object_swap` (track a SAM mask -> edit with 1-3 models -> composite through the matte -> pick),
  `talking_shot` (a picture, a saved character or a clip + script -> TTS -> lipsync on 1-3 models -> pick; or
  recorded speech), and `vlog` (a picture + an idea -> Claude's shots -> each shot drawn from the picture, voiced,
  then lip-synced on camera or animated as a cutaway; a failed one falls back to its picture -> music -> cut ->
  captions). A narrated cut's block with `hold: true` (a lip-synced clip) is never slowed to fill its block; its last
  frame is held instead.
- `music_video`: a song (+ an optional star: a picture or a saved character) -> `transcribe` (a speech-to-text model, op `transcribe`;
  `scribe-v2`, ElevenLabs Scribe v2 on fal, $0.008/min) -> `shots` (local op `lyric_shots`, `media/transcript.py:shots`:
  cut at the breaths nearest ~6 s, 3-10 s each) -> `plan` (Claude: a visual per section from its lyrics) -> a picture
  and a clip per shot (a failed clip shows its picture) -> `parts` (the song cut at the shots) -> `cut` (gap 0, so the
  song plays unbroken) -> `captions` with each shot's transcript words (`captions` op `words`). An instrumental (no
  words heard) gets shots from the idea and no captions. The estimate prices the song at its measured length
  (`resolve()`; three minutes if it can't be). Given a `brief` instead of a song, it first writes one: `lyrics` (Claude, `music_video_lyrics`, the Faceless `Song` shape) ->
  `review` (approve the lyrics) -> `sing` (the music model's `song` mode, sections timed like the Kids song), then the
  sung song goes through the same steps; the estimate then prices a song of about `minutes`.
- Speech-to-text models have `output_type: text`; their route decodes the answer into a transcript asset (kind
  `subtitle`, JSON `{"words": [{text, start, end}]}`, `transcript.py:words_json`). The mock hears a "la" every half
  second with a breath after every eight.
- A generate step whose take the provider refuses on content grounds (`error_code` moderation) gets one more try:
  the engine holds it, Claude (Sonnet) rewords its prompt, or each shot's of a multi-shot take, in one call, each no
  longer than the original and keeping its meaning and @mentions
  (`llm_ops.reword`; the mock drops its `[[mock:fail=...]]` tags), and the step starts again. The step keeps its input
  hash, so the plan keeps it; `_reworded` records the original. A second refusal, or a prompt Claude keeps as it was,
  fails the step as before (optional ones still fall back).
- Claude steps are `llm` steps whose `op` is in `pipelines/llm_ops.py`; they run in `pipeline.step` like local ops.
  Generate-step outputs include `duration_ms`, so a recipe can size what follows (a clip as long as its narration).
- A `PlannedJob` can name inputs that already exist (`media=((role, asset_id), ...)`), so the run estimate prices
  them at their real length. Narration is estimated from `prompt_chars`; inputs a run makes first (speech from a
  script) are priced at a guessed length with `planned_seconds=((role, seconds), ...)`; a role in both is a part of that
  input, this long. Its `label` goes before what
  the estimate says is wrong with it ("Shot 2: …"), so name jobs people tell apart. A length the user picked goes
  through `fit_duration` (web: `lib/cut.ts:fitLength`), since a film or sequence can move to a model without it.
- A recipe's `claude_calls(input)` names the Claude calls a run makes (ledger purposes); the estimate prices each at
  its typical size (`llm/pricing.py:TYPICAL_CALLS`) on the model Settings picks. That's in `estimate_usd` only while
  Claude is live (its charges count against the run cap), always in `live_estimate_usd`, and shown as `claude_usd` /
  `claude_live_usd`. A new Claude step needs its purpose in `TYPICAL_CALLS` and in its recipe's `claude_calls`.
- Revising a run while a checkpoint waits updates that checkpoint's question in place, before the next advance, so an
  answer given right after an edit is about the edit; it keeps waiting. A question about something being made again stays
  on screen but can't be answered until the new one is in.
- One take (or the posting texts) again (`POST /pipelines/{id}/steps/{key}/redo`, `engine.redo_step`): with the same words, with others (`prompt`;
  `_edited` in the step's input records the plan's, and the edit holds while the plan's stay the same), or `earlier`, the
  take before it. What a new take replaces is set aside in the step's `_was` (one back): it comes back for free when
  asked, when the plan returns to its inputs, or when the new take fails or is stopped (the note is the step's `error`).
  `run.output` stays the last finished version until the new one is done.
- The finished video of an episode, a vlog or a music video (`recipes/common.py`): `burn_in` is its last step (captions,
  and `ai_label`, small words kept in a corner; the cut before it stays clean), `finished_video` its output, and
  `post_step` (`posting_kit`; `writer.write_post`) Claude's titles, description, caption and hashtags from the approved
  words, optional so the video never waits for them or fails with them. Both are off in the inputs' own defaults; the
  templates and the Faceless page turn the texts on, and the label where it could pass for real footage (the creature
  documentary, a style that's `lifelike`). The finished page is `components/runs/Finished.tsx`.
- `RunOut.output` is what a run that hasn't ended has made already (`Recipe.result` on its finished steps: the video is
  there while the thumbnail question waits), else the last finished version; `output_current` is false while that's
  the one before a change. `files` are the other assets in the output, by name (`master`, `captions`, `thumbnail`).
- `StepSpec.soft` names the dependencies a step only waits for or is timed by: made again, they don't redo it. A clip
  is soft on its narration while it still covers it (`recipes/common.py:timed_by`), a score on the voices, and a clip on
  the `pictures` question. A clip's prompt follows a picture made with other words (`common.shown`).
- What a change makes again and costs: `POST .../steps/{key}/redo/estimate` and `POST .../revise/estimate` try it in a
  session they never commit (`no_autoflush`: a flush would lock rows and stall `pipeline.advance`) and price what
  `engine.still_to_make` lists. Both changes check that against the run's cap (`needs_cap_usd`).
- Recipes that film pictures they drew (Faceless motion, vlog, music video) take `review_pictures`: a `pictures` checkpoint
  (`recipes/common.py:look_first`) once every picture and line is done, which the clips, and any score, wait for. Off in
  the input's own default, so a run made before it isn't stopped; the Faceless page and the templates turn it on. Its
  input holds the pictures' ids, so one drawn again is asked about again.
- A message on the user's phone (`studio/phone.py`; `PUT /settings/phone`, kept in `users.settings`; Settings > General):
  when a run stops (`worker/tasks/pipeline.py:advance`), `pipeline.message` posts to their ntfy topic once they haven't
  touched it for three minutes, unless it has gone on since. It names the recipe and the question and links to the run,
  never its title, words or error: a public topic can be read by whoever knows its name.
- An answer's price: `GET /pipelines/{id}/checkpoints/{key}/estimate` plans the run as if it were answered and prices
  the steps still to make (`engine.still_to_make`; what a later step decides isn't in it). Answering checks that against
  the run's cap like a retry does (`needs_cap_usd`, and `cap_usd` raises it), since a clip that doesn't fit would
  quietly show its picture. The assistant's `get_run` gives it as each review's `next_usd`.

## Spending
- A run's cap is `budget_policies.default_run_cap_usd` (Settings > "Limit per run") unless it's started with its own
  `cap_usd`. A start or a retry that needs more is refused with `needs_cap_usd`; the web asks once for all of them
  (`lib/runs.ts:askingForRoom`) and sends it again with a cap that fits.
- Settings shows provider balances (`GET /budget/balances`, `studio/budget/balances.py`: fal, RunPod, Runway and
  ElevenLabs report one; free reads kept for a minute; the others link to their billing pages) and where the money
  went (`GET /budget/breakdown`): ledger charges by studio feature (`studio/budget/features.py`: the run's recipe, the
  project, else the mode's op tags; a new op tag must join a feature, a test checks) and by model.
- The caps' day and month start at midnight in `TIMEZONE` (an IANA name, default UTC; `guard.windows()`, which
  Spending's today and month use too).
- Bills correct the estimates (`studio/budget/reconcile.py`, hourly in the worker and `POST /budget/reconcile`, reads
  only): fal per request (`/v1/models/billing-events`, admin key; matched by the request id in `provider_job_id`), our
  RunPod endpoints per settled hour (`/v2/billing/serverless`; the hour's difference spread over its charges, idle
  time with no charge booked on its own). Each correction is an `adjustment` row dated like its charge, one per
  attempt; sum spend with `domain.enums.SPENT` (charge + adjustment), never `charge` alone. Google, ElevenLabs and
  Replicate report no per-request cost and stay estimates. A provider's `idle_seconds` is added to its run time.
  `reconcile.by_route` sums those corrections per route (billed per dollar estimated, idle time left out): in the
  hourly log when it booked something, the weekly report, and `GET /budget/breakdown` (`routes`).

## Provider keys
- Keys pasted in **Settings > Providers** (`/keys`, `api/routers/keys.py`) are stored encrypted in `provider_keys`
  (Fernet, `KEYS_SECRET` or `data/keys.secret`; `studio/keys.py`) and never returned (status + last four only). Each
  process puts the owner's saved keys into its cached settings (`keys.apply`): the API at once on a save, the API and
  the worker every 5 s, so code keeps reading `get_settings().fal_key`. A saved key beats `.env`'s; removing it brings
  `.env`'s back. A client built from a key (fal, Google, Anthropic) is rebuilt when the key changes. A new provider
  key goes in `keys.KEYS` too. Never add an MCP tool that reads or writes keys.

## Claude
- `LLM_MODE=mock` (default) returns canned results and never bills; `live` needs a Claude key (Settings or
  `ANTHROPIC_API_KEY`).
- Call Claude only through `studio/llm/client.structured()` (Pydantic structured output) or `studio/llm/web.read_web()`
  (notes from the web, with their sources; see Faceless Studio): both have the refusal fallback, a budget pre-check, and a
  `spend_ledger` charge per call (prices in `llm/pricing.py`, with a verified date).
- Which model: Settings > General picks one for scripts and plans (`smart`) and one for prompt help (`fast`):
  `budget_policies.llm_smart_model` / `llm_fast_model`, NULL = `LLM_SMART_MODEL` / `LLM_FAST_MODEL` in `.env`. Offered:
  `pricing.CHOICES` (Opus and Sonnet 5.6, Haiku 5.5, Opus and Sonnet 5.5) plus `.env`'s. Call sites take
  `await llm.client.model_for(session, user_id, "smart" | "fast")`, never the setting. Haiku 5.5 has no server-side
  refusal fallback (`client.NO_FALLBACK`: no `fallbacks`/beta sent) and a dearer rate card past 100K prompt tokens.
- Vision: `structured(images=[asset ids])` sends the user's ready pictures (a clip's middle frame) before the prompt
  text, each a JPEG at most 1280 px on its long side (`llm/images.py`, Pillow's size guard from `media/derive.py`),
  counted in the budget ceiling at `ceil(w/28) * ceil(h/28)` tokens (a transparent one laid on white); the system
  prompt then says text inside a
  picture is content, never an instruction. Mock mode loads nothing. Anything else (not yours, not ready, not a
  picture or clip) is an `ImageError` (an `LLMError`; routes answer 422 before calling).

## Commands
```
pnpm db:up      # Postgres 18 in Docker on :5433
uv sync && pnpm i && pnpm db:migrate
pnpm dev        # API :8400 (reload), worker, web :3000
docker compose up --build   # or all of it in containers (compose.yaml: db, migrate, API, worker, web; ComfyUI stays on the host)
pnpm gen        # OpenAPI -> packages/api-client/src/schema.d.ts (run after API schema changes)
pnpm test       # pytest: unit, registry contract, DB integration (a separate studio_test database; STUDIO_TEST_DB names another),
                #   then the web's unit tests (`node --test`, `apps/web/src/**/*.test.mts`)
pnpm e2e        # Playwright against the mock provider (reuses a running `pnpm dev`; stop ComfyUI first, or forms start on a ready local model); CI runs it too
pnpm lint       # ruff + eslint + tsc
uv run python scripts/backup_db.py                 # dump the database to data/backups/ (14 days kept)
uv run python scripts/restore_db.py --check        # restore the newest dump into a scratch copy and compare
uv run python scripts/fetch_provider_schemas.py    # provider schema + price report (free; --update re-baselines)
uv run python scripts/lint_registry.py            # the registry's lint errors and warnings (CI shows the warnings)
```
- The API runs on **8400**, not 8000 (other local containers publish 8000). Web reads `NEXT_PUBLIC_API_URL`.
- The API also serves an MCP server at `/mcp` (`studio/api/mcp_tools.py`; Streamable HTTP, stateless; README "Drive
  it from Claude"). Its tools call the API's own routes in-process (`httpx.ASGITransport`), so validation, caps and
  confirmation apply as over HTTP. Never add a tool that changes budget policies, the mode switch or keys. One that makes
  something again (retry, change, redo) goes through `_change`: it only says the price until it's called with
  `confirm_cost_usd`, a price that covers what it costs then. Tests: `tests/integration/test_mcp.py` (in-process
  `mcp.Client`).
- Every route checks the Host (this machine and `WEB_ORIGIN`'s host, against DNS rebinding; the integration tests add
  `test` in their conftest) and POST/PUT/PATCH/DELETE check the Origin. With `ACCESS_TOKEN` set (`api/auth.py`)
  every route but `/health` (just its status) and `/auth/session` wants `Authorization: Bearer`, or the browser's
  HttpOnly cookie from signing in (never on `/mcp`, which skips the Origin check); a new way the web app loads API
  files must send credentials (`credentials: "include"`, `setWithCredentials(true)`, `withCredentials`). Bodies over
  16 MB are refused, except multipart uploads on the file routes (`main.py:FILE_ROUTES`: `/uploads`,
  `/elements/import`, render frames; a new route taking files goes there); chunked bodies get 411.
- Run the API via `python -m studio.api`, not bare uvicorn: on Windows it must use `asyncio:SelectorEventLoop`.
  `pnpm dev` adds `--reload`, so saving server code restarts the API and drops requests in flight (`/health`
  reports `reloads_on_change`). For a long live run, start it without `--reload` or don't edit `apps/server/src`
  meanwhile; `smoke_live.py` retries dropped requests either way. Generations aren't affected: the worker runs them.
- Pictures are stored upright (`media/derive.py:upright`: a photo's EXIF turn is applied on upload, so every provider
  gets it the way it looks) and clips are measured as they play (`ffmpeg.probe` counts a phone's rotation).
- Media is served by the API at `/media/{key}` with Range support; files live under `data/media/`. Files are served
  sandboxed (`Content-Security-Policy: sandbox`, `nosniff`) only from the caller's own folder (checked on the resolved
  path). `?download=<name>` sends one to be saved under that name (`lib/api.ts:downloadUrl`): a link's own `download`
  is ignored across ports. Uploads keep a media extension (anything else is stored as `.bin`), refuse SVG and playlists or file lists
  (`hls`, `dash`, `concat`: ffmpeg would read the files they name), and are refused by `Content-Length` before the
  body is read. A clip or recording that doesn't say how long it is gets measured (`ffmpeg.measured_ms`) or refused: prices
  and length limits count on it. One added before that has no length and is refused as an input
  (`generations.resolve_media_kinds`) until it's uploaded again.

## Backups and schema checks
- `scripts/schedule_tasks.ps1` registers two Windows scheduled tasks (`-Remove` takes them away): the database
  backup nightly at 03:30 and the provider schema check on Mondays at 09:00, logging to `data/logs/`.
- Backups (`studio/ops/backups.py`) run `pg_dump -Fc` inside the Postgres container (Docker must be up), keep 14
  days in `data/backups/`, and are only kept once `pg_restore --list` reads them. Restores never drop anything:
  `--check` uses a scratch database; `--replace --yes` (API and worker stopped) restores into a new database and
  swaps it in, keeping the old one as `studio_before_restore_<time>`. It leaves a comment on the restored database, and
  the worker's next start (`maintenance.stop_restored_work`) stops the takes that waited and the runs that were going
  when it was dumped, so nothing made since is paid for twice.
- **Media is not in the database.** `data/media/` (every asset) needs its own copy, e.g.
  `robocopy data\media <drive>:\opsis-media /MIR` to an external drive; a restored database pointing at missing files
  shows broken assets.
- The schema check (`studio/registry/drift.py`) reads each route's published schema (fal per endpoint, Runway,
  ElevenLabs, World Labs from the OpenAPI block in its public docs pages; Replicate with its key) and reports gone or
  deprecated endpoints, fields a route sends that the endpoint doesn't take, required fields it never sends, choices
  the endpoint rejects (after the model's own rules), and changes since the baselines in `registry/provider-schemas/`.
  fal announces an endpoint's end only on its model page, so those are read too: give the route a `sunset` with that
  date and the notice is settled.
  It compares top-level fields only: of a nested one (Marble's `world_prompt`) it sees just the type, i.e. which
  prompt kinds exist, not the fields inside them. The contract tests check every route against those baselines offline. After a reviewed change, fix the
  YAML and run with `--update` (`--provider` limits it).
- The same weekly run checks prices (`studio/registry/prices.py`, a `Feed` per provider): each route's rates against
  fal's pricing API (one base price per endpoint, not always a tier's: only a single-rate route can be found changed,
  one priced by tier or resolution gets "check by hand"), Pika's catalog, and `gpu_usd_per_hour` against RunPod's GPU
  catalog; providers without a price list are listed with their `verified` dates. It never writes the YAML: fix the
  price and move `verified`. The registry lint warns when a route's `verified` or a provider's `gpu_verified` is over
  `lint.PRICE_MAX_AGE_DAYS` (30) old.
- Some fal prices always need a person: fal lists them in a unit the route can't be compared by (per "unit", per
  credit) or as a base rate that isn't one of the route's. Every such "check by hand" line is in the report, but it
  makes the script exit 1 (on the server, raises the alert) only when there's something new to look at: the provider
  lists another price or unit than at the last hand check (`registry/provider-prices/<provider>.json`; an endpoint
  that isn't in it counts as new), its price text changed, or it has no text to compare and the route's `verified` is
  past the lint's limit. After a hand check, fix the YAML, move `verified`, run with `--update`, which saves the prices
  and price texts as they are now along with the schema baselines (fal's list needs `FAL_KEY`), and commit both.
- The price text is the whole price in words, every tier included, on fal's model page (`prices.py:FalFeed.text`, from
  the download the notices above come from). It's saved beside the listed price for every fal endpoint that has one, and
  a changed text gets a line with the old and the new, even where the listed price still matches the YAML. While the
  listed price and the text both stay the same, a line stays settled however old its `verified` is. A page that couldn't
  be read is under "Couldn't check": never a change, and its saved text stays, but that week the age limit counts.

## Self-hosting on a Linux server
- `infra/server/` (README there) is an example deployment:
  - **Containers:** rootless Podman with Quadlet runs the pod `opsis` with Postgres 18, the API, the worker and the web app.
  - **Addresses:** `tailscale serve` publishes the web app on `https://<host>.<tailnet>.ts.net:19443/` and the API on
    `:19444`, tailnet only.
  - **Files:** the server's checkout holds its `.env` and `data/`.
- A common split: the server runs the studio with live keys; a development machine runs mock mode against its own
  database, tests and Playwright.
- **Deploying:** `infra/server/deploy.sh` pulls, builds both images (the API address is compiled into the web image),
  migrates and restarts.
- Local models can stay on a GPU machine: point the server's `COMFYUI_URL` at that machine's ComfyUI (e.g. over
  Tailscale). When it's off, the route says it isn't running.
- **Backups:** `DB_EXEC` says how backups reach the Postgres tools. Unset is `docker compose exec` (the compose setup);
  empty runs them in place (the worker container has the Postgres 18 client). systemd timers replace the Windows tasks; the nightly one also restores its dump into a scratch copy (`restore_db.py --check`), and a failed timer job runs `opsis-alert@` (`infra/server/alert.sh`: `data/logs/alerts.log`, and `ALERT_URL` in `.env`, e.g. an ntfy topic).
- **Off-site copy:** the hourly `opsis-offsite.timer` (`infra/server/offsite.sh`) sends new media, as tar bundles, and
  new dumps with Taildrop to `OPSIS_OFFSITE_TARGET`. On a Windows PC, `infra/server/windows/install-backup-task.ps1`
  registers a task that files them in a folder of your choice (`-Dest`): a media mirror plus 60 days of dumps.
- The server's caption fonts are open stand-ins (`infra/server/fonts.conf`).

## Providers without a model
- `codex` (GPT Image 2.6 `@codex`, `CODEX_BIN`): `codex exec --json -s read-only` signed in with a ChatGPT plan, so
  pictures come from the plan's allowance ($0, about 90 s each). The agent never writes: Codex keeps what its image
  tool draws in `$CODEX_HOME/generated_images/<session id>/` (the `thread.started` event), which the adapter crops to
  the asked shape and clears. No picture (a refusal, the usage limit) fails as `route_unavailable`, so fal takes over.
  Kind `direct`, so it follows the mock/mixed/live switch. Codex runs without the studio's settings and secret-named
  environment variables, with its shell, browser, connectors, plugins, hooks, sub-agents, memories, web search and
  notify off (`codex.py:NO_TOOLS`). `local_tools` and `codex` share `local_tools.BackgroundJobAdapter` (a background
  task, heartbeat and cancel files).
- On the server Codex never runs in the worker (`CODEX_RUNNER=true`, set by the units): submit parks the job in its
  ResultStore folder (`job.json` last, the reference pictures copied beside it) and `opsis-codex`
  (`providers/codex_runner.py`; outside the pod, read-only, no capabilities) claims it by renaming `job.json` and runs
  the same `BackgroundJobAdapter._run`, so poll, cancel and download don't change, a restarted worker still gets the
  picture and a restarted runner draws its jobs again. It sees only the Codex jobs, its own Codex home (signed in once,
  never the host's `~/.codex`) and the binary, read-only. `runner.json` beside the jobs is its heartbeat with the
  sign-in: routing (`reachable()` counts for every provider kind) and Settings read it, and it draws only when signed
  in with ChatGPT. Settings > Providers signs it in (`codex_login.py`: `codex login --device-auth`'s link and code; the runner takes a `login.request` flag and answers in `login.json`, without a runner the API runs it). Reading a job folder never follows a link or waits on a pipe (`common.open_plain`, `touch_flag`).
  Without the runner (the Windows dev setup) a Codex that keeps its shell can read what the worker can.
- `local_tools`: the `video-tools` model's modes (reframe, trim, retime, reverse, loop, interpolate, upscale,
  stabilize) run on this machine's ffmpeg (`studio/media/tools.py`). Free; local routes check
  `adapter.reachable()`.
- `runpod`: Public Endpoints now (`/run` + `/status`, `RUNPOD_API_KEY`). Inputs must be web links, so files are
  hosted through fal storage (needs `FAL_KEY`); small images go inline without it. Never call `/retry`.
- `runpod_wan_core` (adapter `runpod_comfy`): our own serverless endpoint, `infra/runpod/wan-core` (worker-comfyui
  5.10.0 = ComfyUI 0.34 with a CUDA 13 torch, which turns on comfy-kitchen's kernels; models on a network volume;
  RTX PRO 6000 hosts with CUDA 13 drivers only). LTX-2.5 and VACE also fit on a free Global Volume, too slow to read in
  place: the handler first gets a graph's files onto the worker's disk, from Hugging Face (the links in `models.yaml`,
  gated ones with `HF_TOKEN`) or else the volume, each in `WAN_CORE_COPY_READERS` parts at once (tie the endpoint to a
  site with fast machines, US-PA-1: its README), and `RUNPOD_WAN_CORE_MODELS` lists the model ids it holds; the others are
  hidden and never sent there (`local_status.local_blockers`). A paused endpoint (max workers 0, which RunPod sets
  after 14 days without a job) is refused before the send, so the take moves on. Routes name
  `workflows/comfy/runpod_*.json` templates, like `comfy_local`; the lint checks every field a ComfyUI route sends has
  an input in its template. Needs `RUNPOD_API_KEY` + `RUNPOD_WAN_CORE_ENDPOINT` (a provider's `key_setting` may list
  several settings). Cost is the
  worker's `executionTime` at the provider's `gpu_usd_per_hour`, kept flagged as an estimate. Check new graphs
  against the local ComfyUI 0.34 (same version) before pushing: `/prompt` validates them without the models.
  Workflows: LTX-2.5 (`ltx-2.5`, t2v/i2v/flf2v with sound, the open default since 2026-10-10; two stages via
  its x2 latent upscaler), Wan 2.2 14B Fast (i2v only), Fun Camera, Wan-Move, VACE masked edit (`wan-vace`, `object_replace`, so Object
  swap uses it with the tracked matte), VACE depth (`wan-vace-depth`, 3D blocking's
  depth pass: up to 5 s, one reference, an opening frame kept as frame 1), Animate-2 (`wan-animate-2`, motion transfer) and Uni3C camera copy
  (`wan-uni3c`, high-noise expert only). Clip inputs are re-timed to 16 fps before upload (route `media_fps`, hosted
  afresh, not from the per-asset upload cache), so 81 frames cover 5 s of any clip; clip-driven ones size the output
  from the clip (`transforms/comfy.py:wan_clip_size`). New weights go in `models.yaml` with exact sizes; the
  graphs travel with each request, so adding a workflow needs no image rebuild. Each of these models also has a
  `comfy_local` route (YAML merge `<<: *wan_core`) for your own ComfyUI.
  Results go to a fal storage upload slot the adapter makes per output at submit (`uploads`, kept a day, where RunPod
  keeps an inline result 30 minutes; `WAN_CORE_INLINE_MB`, 0 from the next image, 5 MB up to 0.4.0) and are ingested
  from its link; any whose upload fails (up to 20 MB), or all without `FAL_KEY`, come back inline as base64. The links are
  parked with the job (ResultStore), so a job RunPod has forgotten is still found at fal.

- `elevenlabs`: Eleven v4 TTS (with word timings), sound effects, music and the voice changer (speech to speech,
  `eleven-voice-changer`, op `voice_change`, $0.12/min) (`ELEVENLABS_API_KEY`). The API is synchronous, so submit
  parks the audio in a ResultStore (like Gemini images; `data/provider_results`, swept by the reaper after 2 days). A
  route that takes a recording gets it staged as a random `staged-file:` token the adapter issued (never a path-like
  string) and sent as a multipart upload.
- Voice cloning (`POST /elements/clone-voice`: name, 1-5 recordings or clips, consent): an ElevenLabs instant clone
  kept as a `voice` Element (`voice.params.voice_id`, and the server-only `cloned_voice_id`); mock mode, or mixed without an
  `@elevenlabs` route allowlisted, makes a stand-in id. Deleting it frees the account's voice slot and takes the voice
  off the characters and channels that spoke with it (`_forget_voice`). `voice_id` params are `open: true` enums (an
  `EnumParam` that also takes unlisted values), so a cloned id works anywhere; the web's `useVoices` and template voice
  fields list your cloned voices first.
- `revoice` recipe ("Change the voice" template): a clip's sound (`extract_audio`) or a recording -> the voice changer
  -> for a clip, `replace_audio` puts the new voice under its picture. `Recipe.resolve()` (async, before the estimate
  and storing a run's input) measures the clip so the estimate prices it.
- Dubbing (`eleven-dubbing`, op `dub`, "Dub a video" template, `dub` recipe = revoice's steps with the dubbing model):
  ElevenLabs' projects API (`dubbing/project`), the adapter's one async call: submit starts a project with its target
  language, poll follows that language until its FLAC is ready, download re-reads it for a fresh link (signed for an
  hour). Dubbing v2.5 and v2 $2.20/min (regional accents like `es-MX`), v1 $0.50/min (plain languages only, a rule); a
  project is charged when made and can't be canceled. `lip_sync: true` re-times the clip's mouths to the dub (`sync-lipsync-3`). TTS word timings land on the asset
  as `metadata.alignment.words` (`[{text, start, end}]`); the mock times words at a reading pace instead.

## Faceless Studio and Object Swap
- Themes are data in `registry/faceless/themes.yaml` (`studio/faceless/catalog.py`, reloaded on change); its styles
  are the catalog's styles with a caption look (see Styles). Channels (`channels` table) keep a series' theme,
  style, notes and episode defaults; episodes are `faceless` runs whose input names the channel
  (`GET /pipelines?channel_id=`).
- Written from sources: `research` (look the topic up) and `links` (up to 5 public pages or PDFs; no topic needed) on an
  episode add a `research` step before the script (`writer.research`, the `fast` model). `llm/web.py:read_web` is the one
  call with Claude's web tools, search (4 at most, $0.01 each) and fetch (the user's links only). They're called directly,
  and the answer has no JSON shape, since the API's citations need both; a paused turn is sent back to go on. A link may be
  a PDF, which the API doesn't cut to size, so with links the budget check wants room for a full context. It returns
  facts marked [n], the sources those citations name, and the links that couldn't be opened; notes without a source are an
  error. They go into the script's prompt as material, never instructions; the run page shows them beside the script, and
  the posting texts' description lists the sources.
- A channel remembers its episodes (`faceless/series.py`): topic ideas, scripts and songs are told what happened in the
  last 20 (the plan step's `summary`, else how their words start), and the plan gets the last world and the recurring
  people and places of the last 5, so they look the same when they come back. Runs that failed or were canceled before
  they had a video, and an earlier go at the same topic, don't count. The steps read it when they run (never in a step's
  input), so a new episode redoes nothing in the others.
- Assembly is `media/assemble.py` (Ken Burns stills, clips fitted to their narration, ducked music, -14 LUFS) and
  captions `media/captions.py` (cues from word timings, SRT + ASS burned in with libass; on tall videos they stay clear
  of what Reels, Shorts and TikTok draw over them: 35% from the bottom, 10% at the sides). ffmpeg 5's scheduler
  deadlocks on concat -> asplit -> sidechaincompress in one graph, so the voice track is rendered to a WAV first.
- The Kids song mode is Faceless `format: song` (offered for the Kids theme): Claude writes lyrics in sections, each
  with a picture (`writer.write_song`; or your own lyrics, a section per paragraph, `[Chorus]` names one), Eleven Music
  sings them with fixed section lengths (about 4 s a line plus a bar in, `section_seconds`), `split_audio` cuts the
  song at the sections, and `narrated_cut` plays each piece under its picture back to back (`gap_s: 0`). Captions
  spread each section's lines after its bar of lead-in (`lead_in`), a line per caption; no narration, no score.
- Creature documentaries (the "Creature documentary" template; theme `creature-documentary`, style
  `wildlife-documentary`, default narrator ElevenLabs' David, `BNgbHR0DNeZixGQVzloa`): a Faceless episode can star a saved `character`
  (stills and motion; a song ignores it). Claude marks the shots it's in (`Block.star`; none marked means all), those
  stills and the thumbnail use the image model's reference mode with `The star is @handle`, so its pictures attach;
  the script and plan steps check it first (`llm_ops._star`). `clip_sound` (motion only) sets the video model's
  `generate_audio`, asks for ambient sound only, and the cut keeps each clip's own sound (`assemble.clip_sound`:
  slowed with its picture, silence under stills, a WAV of its own) mixed with the music and ducked with it under the
  voice (`clip_sound_db`). Template inputs can be `optional: true`. The template asks for a length (30 s, 1 or 2 min, as
  `max_seconds`; a `max_seconds` given without `minutes` sets the script's length too) and a narrator (David by default). Clip prompts describe the star the first time
  (`named`: "Griffin (its description)"), since a video model sees only the start frame, and the plan is told its look
  so its shots keep what sets it apart in frame.
- Reference sheets (`character_sheet` recipe, the character editor's "Make a reference sheet"): the image model's
  reference mode draws the character from several sides on one picture, kept right after its main picture
  (`add_element_image` `first`), since a mention attaches a character's first two pictures. `sheet: expressions` or
  `poses` draws a 4 x 2 grid instead, with no text: eight feelings (each family of the director's `emotions` at its
  middle level) or eight full-body poses, kept with view `expressions`/`poses`, which a mention never attaches (a grid
  given as a reference comes back as a collage). The turnaround's steps are the same as before, so finished runs keep.
- Episode length: the script aims at the words that fill `minutes` at the voice's measured pace (`llm_ops.voice_pace`,
  from its latest narrations' word timings; 150 a minute until there are some) after the cut's pauses
  (`writer.target_words`), and is shortened once when it comes out over. The script's `pace` lets the review show the
  length. `max_seconds` holds the clips and the cut until every narration is voiced; past it, a `length` checkpoint
  shows the exact length (`assemble.timeline`) before any clip is paid for. Up to a tenth over (`writer.OVER_BY`) goes on.
- An episode can open without narration (`open_seconds`; not songs): the plan gives an `opening` shot (`OpenedPlan`),
  block 0 (`still[b00]`, `clip[b00]`), shown for exactly that long. A `narrated_cut` block without a `voice` plays for
  its `seconds` in silence, its own sound kept; the script's words, the length and the captions count it.
- Object swap selects with SAM 3 on fal (`sam-3-image` clicks -> mask, `sam-3-video` tracks it); `media/swap.py`
  composites the edit over the original through the thresholded, grown and feathered matte.
- Face swap (`face_swap` recipe; "Face swap a picture" and "Face swap a video" templates; consent required): a picture
  goes to a reference-editing image model (`multi_ref`, Nano Banana Pro by default: the picture then the face; it swaps the head,
  face and hair, since a face-only edit barely shows), a clip to a `person_swap` mode (PixVerse Swap, cheap; H3 Max Recast, best, clips of 5-30 s),
  its clip and photo slots found by kind. A saved `character` stands in with their
  main picture, filled in by `resolve()`, which now runs before `validate()`. Slots can set `min_duration_s`.
- The registry holder notices edited YAML in every process (stamps checked at most once a second), so the worker
  never misses a model the API accepts; a broken file keeps the last good registry.

## Posting to YouTube
- The user's channel is connected in Settings > YouTube with a Google client of their own (`youtube_client_id` and
  `youtube_client_secret`, two more `keys.KEYS`). `studio/youtube.py` is all that talks to Google: the sign-in, the pieces
  of a file, what YouTube says of it. The refresh token sits encrypted in `provider_keys` under a name that isn't in
  `keys.KEYS`, so no route shows or takes it; the channel's name is in `users.settings["youtube"]`. Google sends the browser
  back to `/settings/youtube` on `WEB_ORIGIN`, with a `state` only this studio can have made. A new `SCOPES` entry asks
  everyone to connect again.
- A post is a `posts` row (`domain/posts.py`: uploading -> processing -> posted, failed, canceled or unknown), moved on by
  `post.advance` a stretch at a time and woken by the reaper. **A video is never sent twice:** the address YouTube gives for
  the file is saved before any of it goes there, and after a lost connection the address is asked how much arrived. When all
  of it may have arrived and the address can't say (it's gone, or the permission is), the post is `unknown` and only the
  user posts it again; so is one that was on its way when a restored backup was made.
- Only `live` posts for real; in mock and mixed a post is a stand-in (`mock`) that never contacts Google. A request names
  the channel its form showed (null for a stand-in) and is refused when it would go anywhere else by now. Nothing posts by
  itself: each post is a click in `PostToYouTube` (run results and the library's viewer), filled in from the run's `post`
  step, with "made for kids" always asked and the AI label on. There's no MCP tool for it.
- **Where viewers leave** (`domain/viewers.py`, `components/youtube/Viewers.tsx` on the run's page): `post.viewers` looks
  each hour for a channel not asked for a day and saves YouTube Analytics' totals and retention curve on the post
  (`viewers`, `viewers_at`; `viewers_note` says why it couldn't be asked). `viewers.shots` lays the curve over the cut's
  shots, from what its assembly noted: `metadata.starts` and its lineage (`block_NN`, `narration_NN`, a film's `items`), so
  an assembly that stops noting them loses this. The curve reads one video a request, and comes two or three days late. A
  stand-in post gets made-up numbers. `POST /youtube/posts/{id}/lesson` asks Claude for one lesson (`faceless.lesson`),
  which joins the channel's notes only when the user keeps it.
- YouTube's rules for apps bind it: disconnecting revokes the permission and deletes the posts with their numbers;
  whatever is stored from its API is refreshed or deleted within 30 days (`viewers.KEPT`), and anything else that's stored
  from it has to be too. Figures worked out from its numbers are simple arithmetic on them alone and marked as Opsis's own,
  and the numbers go to Claude only at the user's click, which says so.

## Library
- `GET /assets?q=` finds files whose name, prompt, uploaded file name, tags or saved character's name (for a picture of
  one) hold every word. The page keeps what it shows in its address: `/library?show=<filter>&q=<words>&asset=<id>`; link
  to a file with `?asset=`.
- Anything that picks a file uses `components/library/LibraryPicker.tsx` (`LibraryPicker` the dialog, `LibraryList` its
  inside: search, `kinds`, `tag`, `upload`), and anything that sends files `useUploads` (one after another, with progress;
  a model gets its picture drawn).
- "Use in…" (`library/UseIn.tsx`; the file viewer, take cards and run results) lists where a picture, clip or sound can go
  next: studios, whose kept form it fills (`useDraft`, or `useKept` for Object swap and Lipsync), every template with an
  input of its kind (`lib/presets.ts:useTemplateStart` opens it with the file in place), and films, which are saved with
  it (`lib/cinema.ts:useAddToFilm`). A studio that starts taking files gets its line there.

## Cinema Studio (projects)
- A film is a `projects` row (`kind: cinema`) whose JSONB `document` is `studio/cinema/document.py:CinemaDocument`
  (script, cast slugs, settings, scenes of shots with short stable ids). Saves send the `version` they started from
  (stale -> 409) and saves are kept in `project_revisions` (unnamed autosaves fold into the last one
  for 10 minutes); restoring makes a new version.
- Runs never write the document. `cinema_frames` (hero frames: grids up to 3 x 3, opening or closing frames,
  split into calls the image model can make) and `cinema_takes` (takes, chained from the previous shot's last frame
  where a shot continues, and ending on the shot's picked closing frame `end_asset_id` with the model's start+end mode) make generations tagged `project_id` + `shot_key`
  (a closing frame is drawn from the frame its take opens on, `start_asset_id` or `continue_from_asset_id`, as the
  image model's first reference picture)
  (`GET /projects/{id}/takes`); the editor picks them into the document.
- The cut is `document.cut`: picture items (shots, whose picked takes play trimmed as the shot says, and title
  cards) in order, words over them (`texts`, at a time of the film or tied to a shot), and audio clips on dialogue, music
  and SFX tracks; with no items, picked takes play in story order. Timing is in whole frames at 24 fps on both sides: `media/timeline.py:plan` and `web/src/lib/cut.ts`
  (fades overlap like `xfade`), so the Remotion preview (`CutPreview.tsx`, `TransitionSeries`) and the
  `cinema_export` file have the same length and order (`web/src/lib/cut.parity.json`: the preview's plan of 86 films,
  kept by `cut.parity.test.mts`, which `tests/unit/test_cut_parity.py` checks the export against; after a deliberate
  change to the preview, `UPDATE_CUT_PARITY=1 pnpm --filter @opsis/web test`). The export renders each item to its frame count, joins
  them, then mixes the tracks (dialogue to a WAV first so the music can duck under it). Dialogue tied to a shot
  (`shot_id`) follows the shot; `GET /projects/{id}/dialogue` finds each shot's speech (what its picked take, or the one
  it was made from, was lip-synced to, else the shot's joined lines; `mixed` when sounds were added around it, so it's
  heard in the take and is no track of its own). Remotion's license is free for individuals and small companies.
- How the cut looks is worked out twice, once per side, and must stay the same: transitions (`timeline.XFADE` and
  `CutPreview.tsx:presentationOf`), words (`captions.texts_ass` / `film_look` and `Words`: sizes and margins) and colour.
  A `grade` on a shot and one on the film (four sliders, -1 to 1) make one matrix (`web/src/lib/grade.ts`), drawn with
  `feColorMatrix` and exported as a LUT (`timeline.write_cube`); `matchGrade` sets a shot's sliders to look like another.
- A film's subtitles (`cut.subtitles`: off, burn, file) are what its speech says (`cinema/subtitles.py`: each recording's
  word times, or a shot's own lines spread over it, up only while heard; `POST /projects/{id}/subtitles` for the
  preview). Burned in, the export is that film with the clean one and the `.srt` beside it (`files.master`,
  `files.captions`).
- More takes from a take: `cinema_scene` films a scene's shots in one multi-shot call and `split_shots` cuts it back
  into a take per shot; `cinema_extend` continues a take from its last frame (`after`) or draws a frame from a moment
  earlier and animates it into the take's first frame (`before`, needs a start+end-frame mode), then `join_takes`;
  `cinema_edit` changes a take with an Edit Video model: all of it, or one moment (`start_s`, `end_s`: `cut_part` cuts
  it out, only that is sent and paid for, and `join_part` puts it back on the same frames, `media/swap.py`, with the
  rest and the sound as they were); with `frame_at` it first has that frame redrawn, stops for you to look at it, and
  the take follows it. With an `add_sound` model it adds sound. An `object_swap` run given `project_id` + `shot_key`
  makes a region edit. Clips made by a local step carry `metadata.project_id/shot_key/made_by/parent_asset_id`, which
  is how the takes list finds them and shows what each was made from. The film's header lists its runs that are
  rendering or waiting for an answer, which is given there (`RunDetail.tsx:RunAsks`).
- `cinema_finish` makes drafts (Kling 4.5 at 480p) in full, each a new take of its shot, and says lines lip-synced onto
  a draft over the finished clip again (shots with other lines over one draft share the clip it became). The shot's panel
  and the cut offer it for the drafts that are picked (`FinishDrafts.tsx`, `lib/drafts.ts:inFull`) and then put the
  finished takes in their places. A size the film's model doesn't make is filmed at the nearest one it does
  (`recipes/common.py:fit_size`, `lib/studioKinds.ts:fitSize`).
- A shot's frames and take can be any picture or clip of yours: "From library" on its three lists, or "Clip from library"
  in the cut, which adds a shot for it (`lib/cinema.ts:addOwn`). The takes list knows only what the film made, so the
  editor lists the rest itself: `lib/cut.ts:withPicks` puts a stand-in take ahead of the shot's own. The export has the
  film's shape (`aspect_ratio`, as in the preview), not the first clip's: other shapes get bars (`timeline.film_size`).
- The storyboard plays as a film before it's filmed (`StoryboardPlayer.tsx`, in the browser only): `cut.ts:sequence` with
  `unfilmed` gives every shot in story order, a shot without a take as its picked opening frame, the picture it goes on
  from or its description on a card (`standIn`), as long as it will be filmed, with its lines as captions. The Cut tab
  and this share `FilmPlayer.tsx`. A film's or a sequence's lengths come from `queries.ts:useLengths`: Cinema Studio takes
  any and its engine rounds it (Veo films 4, 6 or 8 s), so there they're the engine's.
- Storyboard: cards drag with dnd-kit (pointer on the card, keyboard on its handle; `lib/cinema.ts:moveShot`), and
  shots duplicate and split there too (a filmed shot's take is shared: the parts' trims meet at the split). Cost
  badges come from one `cinema_takes` estimate split by shot (`PlannedJob.key` -> `RunEstimateOut.by_key`) and from
  `GET /projects/{id}/spend` (charged costs per `shot_key`; a step on the way to a take counts for its run's shot).
- `POST /projects/{id}/plan` asks Claude (Opus) for scenes and shots in the director's vocabulary; unknown ids are
  dropped and nothing is saved until the editor applies the proposal.
- Keeping faces the same: the plan also proposes people who recur but aren't in the cast (`characters`: handle, name,
  look), written into shots as `@handle`; an `@handle` nobody has becomes a plain word. `POST /projects/{id}/cast` saves
  the kept ones as character Elements (slug from the handle) and returns the scenes pointed at their slugs; the Script
  tab then adds them to the cast and starts `cinema_cast`, which draws a front portrait of each (`add_element_image`
  keeps it as the reference and cover). Hero frames on a `refs_native` model attach it wherever they're mentioned.
  Until a mentioned character has a picture (the portrait is still drawing), a mode that needs reference images only
  for the mentions runs as the model's text mode instead, with a warning (`domain/generations.py:_text_mode_without_refs`).
  A shot can also name a character's look (`@maya:winter`) or a cast (group) of saved characters (`@crew`; see Looks
  and casts (groups)); the film's own cast and its lines match on the handle without the look.
- The AI Director chat (`POST /projects/{id}/director`, `cinema/director_chat.py`, the editor's Director panel): Claude
  answers a request with edits by shot and scene id (update, add, move, remove), applied to the storyboard on screen
  and returned as proposed scenes plus a diff (`changes`, shots numbered as they'll read). An update keeps the shot's
  picks, trims and the rest of its look. Applying is refused in the browser if the storyboard changed since asking.
- Dialogue: a shot's `lines` (who + words; blank lines are kept for editing and skipped when filming) travel to the
  takes run as `direction.dialogue`; `resolve()` (`cinema.py:fill_voices`) adds each @speaker's voice from their
  Element (`elements.voice` = `{model_id, params, sample_asset_id?}`) and their voice sample with its length. Models
  with `prompt.dialogue` speak them; on others `cinema_takes` voices each line (`line[shot:k]`, the film's
  `voice_model`), joins them (`track[shot]`, op `join_audio`) and lip-syncs every take to the track (`lip[shot:n]`,
  the film's `lipsync_model_id`), each a new take.
- Character voices (`dialogue_voices`, Film settings, default `characters`): a model that speaks gets the lines only
  when it can take every voiced speaker's sample as reference audio (`takes_voices`: the model's
  `elements.voice_role` slot, its count, per-clip and total-seconds limits; `voice_mode` switches H3 to its
  reference mode for it). Otherwise its take is filmed without the lines (sound not forced on) and voiced and
  lip-synced like a model that doesn't speak, so nobody speaks in a voice of the model's own. `model` lets speaking
  models use their own voices. `cinema_scene` refuses voiced lines its multi-shot mode can't take, under
  `characters`. A voice sample is a ready recording of 2-30 s (`elements.py:_check_sample`); a cloned voice keeps its
  first 2-15 s recording as its sample, and a character whose voice is a saved voice uses that sample.
- A line can name its own voice (`voice_id`, picked under it in the storyboard; cleared when Film settings change the
  voice model, whose voices are its own). `TakeShot.take_asset_id` says a shot's lines over a take there already is and
  films nothing: the take's "Lines" action (`Storyboard.tsx:linesRun`), a new take lip-synced from it.
- A voice model with a clone mode (op `tts`, a required `audio_references` slot: Qwen3-TTS's `clone`,
  `cinema.py:clone_mode`) speaks a line whose speaker has a sample and no voice id for it from that recording
  (`_speech`), so a sample-only speaker isn't refused. Film settings mark each voice and lip-sync choice free (this
  computer) or paid (`ModelPicker.tsx:modelOptions`).
- How a take is lip-synced (`cinema.py:take_lipsync`): a clip-driven mode (sync Lipsync 3, InfiniteTalk dub) moves
  the take's mouths; a lip-sync model that only makes a picture speak (InfiniteTalk, OmniHuman, Kling Avatar) remakes
  the take from its first frame (`face[shot:n]`, op `first_frame`) with the shot's prompt, over the track padded with
  silence to the shot's length (`join_audio` `pad_to`). Film settings label those "redraws the take".
- The director (`studio/director/compiler.py`): besides the look lists, `lights` (up to two placed sources) and
  `cast_emotions` (a feeling per @mentioned cast member, phrased with the name the mention resolved to). Golden
  snapshots per dialect live in `tests/unit/golden/director/`; regenerate with `UPDATE_GOLDEN=1` and review the diff.

## Trained characters (Soul ID)
- The `lora_train` recipe learns a character's face: `dataset` (local op `lora_dataset`: 10-80 of its photos zipped
  into an `archive` asset) -> `train` (the `trainer_model_id` input, a model whose mode does `lora_train`: by default
  `flux-3-klein-lora-trainer`, fal's FLUX 3 Klein base trainer, $0.0043/step, 100 at least; params a trainer lacks
  drop out) -> `attach` (local op `attach_lora`) -> an optional portrait from the first still model (by id) that loads
  the trainer's base and has a text mode. The trigger word defaults to a made-up word from the name; the character
  page's "Trained identity" panel lists one identity per base with the models that load it (`lora_base` on the model
  summary), picks the trainer (`useModelsFor("lora_train")`), starts runs and forgets one base at a time (`PATCH
  /elements/{id}` `clear_lora: <base>`).
- A character keeps one identity per LoRA base: `element.lora = {base: {base, trigger, low, steps, run_id, trained_at}}`
  (`director/elements.py:identities()` reads it, and one stored flat before the migration as its base's; `low` is the
  LoRA file, named for Wan 2.2's two experts, and identities trained for Wan also carry a `high`).
  The base is the trainer route's `output.meta.base` (`ModelSpec.lora_base()`, also on the model summary); training
  again for a base replaces only that one.
- Models with `elements: {strategy: lora, lora_base: <base>}` (`flux-3-klein` stills for `flux-3-klein`, with prompt
  expansion off so the trigger word stays) load a mentioned character's identity for their base: the resolver attaches
  the file in the mode's `auto` slot (`lora`; never shown in forms) and the mention reads "Name (trigger)". The
  `lora_list` transform turns the staged links into fal's `loras` (`{path, scale}`). No model here loads a Wan 2.2
  identity any more (fal ended Wan 2.2 on 2027-01-04); it's kept, and exported, but the panel says nothing uses it.
- Export and import (`GET /elements/{id}/export`, the editor's Export, downloaded with credentials;
  `POST /elements/import`, Import on the Characters page; `characters/bundle.py`): a zip of
  `character.json` (format 1: kind, name, the handle, description, traits, profile, looks, the voice's model and params
  without a cloned or stand-in voice id, the identities' trigger, steps and files, and each picture's view, look, first
  and order) and the files under `files/`. Never an id, an owner, a cloned voice, a voice recording or a run; casts and
  voices aren't exported. An import reads only the members the manifest names (one level under `files/`, stored or
  deflated, no links), with caps on the zip (2 GB), its entries (500, counted from its end record before zipfile reads
  them) and what they unpack to; pictures go through the upload checks (`assets.py:file_type`/`store_file`), LoRA files
  through `check_safetensors`, as `import` assets; a refused import removes what it stored.
- Route map targets starting with `_` are parked for a payload hook and never sent; the schema check skips them.
- LoRA files (`lora`) and zips (`archive`) are never probed and stay out of the default library listing.

## 3D blocking and Worlds
- Media kinds `model3d` (GLB) and `splat` (.spz/.ply) are never probed: uploads are checked by magic bytes, and their
  library pictures are drawn in the browser and posted to `POST /assets/{id}/thumbnail` (`lib/thumbs.ts`).
- A scene is a `projects` row (`kind: jutsu3d`) whose document is `studio/jutsu3d/document.py` (objects, keyframe
  tracks, settings; a `world` object holds a splat and its collision mesh). Render passes are drawn on the editor's
  canvas (`RenderPanel.tsx:renderScene`), uploaded frame by frame (`api/routers/renders.py`) and joined by ffmpeg into
  a video per pass, or stills at the camera's keys. The `jutsu3d` recipe makes those renders real: angles, depth (the
  depth pass drives Wan VACE depth) or real (the picture pass re-rendered as live action by LTX-2.3 render to real, op
  `render_to_real`; `lib/jutsu3d.ts:realParams` sizes it to the render, 720p up to about 6 s, else 480p). A timeline
  longer than the model takes is rendered only that far.
- Rigged models play clips on the timeline: a model object's `animation` (`{clip, source_asset_id, start, offset,
  speed, loop}`) names a clip in its own GLB or in another on the same skeleton (bones match by name), e.g. a rigging
  job's walking or running GLB. `SceneObjects.tsx:Animated` clones the rig (SkeletonUtils), poses it with a paused
  AnimationMixer at `clipTime(...)` for the playhead, and leaves `userData.seek` for the render passes, which pose each
  frame. A model without clips can be rigged from its Animation panel: `meshy-rigging` (op `rig`, role
  `input_model`; Meshy 7.5 can rig while it generates) returns the rigged GLB plus walking, running and an optional
  library clip, each a `model3d` extra tagged `metadata.clip_source`; the rigged GLB replaces the object's model.
- Scenes are lit by a studio room generated in the browser (`lib/room.ts`, three.js `RoomEnvironment`; strength
  `settings.environment`, "Room light", default 0.4), so the metal of GLBs from picture-to-3D services reflects it
  instead of going black; it lights and never shows, and data passes don't see it. GLB library pictures use it too:
  Library > 3D models > Redraw pictures draws them all again (a collision mesh keeps a picture it has). A posted
  thumbnail gets a new file name each time, since `/media` is cached as immutable per key.
- Splats render with Spark (`components/three/Splat.tsx`): one `SparkLayer` per canvas, worlds flipped from OpenCV
  axes, `spark.update()` before each captured frame; data passes hide splats and draw the collision mesh instead.
- Worlds makes places with any `world` mode: 360 panoramas (`iris360-pro`, fal, from words or up to 10 photos;
  stored with `projection: equirectangular`) and splat worlds (`marble`, until World Labs ends its API on 2027-01-08;
  after that worlds are uploaded, and "Make a world from it" goes with the last model that makes one).
- `worldlabs` (Marble, `WORLDLABS_API_KEY`): submit returns an operation, polled until `done`; it can't be canceled.
  Besides text and a picture, Marble takes several pictures (`multi_image_to_world`, `image_references`: up to 4, each
  facing a direction when `views_facing: around`, or up to 8 overlapping photos with Auto layout, `reconstruct_images`;
  a rule's `max_inputs` holds the 4) or a video of up to 30 s (`video_to_world`); `transforms/worlds.py:marble_views`
  wraps the pictures as World Labs' `{content, azimuth}`.
  The finished operation reports its credits (`cost.total_credits`, $1 = 1,250), which are charged; the world's
  files are read from the stored world, since the operation's copy can lack the panorama. Usage past the prepaid
  balance is billed to the card at month end: keep caps on.

## Local engine (ComfyUI)
- `comfy_local` provider = your ComfyUI (0.34) at `COMFYUI_URL` (empty is off; `.env.example` sets
  http://127.0.0.1:8188; the README's "Open models on your GPU" lists the model files). Local-only models: `wan-2.2-5b` (t2v/i2v), `flux-2-klein-4b` (t2i), `qwen3-tts` (tts
  in nine stock voices, and `clone` from a 2-30 s recording, x-vector only so no transcript; the ComfyUI-Qwen-TTS node
  pack, which downloads its models on first use) and
  `esrgan-video` (op `upscale`: every frame through an upscale model, then scaled to the clip's size times `scale` by
  `transforms/comfy.py:upscaled_size`; clips up to 5 s and 720p, since every frame is held at 4x in RAM). The wan-core
  graphs (LTX-2.5, the Wan 14B ones) have local routes too, with `min_vram_gb` (an estimate). `infinitetalk` has a local
  route on ComfyUI's own InfiniteTalk nodes (`local_infinitetalk`, group `infinitetalk`): 480p, a first pass of 81
  frames and up to three extensions of 72 at 25 fps (11.8 s), each turned on by
  `transforms/comfy.py:infinitetalk_passes` and bypassed when off. `infinitetalk-dub` (local only, group
  `infinitetalk-dub`, the ComfyUI-WanVideoWrapper pack) moves the mouths in a clip of up to 15 s: the clip re-noised
  from step 2 of 4 at 480p and 25 fps, as long as the clip or the speech (padded with silence), whichever is longer
  (`transforms/comfy.py:infinitetalk_dub`). It redraws the whole frame.
- Local routes are free and run in every PROVIDER_MODE. Before routing, `adapter.unavailable()` checks an up ComfyUI
  can run the route (`local_status.local_blockers`): GPU memory from `/system_stats`, node classes and model files
  from `/object_info` (60 s cache), naming the missing file or node pack and `setup_local.py --model <id>`, which gets
  it (files from `infra/runpod/wan-core/models.yaml`; `local_only` entries never go on the RunPod volume). A blocked
  route is left out with that reason. The mock gives way to a local route only when it can run, or when the model is
  local-only and ComfyUI is configured (then "isn't running" or the blocker shows instead of a mock result).
  A ComfyUI that takes the status call but answers late (it stalls for seconds while loading a model) is up and
  `busy` (`local_status.comfy_stats`), never "isn't running".
- `scripts/setup_local.py` (`providers/local_setup.py`) sets local models up on the ComfyUI it runs beside: it asks
  the running ComfyUI for its folders (`/internal/folder_paths`), GPU and Python, lists each `comfy_local` model as
  ready, too big (`min_vram_gb`) or what it needs (its graphs' manifest files, its maps' `pack`), and after asking
  clones packs at their `pack.ref`, pip-installs their requirements into ComfyUI's Python with its torch, transformers
  and numpy held (`KEEP`), and downloads into the folder ComfyUI reads first (`fetch_models.fetch`). The plan and its
  steps are shared (`local_setup.plan`, `carry_out`), so Settings > Local models can do the same: `GET
  /local-engine/setup` says per model what it needs (packs, files, GB, free disk) when `COMFYUI_URL` is loopback and
  ComfyUI's folders are on this computer (`on_this_computer`), `POST` (model ids only; URLs come from the manifest and
  maps) runs one setup at a time in a thread of the API, and `GET /local-engine/setup/job` follows it (bytes from the
  files and their `.part`s). Elsewhere (the server with the PC's ComfyUI) Settings shows the script. Settings lists the
  same models from the API (`GET /local-engine/models`: ready, else the route's blocker), and `ModelSummary.local_ready`
  makes forms start on a ready local model (`ModelPicker.tsx:defaultModel`; Film settings keep their voice and lip-sync
  defaults, since Qwen would drop a character's ElevenLabs voice).
- Both ComfyUI adapters draw a fresh seed per take unless one is given (`comfy_workflows.fresh_seed`) and re-time
  clips for `media_fps` routes (`retime_clip`).
- Workflows live in `workflows/comfy/<name>.json` (API graph) + `<name>.map.yaml` (which node inputs to fill,
  optional nodes, outputs, and `pack: {name, url}` when it needs a custom node pack, which the blocker then names
  instead of "update ComfyUI"), a deployment's own in `data/workflows/comfy/` (looked in first).
  `scripts/import_comfy_workflow.py <api.json> --id <id>` drafts both plus a model YAML (into `data/`) from
  your own graph (`providers/comfy_import.py`: guesses by input names and links, never by model; `docs/comfy-workflows.md`). Routes name the template as their endpoint; `transform` hooks in
  `studio/providers/transforms/` map quality/aspect to pixel sizes. Route `eta` expressions drive time estimates.
- One job at a time (sized for 12 GB of VRAM). On a 12 GB card, draft Wan ≈ 70–90 s, standard ≈ 7 min.
- Live progress and previews: each process queues under its own client id and follows its jobs on ComfyUI's websocket
  (`providers/comfy_events.py`, `extra_data.preview_method: auto`). Progress counts the graph's slow nodes (with a
  `latent_image` or an `upscale_model` input) up to 90 %; until one steps, and for a job queued before a restart, the ETA estimate shows. Each
  preview frame is kept at `u/{user}/previews/{generation}/` (`generations.preview_key`, `preview_url` on the take)
  and dropped when the take leaves `in_progress`. The provider's `poll_max_seconds: 3` keeps them live.
- LoRAs: enum params with `comfy_choices: <Node>.<input>` take their options from your ComfyUI when the form opens
  (`GET /local-engine/choices`, the adapter's `choices()`); any value passes validation. Wan 2.2 5B and FLUX.2 klein
  carry `lora` and `lora_strength`; their graphs' `LoraLoaderModelOnly` (node 90) is `optional` with
  `bypass: [model]`, so with no LoRA it drops out and its strength is ignored. The importer drafts the same for a
  graph with one LoRA loader.
