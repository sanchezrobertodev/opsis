# Opsis on a Linux server (example deployment)

An example of running the studio on an always-on Linux server: rootless Podman with Quadlet units, systemd user
timers, and `tailscale serve` for HTTPS on your tailnet. Adapt the ports, memory caps and paths to your machine.
Generation runs in the cloud as it does on a desktop. Local models can stay on a GPU machine: point `COMFYUI_URL`
in the server's `.env` at that machine's ComfyUI (over Tailscale, for example).

| Piece | Container | Where | Memory cap |
|---|---|---|---|
| Database | `opsis-postgres` (Postgres 18, volume `ams-pgdata`) | inside the pod only | 512 MB |
| API | `opsis-api` (image `opsis-server`) | 127.0.0.1:8097 -> https://<host>.<tailnet>.ts.net:19444 | 768 MB |
| Worker | `opsis-worker` (image `opsis-server`) | none | 1.5 GB |
| Web app | `opsis-web` (image `opsis-web`, standalone Next.js) | 127.0.0.1:8096 -> https://<host>.<tailnet>.ts.net:19443 | 512 MB |
| Codex runner | `opsis-codex` (image `opsis-server`) | none, outside the pod | 1 GB |

- **Pod:** the first four run in the pod `opsis`, so they reach each other on localhost. The Codex runner doesn't
  (see [GPT Image through your ChatGPT plan](#gpt-image-through-your-chatgpt-plan)).
- **Files:** the units run from your checkout of this repository. Its `.env` (mode 600, never committed) holds the
  keys and modes, and its `data/` (media, backups, logs, reports) is bind-mounted into the API and worker at `/app/data`.
  Keys pasted in Settings are encrypted with `data/keys.secret` (or `KEYS_SECRET`); the off-site copy doesn't send it,
  so keep your own copy, or be ready to paste the keys again after a restore.
- **Access token:** put `ACCESS_TOKEN=` (see `.env.example`) in the `.env`, so the rest of the tailnet sees a sign-in
  instead of the studio. Each browser signs in once; MCP clients send it as a header (README, "Drive it from
  Claude"). `deploy.sh` warns while it's unset.
- **Settings the units fill in:** the database address, `WEB_ORIGIN` (CORS) and `DB_EXEC=` (backups run the
  Postgres 18 client in the worker container). These win over the `.env`.
- **Building:** `opsis-server` is Python 3.12, uv, Debian's ffmpeg (x264, libass) and the PGDG Postgres 18 client.
  Caption fonts are open stand-ins mapped in `fonts.conf`, so Georgia, Impact and Trebuchet captions look a little
  different than on Windows.
- **Web address:** the browser calls the API at the address compiled into `opsis-web`
  (`NEXT_PUBLIC_API_URL`), so moving the API to another address needs a rebuild (`deploy.sh` does it).

## Deploy
`infra/server/deploy.sh` (run it from anywhere, or from a dashboard button) does the following:
1. Pulls the code.
2. Waits for memory: it needs 3 GB free, and no Ollama model loading if Ollama runs on the same host
   (`OLLAMA_URL` in `.env`, default `http://127.0.0.1:11434`).
3. Builds both images as `:next`, pulling newer base images and, once a week, Debian's security updates (ffmpeg
   reads every upload). It also pulls the newest Postgres 18.
4. Installs the Quadlet units and timers. A server set up before the rename to Opsis ran them as `ams-*` in the pod
   `ams`: the first deploy stops and removes those and their images, and the database keeps its volume.
5. Restarts Postgres if its image changed, dumps the database to `data/backups/`, then migrates it. If either step
   fails it stops there, and the studio keeps running what it ran.
6. Makes the new images `:latest`, keeping the ones they replace as `:previous`.
7. Restarts the Codex runner, API, worker and web app.
8. Sets the two `tailscale serve` ports.
9. Checks health, and that the worker stays up for 30 s (the API answers even while the worker crash-loops).

## Timers
- `opsis-backup.timer`: nightly at 03:30, `scripts/backup_db.py` in the worker container. Dumps go to
  `data/backups/` (14 days kept) and the log to `data/logs/backup.log`. Each new dump is then restored into a scratch
  copy and compared with the live database (`restore_db.py --check`), so a dump that can't be restored fails that night.
- `opsis-schema-check.timer`: Mondays at 09:00, `scripts/fetch_provider_schemas.py`. The report (schemas, prices,
  estimates against bills) goes to `data/reports/`.

- `opsis-offsite.timer`: hourly, `offsite.sh`. It sends what's new to another device with Taildrop
  (`OPSIS_OFFSITE_TARGET` in `.env`: that device's Tailscale name; empty turns it off).
  - **What it sends:** media written since the last run, as one `opsis-media-<time>.tar`; and each new dump, as
    `opsis-studio-<time>.dump`.
  - **A failed send** waits in `data/offsite/outbox/` and is tried again next hour. Once anything has waited 48 h, the
    unit fails, so a monitor that watches failed units shows it. The log is `data/logs/offsite.log`.

Run any of them by hand: `systemctl --user start opsis-backup.service`.

**When one fails** (or runs past its time limit: 1 h for the backup, 4 h for the off-site copy, 20 min for the schema
check, which also fails when its report needs a look), `opsis-alert@.service` runs `alert.sh`. It adds a line to
`data/logs/alerts.log` and, with `ALERT_URL` set in `.env`, posts it there: an [ntfy](https://ntfy.sh) topic
(`https://ntfy.sh/<a topic name no one would guess>`, read on your phone with the ntfy app) or anything else that takes
a plain-text POST. A unit that keeps failing is posted once every 12 hours. Try it with
`systemctl --user start opsis-alert@test.service`.

## Off-site copy on a Windows PC
- **Setup, once:** on the PC that receives the Taildrop files, run
  `powershell -ExecutionPolicy Bypass -File infra\server\windows\install-backup-task.ps1 -Dest <backup folder>`.
  It registers the task that files the backups away while you're signed in.
- **What the task does:** it runs `windows\collect-backups.ps1`, which takes what Taildrop left in Downloads.
  - **Media bundles:** each is checked to read to the end, then extracted into `<backup folder>\media`, a mirror of
    `data/media` that never deletes anything.
  - **Dumps:** they go to `<backup folder>\db`, and the last 60 days are kept.
  - **Log:** `<backup folder>\collect.log`.
- **To restore:** copy the mirror back over the server's `data/media` and put a dump in `data/backups`, then follow
  "Restoring the database" below.

## Restoring the database
In the checkout, stop everything that uses the database (the backup timer too: its job would start the worker),
make the dump the live database, bring it up to this version's schema, and start again:
```
systemctl --user stop opsis-web opsis-api opsis-worker opsis-codex opsis-backup.timer
podman run --rm --pod opsis --tz=local -e DATABASE_URL=postgresql+asyncpg://studio:studio@127.0.0.1:5432/studio \
  -e PGHOST=127.0.0.1 -e PGPASSWORD=studio -e DB_EXEC= -v "$PWD/data:/app/data:z" localhost/opsis-server:latest \
  python scripts/restore_db.py --replace --file data/backups/<dump> --yes
podman run --rm --pod opsis --env-file .env -e DATABASE_URL=postgresql+asyncpg://studio:studio@127.0.0.1:5432/studio \
  -w /app/apps/server localhost/opsis-server:latest alembic upgrade head
systemctl --user start opsis-worker opsis-api opsis-web opsis-codex opsis-backup.timer
```
What was waiting or running when the dump was made is stopped as the worker starts: most of it has been made, and paid
for, since. Those takes and runs say so; check your provider's page or the media folder, then retry only what's missing.
The database it replaces is kept as `studio_before_restore_<time>` until you drop it. A dump made by a newer version
than the image can't be migrated down (alembic can't find its revision): deploy that version, or roll back below.

## Rolling back a deploy
`deploy.sh` keeps the images it replaced as `:previous` and dumps the database just before migrating. To go back:
```
systemctl --user stop opsis-web opsis-api opsis-worker opsis-codex opsis-backup.timer
podman tag localhost/opsis-server:previous localhost/opsis-server:latest
podman tag localhost/opsis-web:previous localhost/opsis-web:latest
```
If that deploy migrated the database (its output shows `Running upgrade`), the old code can't read the new schema:
restore the dump it made just before migrating (in `data/backups/`, named by the time of that deploy) with the
`restore_db.py` command above, skipping `alembic upgrade`. Runs and spend recorded since are lost. Then start
everything again (the last line above). The next deploy builds the checked-out code again, so deploy once the fix is
merged.

## GPT Image through your ChatGPT plan
With `CODEX_BIN` set in `.env` (the standalone install: `/home/<you>/.codex/packages/standalone/current/bin/codex`,
the only path the runner can see), GPT Image draws from your ChatGPT plan through the Codex CLI. The runner's unit takes
it from `.env` when `deploy.sh` installs the units, so after setting or changing it run `NO_PULL=1 infra/server/deploy.sh`
rather than only restarting. Codex can read files whatever it's told, so it never runs
in the worker: the worker leaves each job in `data/provider_results/codex/` and `opsis-codex` draws it.
- **What it sees:** those jobs, its own Codex home `~/.local/share/opsis/codex-home` (its sign-in and sessions) and
  `~/.codex/packages` (the binary), read-only. Not your `~/.codex` with its sessions, plugins and MCP servers, nor
  `.env`, the keys, media, backups or the database. It runs read-only with no capabilities, outside the pod.
- **Sign it in once**, with the ChatGPT account whose plan should pay: **Sign in with ChatGPT** on the Codex row in
  Settings > Providers asks the runner to sign in and shows the link and one-time code to open on any device. The
  same from a shell:
  ```
  podman exec -it opsis-codex /home/<you>/.codex/packages/standalone/current/bin/codex login --device-auth
  ```
  Until it's signed in with ChatGPT (an API key would bill per picture, outside the studio's caps), Settings says so
  and GPT Image goes to fal.
- **Checks:** Settings > Providers shows Codex as Ready. `journalctl --user -u opsis-codex` logs each job it
  draws.

## Your own models and workflows

Put them in the checkout's `data/registry/` (model, preset and template YAML, laid out like `registry/`) and
`data/workflows/comfy/` (ComfyUI graphs). They're in the bind-mounted `data/`, so the API and the worker load them
within a second, with no rebuild or deploy, and a `git pull` never conflicts with them. `scripts/import_comfy_workflow.py`
writes there, and the README's "Add a hosted model" walks through a hosted one. Errors in them show in `/health`
while the studio runs on the built-ins. The off-site copy doesn't send these folders: keep your own copy.

## Day to day
```
systemctl --user status opsis-api opsis-worker opsis-web opsis-postgres opsis-codex
journalctl --user -u opsis-worker -f
podman exec opsis-worker python scripts/restore_db.py --check     # restore the newest dump into a scratch copy
systemd-cgtop                                                    # memory per container during a render
```
