# Opsis — a Higgsfield-class AI video studio

## Context
The project started greenfield. Goal: a self-hosted AI video studio with Higgsfield's video
feature set — Create Video, Edit Video, Motion Control, Motion Transfer, Object Swap, Character Creation, World
Creation, Faceless Studio, Cinema Studio, 3D Jutsu (+ lipsync, effects, upscale…) — with access to the same model
families. Video features first; image/audio only where the video features need them.

Founding decisions:
- **Audience:** a single-user studio first; every row carries `user_id` and auth/credits/billing hooks exist for later.
- **Stack:** Next.js (TypeScript) web app + Python FastAPI API + Python worker.
- **Local GPU:** a 12 GB consumer GPU runs light helpers only; heavy open models → RunPod.
  A separately installed ComfyUI (v0.34, with Wan 2.2 TI2V-5B) is the opt-in local route. No other local model
  installs in this plan.
- **Model mix:** API-first (fal.ai aggregator + selected direct providers); open models on RunPod fill gaps.
- **Storage:** local disk + per-provider uploads (no cloud bucket), behind a storage interface so R2 can be added later.

## Research findings that shape the design (Oct 2026)
Full reports get saved to `docs/research/` in step 0 (feature catalog, commercial APIs and aggregators, open
models and RunPod, Higgsfield's live model catalog).
1. **Higgsfield is mostly an orchestration layer.** Its own IP is small: the DoP camera model, the Soul image
   family, Popcorn and Speak. Everything else is a third-party model in a picker, or a "studio" (workflow + preset
   UI + prompt-direction layer). Verified from their live catalog: *Cinema Studio 4.0 = Seedance 2.5's exact modes*
   (t2v, omni_reference, video_edit, video_extension) plus era, camera body, lens, aperture, pacing, genre,
   lighting and palette presets. Faceless Studio and Explainer are Gemini Omni clips plus Seed Audio narration in
   10 s blocks. 3D Jutsu is an agent-built 3D scene (GLB/Mixamo, cameras, timeline) exported to MP4 or GLB.
   **So we rebuild each studio as: a model registry + a director/prompt compiler + pipelines + good UIs.**
2. **Their model schema is our registry template:** `id, name, provider, output_type, parameters[{name, type,
   options, default, min, max}], media roles (start_image, end_image, image_references, video_references,
   audio_references, mask, input_video, input_audio), aspect_ratios, duration, tags`.
3. **Current flagships:**
   - Google: Veo 3.1 (Std/Fast/Lite) and Gemini Omni 1.1 Flash.
   - Kling: 3.0, 3.0 Omni (+ Omni Edit), 3.0 Turbo, Motion Control 3.0, Avatar 2.0.
   - ByteDance Seedance: 2.0 and 2.5 (4–30 s, up to 50 refs, edit, extension).
   - Others: MiniMax H3, Wan 3.0/2.7 (API-only), HappyHorse 1.1, FLUX 3 Video (+ Edit), LTX-2.5, Grok Imagine
     Video 1.5, Runway Gen-4.5 + Aleph 2.0 + Act-Two, Luma Ray 3.2 (+ Modify), PixVerse V6, Vidu Q3.
   - **Sora 2's API shut down on 2026-09-24, so it is excluded.**
4. **Access:**
   - fal.ai covers about 90% of the catalog at official prices for Veo and Kling, but roughly 2× for Seedance 2.5.
   - Runway's models are not on fal.
   - The same model costs different amounts per route (Seedance 2.5 720p: $0.23/s on Replicate vs $0.47/s on
     fal), so the registry supports **multiple routes per model** with cheapest-healthy routing and failover.
   - Higgsfield now sells its own API (open.higgsfield.ai: Soul 2, DoP, Genjutsu, Cinema Studio 4.0). It is an
     optional route for those exact models.
5. **Open weights on RunPod:**
   - The Wan 2.2 family is the Apache-2.0 backbone: Animate/Animate-2, VACE, Fun Camera/Control, Wan-Move,
     Uni3C, Phantom/MAGREF/Stand-In, InfiniteTalk, S2V.
   - Also useful: LTX-2.5 (native audio), SeedVR2/FlashVSR, Qwen-Image-Edit-2511, TRELLIS.2, ACE-Step,
     Qwen3-TTS/Chatterbox/Kokoro.
   - Estimated cost is about $0.07–0.30 per 5 s 720p clip on L40S/H100 flex workers.
   - A per-model `license` tier is tracked, because some popular tools are non-commercial (MMAudio, ProPainter,
     FLUX dev, InsightFace-based tools), territory-restricted (MiniMax H3), or capped (LTX: free under $10M revenue).
6. **Provider quirks:**
   - Veo deletes outputs after 2 days and Replicate after 1 hour, so every output is ingested to disk immediately.
   - RunPod worker-comfyui accepts 10 MB payloads (pass large inputs as URLs) and needs a handler patch to return
     VHS video outputs. Use queue-based endpoints and raise the 600 s timeout.
   - fal starts at 2 concurrent jobs.

## Feature → model matrix (initial routes; all swappable in the registry)
| Feature | What we build | Primary (API) | Open / RunPod |
|---|---|---|---|
| **Create Video** | t2v, i2v, first/last frame, multi-ref, multi-shot, extend; batch and compare across models | Veo 3.1, Omni 1.1, Kling 3.0/Omni/Turbo, Seedance 2.0/2.5, H3, Wan 3.0, HappyHorse, LTX-2.5, Grok 1.5, Gen-4.5, Ray 3.2, PixVerse V6, Vidu Q3 | Wan 2.2 A14B + Lightning, LTX-2.5 |
| **Motion Control** (camera) | 65-move camera library (DoP list: crash zoom, dolly zoom, bullet time, FPV, 360 orbit…), stack up to 3 moves, Mix; draw-to-video trajectories | Moves compiled per model dialect; DoP via Higgsfield API (optional) | Wan Fun Camera, Uni3C (copy camera from a ref video), Wan-Move/ATI, LTX camera LoRAs |
| **Motion Transfer** | character image + 3–30 s driving clip; orientation and background-source controls; driving-clip library | Kling Motion Control 3.0, Seedance 2.5 omni-ref with a video ref, Runway Act-Two, Genjutsu (optional) | Wan Animate-2, SCAIL |
| **Object Swap** | click-to-segment (SAM) → mask track → swap using ref images; object removal | Kling 3.0 Omni Edit, Seedance 2.5 edit + refs, Runway Aleph 2.0, Omni edit; SAM 3 on fal | Wan VACE + mask + ref, Wan Animate "mix", ROSE/VOID |
| **Edit Video** | instruction edits, restyle, relight/regrade, extend, reframe, upscale, FPS boost, background removal, video-to-audio | Kling Omni Edit, Aleph 2.0, Luma Modify, FLUX 3 Video Edit, Seedance edit/extend, Omni conversational edit, Topaz/ByteDance upscale | VACE, JoyAI-Video-Edit, SeedVR2/FlashVSR, RIFE |
| **Character Creation** | Elements library (character/location/prop/voice/style), trait builder (Soul Cast / AI Influencer style), character sheets, `@mentions` that attach refs automatically, optional LoRA ("Soul ID") | Nano Banana 3/Pro, Seedream 5.5, GPT Image 2.6, FLUX 3.1; fal LoRA trainers; ElevenLabs voice clone | Qwen-Image-Edit-2511; ai-toolkit / musubi-tuner on a RunPod pod |
| **World Creation** | location Elements, 360 panoramas, explorable Gaussian-splat worlds, multi-angle location shots, camera path → frames and camera-ref video | Iris360 Pro (panoramas), Nano Banana/Seedream (angles), World Labs Marble API (splats, until it ends on 2027-01-08) | HY-World 2.0 / WorldMirror (pod), panorama LoRAs |
| **Faceless Studio** | channel (style, voice and characters persisted) → topic/script → style anchor → asset roster → script and block plan → clips or narrated stills → voiceover → music → ffmpeg assembly → captions → thumbnail | Claude (script and plan), budget video tier (Seedance Mini, Kling Turbo, Omni Flash, Veo Lite), ElevenLabs v4 + music | Wan 2.2/LTX clips; Kokoro/Chatterbox, ACE-Step |
| **Cinema Studio** | project → scenes → shots storyboard; director panel (body, lens, focal, aperture, genre, era, tempo, emotion, lighting, palette, moves); hero-frame grid → animate; multi-shot; extend/edit; AI Director chat; timeline export | Seedance 2.5 by default (as Cinema Studio 4.0 does), Kling 3.0 multi-shot, Veo 3.1; stills via Nano Banana Pro / Seedream | Wan 2.2 + VACE |
| **3D Jutsu** | in-browser 3D blocking (primitives, mannequins, GLB, lights, cameras, timeline) → render beauty/depth passes → "angles" img2img → animate, or depth video → v2v | Seedream 5 / Nano Banana (angles), Tripo/Meshy/Hunyuan3D v3 (image→3D), any i2v or first/last-frame model | Wan VACE / Fun Control (depth), TRELLIS.2 |
| **Lipsync / avatars** | image or video + script or audio → talking video | Sync lipsync-3, Kling Avatar 2.0, OmniHuman 2, VEED Fabric 2.0, Veo 3.1 | InfiniteTalk, LatentSync |
| **Effects / presets** | one-click templates (model + prompt template + params + required inputs) | any | any |

## Architecture
```
Browser (Next.js :3000) ──REST──► FastAPI (:8400) ──procrastinate (Postgres queue)──► Worker (Python)
        ▲  SSE (pg LISTEN/NOTIFY)        │  serves /media/* (Range)                   ├─ provider adapters
        └────────────────────────────────┘                                            ├─ pipeline engine
   Postgres (Docker) = data + queue + events      Local disk media store              ├─ media ops (ffmpeg NVENC)
   Claude API (director, scripts, prompt enhance)  (data/media/…)                      └─ input staging per provider
```
- **Two building blocks only.**
  - A *Generation* is one model call on one route, run as a durable job.
  - A *Recipe run* is a DAG of generation, LLM, ffmpeg and human-checkpoint steps.
  - Every studio is a UI over these two.
- **Web:**
  - Framework and UI: Next.js App Router, React 19, strict TypeScript, Tailwind v4. Controls are hand-built on
    native elements (`components/ui/controls.tsx`), not a component library.
  - State and data: TanStack Query (server state), Zustand (+ zundo undo), forms generated from the registry, and
    a typed client via `openapi-typescript` + `openapi-fetch` (`packages/api-client`).
  - Studio components: dnd-kit (storyboard), React Three Fiber + drei (3D Jutsu), Spark (Gaussian splats),
    Remotion player and transitions (the Cut preview). Mentions, players and the mask and path editors are our own.
- **Server:**
  - One Python package, `studio`, with `api` and `worker` entrypoints, on Python 3.12 + uv.
  - Libraries: FastAPI, Pydantic v2, SQLAlchemy 2 (asyncpg), Alembic, **procrastinate** (Postgres-based queue, so
    no Redis; works on Windows), httpx, sse-starlette, plus fal-client, google-genai and anthropic (the other
    providers are called over plain HTTP).
  - Windows specifics: the worker uses a SelectorEventLoop, and ffmpeg calls go through `subprocess.run` in a thread.
- **Storage (local-first):**
  - `LocalDiskStorage` writes under `data/media/u/{user}/a/{asset}/…` (original, thumbnail, poster, filmstrip,
    proxy). FastAPI serves it with Range support.
  - An **InputStager** gives each provider its inputs in the form it accepts: fal storage upload, Google Files API
    or inline bytes, Runway/Replicate uploads or data URIs, RunPod base64 (≤10 MB) or a staged URL.
  - fal storage doubles as a generic public-URL host for providers that need a URL.
  - Staged uploads are cached in `asset_provider_uploads` (asset, provider, ref, expires_at), so the same input is
    never re-uploaded while its cached copy is still valid.
  - An `R2Storage` implementation can be added later without schema changes.

### Repo layout (pnpm workspace + uv)
```
apps/web/                         Next.js (routes: /create/{video,image}, /edit, /motion, /motion-transfer, /swap,
                                  /sequence, /characters, /worlds, /faceless, /cinema, /jutsu3d, /lipsync,
                                  /templates, /library, /runs, /settings)
apps/server/src/studio/           api/ (routers, mcp_tools), worker/ (tasks), db/ (models), domain/ (fsm, generations),
                                  registry/ (schema, loader, pricing, mapping, routing, lint, drift), providers/
                                  (base, fal, google_genai, runway, elevenlabs, replicate, pika, topview, worldlabs,
                                  runpod, runpod_comfy, comfy_local, local_tools, codex, mock), director/, llm/,
                                  pipelines/ (engine, recipes/), media/, storage/, budget/, cinema/, faceless/,
                                  jutsu3d/, characters/, ops/ (backups), keys.py
packages/api-client/              generated TS types and client
registry/{models,providers,director,presets,templates,styles,characters,faceless}/   the catalog (Pydantic-validated)
workflows/comfy/*.json + *.map.yaml                   ComfyUI API workflows + node-injection maps
compose.yaml                      everything in containers (db, migrate, API, worker, web)
infra/docker-compose.yml          postgres:18 for dev · infra/server/ (the self-hosted deployment) · infra/runpod/wan-core/
scripts/                          smoke_live.py, fetch_provider_schemas.py, lint_registry.py, backup_db.py, restore_db.py,
                                  setup_local.py, import_comfy_workflow.py
docs/research/                    research reports from this planning session
CLAUDE.md                         conventions + "how to add a model" checklist
```

## Core subsystems
1. **Model registry** (YAML, one file per model; Pydantic schema in `registry/schema.py`).
   - Entry kinds:
     - `model`: a real model.
     - `virtual`: a studio layer over base models, e.g. Cinema Studio wraps Seedance, Kling and Veo and adds
       director params.
   - Each entry lists modes with media slots (role, kinds, min/max, duration limits), typed params (enum, int,
     float, bool, seed, text, json, paths, with `visible_if` and ui hints), aspect ratios, durations, status, license
     tier, element strategy and camera support.
   - Each entry lists `routes[]`, each with provider, endpoints per mode, a param/media map plus transforms, a
     pricing basis (per output second, image, request, video token, 1k chars or GPU second, with a `verified`
     date) and `examples` that drive contract and smoke tests.
   - A route is the same weights through a different vendor. Quality tiers are separate params or models, so
     failover never changes quality.
   - API endpoints: `GET /registry` (ETag = hash), `GET /registry/models/{id}` and `POST /registry/estimate`.
   - The web renders the model picker and parameter forms dynamically. Every process notices edited registry YAML.
2. **Provider adapters** share one interface (`providers/base.py:ProviderAdapter`): `stage_inputs, submit, poll,
   cancel, download, reachable, unavailable, classify`.
   - Payloads are built from the YAML (`registry/mapping.py:build_payload`, plus transforms); adapters only do
     transport. A charge the provider reports comes back as `usage.cost_usd`.
   - Every model automatically gets a **`@mock` route** at $0. It generates ffmpeg test-pattern media at the exact
     requested duration, aspect and fps, simulates queue/progress, and injects failures via prompt tags.
   - `PROVIDER_MODE=mock|mixed|live` controls which routes are eligible; `mixed` uses `LIVE_ROUTE_ALLOWLIST`.
   - `LLM_MODE=mock` returns fixtures.
3. **Job lifecycle.** States: `draft → queued (or blocked_budget) → submitting →
   in_progress → ingesting → succeeded | failed | canceled | unknown`.
   - One `transition()` writes the status, a `job_events` row and `pg_notify` in a single transaction.
   - Tasks:
     - `gen.submit`: route selection, per-provider slot limits, budget reservation, staging inputs, submit.
     - `gen.poll`: one status call per run, then re-defers itself with backoff and jitter.
     - `gen.ingest`: idempotent download → disk, assets + lineage, ledger charge.
     - `asset.derive`: ffprobe, poster, thumbnail, filmstrip, proxy.
     - `maint.reap`: re-queues orphaned jobs.
   - Error classes:
     - Transient errors: retry.
     - Route unavailable: fail over, with a circuit breaker.
     - Invalid request, moderation, timeout: fail. Moderation does not fail over by default.
     - Ingest errors: retry the ingest only.
     - An ambiguous paid submit is **never auto-resubmitted** (it goes to `unknown`).
   - Idempotency keys exist at the request, attempt, asset and ledger levels.
4. **Spend guard.**
   - The estimate is shown on the Generate button.
   - Above a confirm threshold the API returns 409 and the UI shows a confirm modal.
   - The worker reserves spend under a `FOR UPDATE` lock against daily/monthly caps, then charges or releases.
   - Pipeline runs have per-run caps.
   - A global "live disabled" kill switch blocks all paid routes.
   - Claude calls go into the ledger too.
5. **Elements + director.**
   - A canonical `ShotSpec` (subjects, action, setting, camera, look, pacing, audio) is compiled by per-family
     **dialects** (veo, kling, seedance, runway, wan, nano-banana…) into the final prompt, native params and
     warnings.
   - Native controls (Wan Fun Camera, Uni3C trajectories) beat prompt phrases when the model has them.
   - Preset libraries (`registry/director/*.yaml`: camera moves, shot sizes, lenses, bodies, eras, lighting,
     palettes, genres, pacing) are data.
   - The Elements resolver picks a strategy per model: `refs_native` (attaches refs into the right roles, allocated
     by shot size), `keyframe_first` (pre-step generates a start frame from the refs), `lora`, or `text_only`.
   - Optional Claude enhancement is cached. The compiled prompt is stored on the job for reproducibility and shown
     in a "Compiled" tab; a raw mode bypasses the director.
6. **Pipeline engine** (~500 lines on procrastinate; no Temporal).
   - Recipes are Python planners (`llm`, `generate`, `local`, `checkpoint` steps).
   - Steps persist in `pipeline_runs/steps` with stable keys (e.g. `clip[b07]`) and input hashes, so an edited
     script only regenerates the changed blocks.
   - Checkpoints: approve or edit a script or lyrics, check a mask, pick a take or thumbnail, accept a length.
   - Pipelines never write project documents directly. They produce *takes*, which the user or an explicit step
     selects.
   - Recipes (`pipelines/recipes/`): sequence, compare, keyframe, faceless, vlog, music_video, talking_shot,
     object_swap, face_swap, revoice, dub, jutsu3d, lora_train, the character ones (character_sheet, character_look,
     character_photos, character_figure) and the Cinema ones (cinema_frames, cinema_takes, cinema_scene,
     cinema_extend, cinema_edit, cinema_cast, cinema_export).
7. **Claude usage.**
   - `claude-sonnet-5-6` (Settings' "fast" model): prompt enhancement, vision take-review, rewording refused prompts.
   - `claude-opus-5-6` (the "smart" model): scripts, shot plans, faceless briefs. Structured outputs via Pydantic.
   - Load the `claude-api` skill when implementing `llm/client.py`, to get the current SDK specifics right.

### Data model (Postgres 18, SQLAlchemy 2, Alembic; UUIDv7, timestamptz, USD as `numeric(12,6)`)
- **Users and budget:** `users`, `budget_policies`.
- **Assets:** `assets` (kind, status, source, storage_key, media facts, derivatives/metadata/provider_refs JSONB),
  `asset_lineage` (child, parent, relation: media role or derivation), `asset_provider_uploads`.
- **Elements:** `elements` (kind, slug for @mention, description, prompt fragments, voice/lora/looks/profile JSONB),
  `element_assets` (view: front, side, face_closeup…; `look`: a look's pictures), `element_members` (a cast's
  characters, in order).
- **Generations:** `generations` (model, mode, status, request/compiled/routing JSONB, estimated/actual cost,
  idempotency key, project_id + shot_key, pipeline_step_id, parent_generation_id for edit threads),
  `generation_attempts` (route, provider_job_id, scrubbed payload, cost basis, polling state), `job_events`.
- **Pipelines and projects:** `pipeline_runs`, `pipeline_steps`; `projects` (type, document JSONB, version for
  optimistic concurrency), `project_revisions`; `channels` (a Faceless series' defaults).
- **Spend, keys and health:** `budget_policies`; `spend_ledger` (append-only reservations, charges, releases and
  bill adjustments, Claude calls included); `provider_keys` (encrypted); `provider_route_health`.
- Presets and templates are registry YAML, not tables.
- **Columns vs JSONB:** anything filtered, joined, unique or state-driving is a column. Anything whose shape varies
  per model, provider or recipe is versioned JSONB with a Pydantic model.

### Prior work it builds on
- An earlier RunPod client (`/run` and status polling, terminal states, base64-video handling) → ported into the
  `runpod` adapter.
- Wan 2.2 / FLUX.2 ComfyUI workflows tuned for a 12 GB GPU → the first `workflows/comfy` templates (converted to API
  format). A ComfyUI at `127.0.0.1:8188` is the `comfy_local` target.
- Verified Seedance 2.5 per-route price notes → the first pricing entries.
- OpenMontage (AGPL-3.0) and MoneyPrinterTurbo: ideas only (staged pipelines, shot prompt layering). Copy no code.

## Phased roadmap (video-first; each phase ships something usable)

**Where it stands (2026-12-25).** The phases below were the plan; all of P0-P7 shipped, and P8's operations work
continues. Since the open-source release, work ships as versions: each `release/<x.y>` branch collects its PRs and
merges into `main` as one release. CLAUDE.md describes what the code does now; git history has the details.

| Release | Merged | What it brought |
|---|---|---|
| 0.7.0 (`release/0.7`, release PR open) | | From an idea to a posted video. Money and work that can't be lost; the pictures shown before the clips are paid for; any picture, clip or line made again on its own; a page for the finished video with its posting texts. Films finished in the editor: your own media, Kling 4.5 drafts, added sound, one-moment and one-frame edits, transitions, words, colour, subtitles, the storyboard played before filming. Phones and the keyboard. Episodes written from web research with sources, posting to YouTube, and where viewers leave. |
| 0.6.0 | 2026-12-23 (#163) | The newest models: Claude 5.6, Seedance 2.6, Kling 4.0, HappyWan, Nano Banana 3, GPT Image 2.6, Seedream 5.5, OmniHuman 2, Meshy 7.5. Iris360 panoramas and LTX-2.5 layout to render. Saved work keeps running when a model is replaced. Fixes from the 2026-12-23 analysis, every price checked again, all packages up to date. |
| 0.5.0 | 2026-12-23 (#149) | Images and characters: one catalog of picture styles, My styles, the character designer's vocabulary and starter characters, looks, casts, profiles, the likeness check, quick actions, trained identities per LoRA base, character export and import. Also the fixes from the 2026-12-07 platform audit and new models (Gemini Omni Flash 1.2, Wan 3.0, FLUX 3.1, Seedance 2.5 at 1080p and 4K). |
| 0.4.0 | 2026-11-17 (#127) | Settings in four tabs (General, Spending, Providers, Local models), Sign in with ChatGPT for Codex, local model Set up. |
| 0.3.0 | 2026-11-10 (#124) | Characters' voices in Cinema dialogue; local voices (Qwen3-TTS) and local lip-sync (InfiniteTalk, InfiniteTalk dub); `scripts/setup_local.py`. |
| 0.2.0 | 2026-11-04 (#117) | Codex in its own container, Kling 4.0 on Runway, your own models and workflows from `data/`, the ElevenLabs voice changer, price freshness checks, choosing a model's provider, the character designer's picture sets. |
| Open-source release | 2026-10-30 (#72) | Apache-2.0, README, NOTICE, CI. |
| Phases P0-P7 | 2026-10-06 to 10-29 | The roadmap below, built in mock mode first. |

**Dates to plan for:**
- **2026-12-31:** ElevenLabs' Default voices expire. The replacements must be deployed before then.
- **2027-01-04:** fal removes Wan 2.2 and VACE. 0.6 no longer uses them there.
- **2027-01-08:** World Labs ends the Marble API. Its successor, Atlas, is a separate API with its own account and
  five steps per world, so explorable worlds need a new adapter and recipe; panoramas keep working.
- **2027-02-08:** fal removes Hunyuan 3D 3.1, which hides itself that day.

**Next, once tried on a GPU:** the Apache 2.0 speed-up LoRA in the VACE graphs and RealESRGAN for the upscaler
(today's files are non-commercial), then ComfyUI 0.49 on the PC and in the `wan-core` image.

- **Step 0 — Handoff:**
  1. Save the research reports to `docs/research/`.
  2. Write `CLAUDE.md` (conventions, "add a model" checklist), the plan copy, `.gitignore`, `git init`.
- **P0 — Foundations:**
  - Scope: docker-compose Postgres; uv + pnpm workspace; Alembic baseline; local disk storage + streaming upload
    endpoint + Range media serving; registry schema/loader/lint with 3 models + mock routes; mock adapter; procrastinate
    submit/poll/ingest/derive + reaper; SSE hub; OpenAPI→TS codegen; Next.js shell (studio sidebar, registry-driven
    Create Video form, job tray, library grid).
  - *Ships:* the full create → progress → library loop at $0.
- **P1 — Create Video (live):**
  - Scope: fal, google_genai, runway and replicate adapters + input staging; t2v, i2v, first/last frame,
    multi-ref, multi-shot, extend (via `provider_refs`); routing, failover, circuit breaker; spend guard + confirm
    modal + spend page; keyframe images (Nano Banana 2/Pro, Seedream 5, GPT Image 2.5); "use last frame";
    compare-across-models.
  - *Ships:* our own Create Video across the flagship models.
- **P2 — Director, Elements, Presets:**
  - Scope: ShotSpec + dialects; camera-move library (65 moves, stackable) + looks; Elements library, `@mentions`,
    character-sheet flow + trait builder; keyframe-first pre-step; Claude enhance; effects/preset gallery;
    Cinema Studio virtual model.
- **P3 — Edit Video, Motion Transfer, Motion Control (open models):**
  - Scope: instruction edits (Aleph 2.0, Kling Omni Edit, Omni conversational, Luma Modify, FLUX 3 Video Edit,
    Seedance edit/extend); restyle, reframe, upscale, interpolate, background removal.
  - Scope: Kling Motion Control 3.0 UI + driving-clip library.
  - Scope: RunPod adapter, starting with public endpoints, then a custom `wan-core` worker-comfyui image (Wan 2.2 +
    Lightning + VACE + Fun Camera + Wan-Move + Uni3C + Animate-2; patched handler) and `post` (SeedVR2, RIFE);
    trajectory editor; `local_tools` ffmpeg ops; `comfy_local` adapter wired to the existing ComfyUI (opt-in).
- **P4 — Pipeline engine, Faceless Studio, Object Swap:**
  - Scope: engine + checkpoint UI; ElevenLabs TTS (with timestamps), SFX and music; ffmpeg assembly (NVENC with an
    x264 fallback); captions from the TTS alignment; thumbnails; Faceless (4 themes, 12 styles, motion-montage or
    narrated-stills modes, channels).
  - Scope: SAM mask editor (fal SAM 3) → `object_swap` recipe (mask tracking → Kling Omni Edit / Seedance edit /
    Aleph / VACE; optional maskedmerge so pixels outside the mask are untouched).
- **P5 — Cinema Studio:**
  - Scope: projects with revisions; script → shot plan (Opus); storyboard; director panel; hero-frame grid; batch
    takes + selection; continuity chaining; multi-shot scenes; extend/edit per shot; timeline (Remotion preview)
    → ffmpeg export.
- **P6 — Lipsync and avatars:**
  - Scope: Sync lipsync-3, OmniHuman 1.5, Kling Avatar 2.0, VEED Fabric, InfiniteTalk; `talking_shot`; dialogue
    on Cinema shots.
- **P7 — 3D Jutsu and World Creation:**
  - Scope: R3F editor (primitives, mannequins, GLB import, image→3D, lights, keyframed camera), render passes →
    angles → animate, or depth video → VACE.
  - Scope: panoramas, Marble API splat worlds + Spark viewer + camera-path renders shared with 3D Jutsu.
- **P8 — Local GPU, Soul ID, hardening (later):**
  - Scope: LoRA training; nightly `pg_dump`; auth hook; R2 storage option. (A local gpu-worker for SAM 2, DWPose,
    depth, WhisperX, Kokoro/Chatterbox and RIFE was dropped: hosted routes, ffmpeg and ComfyUI cover them.)

## Verification
- **Unit tests:** state-machine table, pricing (hypothesis: never negative, monotonic in duration), param mapping,
  routing/failover, pipeline engine (DAG expansion, stale invalidation, resume after crash using procrastinate's
  in-memory connector), director dialect golden snapshots.
- **Contract tests:** generated from each registry entry's `examples` (payload validates against snapshotted provider
  schemas, constraints respected, estimate within the expected range). Registry lint: unique ids, known providers,
  `shutdown` models (e.g. Sora 2) have no enabled routes, every mode has a route.
- **Adapter tests:** faked HTTP answers per provider (submit → queued → running → done, plus 429, moderation, 400).
- **E2E at $0:** Playwright flows for every studio against mock providers and mock LLM, with real ffmpeg on mock
  clips and ffprobe assertions on duration and audio.
- **Live smoke:** `scripts/smoke_live.py --cap 3.00 --confirm-spend` runs the cheapest `smoke: true` example per
  enabled route, stops at the cap, and writes a report. Run it at the end of every phase.
- **Manual:** run web + API + worker locally (browser pane preview) and exercise each studio end to end.

## Accounts and keys (added when a phase needs them)
- P1: fal.ai, Google Gemini API, Anthropic, Runway (and optionally Replicate).
- P4: ElevenLabs.
- P3: RunPod.
- Optional: OpenRouter, Higgsfield API (DoP, Genjutsu, Soul), World Labs (Marble, ends 2027-01-08), Kling direct, BytePlus.

## Risks and mitigations
- **Provider churn** (Sora-style shutdowns, promo pricing): registry routes with `status` and `verified` prices;
  failover; weekly provider-schema drift check.
- **API spend:** mock-first development, estimates and confirm-before-run, reservations and caps, a kill switch,
  no automatic resubmit of ambiguous submits.
- **Output expiry:** ingest immediately; ingest retries are separate from generation retries.
- **Local storage limits** (no public URLs, RunPod output size): InputStager plus fal storage as the URL host;
  small RunPod outputs inline as base64, big wan-core ones put in a per-job fal upload slot; add the R2
  implementation if limits bite.
- **Windows async quirks:** SelectorEventLoop for the worker; threaded subprocess calls for ffmpeg.
- **Policy limits** (Seedance blocks real faces in refs; Veo person-generation rules): per-model capability flags
  with fallbacks.
- **Scope** (about a dozen studios): only two building blocks, thin studio UIs, the registry as the main extension
  point, and a phase order that ships usable features each step.
