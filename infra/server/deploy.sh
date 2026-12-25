#!/usr/bin/env bash
# Deploys Opsis on a Linux server (rootless Podman, Quadlet; see infra/server/README.md).
# Run from anywhere: <checkout>/infra/server/deploy.sh   (or from a dashboard's deploy button)
#   NO_PULL=1   deploy what's checked out without `git pull`
#   FORCE=1     build even when memory is short (see wait_for_memory)
set -euo pipefail
APP_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)"
HERE="$APP_DIR/infra/server"
UNIT_DIR="$HOME/.config/containers/systemd"
USER_UNIT_DIR="$HOME/.config/systemd/user"
WEB_PORT="${WEB_PORT:-8096}"
API_PORT="${API_PORT:-8097}"
WEB_HTTPS="${WEB_HTTPS:-19443}"
API_HTTPS="${API_HTTPS:-19444}"
cd "$APP_DIR"

host="${TS_HOST:-$(tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')}"
WEB_ORIGIN="https://$host:$WEB_HTTPS"
API_URL="https://$host:$API_HTTPS"

if [ ! -f .env ]; then
  echo "no .env in $APP_DIR: copy the studio's .env here (chmod 600) and run again"; exit 1
fi
chmod 600 .env
# opsis-codex mounts the Codex jobs, its own Codex home and ~/.codex/packages, and draws with the CODEX_BIN that .env
# names (empty: it stays off)
mkdir -p data/media data/backups data/logs data/reports data/provider_results/codex "$HOME/.codex/packages" \
  "$HOME/.local/share/opsis/codex-home"
chmod 700 "$HOME/.local/share/opsis/codex-home"
CODEX_BIN="$(sed -n 's/^CODEX_BIN=//p' .env | tail -1)"

if [ "${NO_PULL:-0}" != 1 ] && [ -d .git ]; then
  before="$(git rev-parse HEAD)"
  git pull --ff-only
  if [ "$(git rev-parse HEAD)" != "$before" ]; then
    # bash keeps executing the copy of this script it already opened: run the new one
    exec env NO_PULL=1 "$HERE/deploy.sh" "$@"
  fi
fi

# Building the web app takes 2-3 GB for a minute or two. On a small server, a big pull while Ollama loads a model can
# run it out of memory, so wait (up to 10 minutes) for 3 GB free and no model loading. OLLAMA_URL (environment or
# .env) is where an Ollama on this host answers; nothing answering there counts as no model loading.
OLLAMA_URL="${OLLAMA_URL:-$(sed -n 's/^OLLAMA_URL=//p' .env | tail -1)}"
OLLAMA_URL="${OLLAMA_URL:-http://127.0.0.1:11434}"
wait_for_memory() {
  for _ in $(seq 1 60); do
    avail_kb="$(awk '/MemAvailable/ {print $2}' /proc/meminfo)"
    loading="$(curl -fsS --max-time 3 "$OLLAMA_URL/api/ps" 2>/dev/null | grep -c '"expires_at"' || true)"
    if [ "$avail_kb" -ge 3000000 ] && [ "${loading:-0}" = 0 ]; then return 0; fi
    echo "==> waiting: $((avail_kb / 1024)) MB free, Ollama models loaded: ${loading:-0}"
    sleep 10
  done
  [ "${FORCE:-0}" = 1 ] && return 0
  echo "still short of memory after 10 minutes; stop something or run with FORCE=1"; exit 1
}
wait_for_memory

# New images are built as :next and become :latest (what the units run) only once the database is migrated. The ones
# they replace are kept as :previous, to roll back to (README.md, "Rolling back"). --pull=newer and APT_REFRESH (the
# week) bring in base-image and Debian security fixes (ffmpeg reads every upload) without a full rebuild every time.
echo "==> building images (API address $API_URL)"
podman build -q --pull=newer --build-arg APT_REFRESH="$(date +%G-%V)" -t localhost/opsis-server:next \
  -f "$HERE/Containerfile.server" --ignorefile .dockerignore .
podman build -q --pull=newer -t localhost/opsis-web:next -f "$HERE/Containerfile.web" --ignorefile .dockerignore \
  --build-arg NEXT_PUBLIC_API_URL="$API_URL" .
podman pull -q docker.io/library/postgres:18 >/dev/null \
  || echo "==> couldn't check for a newer Postgres 18; keeping this one"  # minor releases of 18 only

# Before the rename to Opsis the pod and its units were called ams. Stop and remove those, so the new pod can take
# the ports; the database volume keeps its old name (opsis-pgdata.volume), so the data stays.
if [ -e "$UNIT_DIR/ams.pod" ]; then
  echo "==> replacing the ams units with opsis ones"
  systemctl --user disable --now ams-backup.timer ams-schema-check.timer ams-offsite.timer >/dev/null 2>&1 || true
  systemctl --user stop ams-web.service ams-worker.service ams-api.service ams-postgres.service ams-pod.service || true
  rm -f "$UNIT_DIR"/ams.pod "$UNIT_DIR"/ams-* "$USER_UNIT_DIR"/ams-*
  podman rmi -i localhost/ams-server:latest localhost/ams-web:latest >/dev/null || true
fi

echo "==> installing units"
mkdir -p "$UNIT_DIR" "$USER_UNIT_DIR"
fill() { sed -e "s|@APP_DIR@|$APP_DIR|g" -e "s|@WEB_PORT@|$WEB_PORT|g" -e "s|@API_PORT@|$API_PORT|g" \
             -e "s|@WEB_ORIGIN@|$WEB_ORIGIN|g" -e "s|@CODEX_BIN@|$CODEX_BIN|g" "$1"; }
for f in "$HERE"/quadlet/*; do fill "$f" > "$UNIT_DIR/$(basename "$f")"; done
for f in "$HERE"/systemd/*; do fill "$f" > "$USER_UNIT_DIR/$(basename "$f")"; done
systemctl --user daemon-reload

echo "==> database"
systemctl --user start opsis-pod.service opsis-postgres.service  # waits until Postgres answers
if [ "$(podman container inspect -f '{{.Image}}' opsis-postgres)" != "$(podman image inspect -f '{{.Id}}' docker.io/library/postgres:18)" ]; then
  echo "==> restarting Postgres on its updated image"
  systemctl --user restart opsis-postgres.service
fi
# A dump before every migration (data/backups/, kept 14 days like the nightly ones): the way back if this one goes wrong
db_run() {
  podman run --rm --pod opsis --tz=local --env-file .env \
    -e DATABASE_URL=postgresql+asyncpg://studio:studio@127.0.0.1:5432/studio \
    -e PGHOST=127.0.0.1 -e PGPASSWORD=studio -e DB_EXEC= -v "$APP_DIR/data:/app/data:z" "$@"
}
# A new server's database is still empty (no alembic_version yet): nothing to dump, and the dump would refuse it.
# Assigned on its own line, so a failed check stops the deploy instead of skipping the backup.
migrated="$(podman exec opsis-postgres psql -U studio -d studio -Atc "select to_regclass('public.alembic_version') is not null")"
if [ "$migrated" = t ]; then
  db_run localhost/opsis-server:next python scripts/backup_db.py
else
  echo "==> new database: no backup before its first migration"
fi
db_run -w /app/apps/server localhost/opsis-server:next alembic upgrade head

for image in opsis-server opsis-web; do
  if [ "$(podman image inspect -f '{{.Id}}' "localhost/$image:next")" != \
       "$(podman image inspect -f '{{.Id}}' "localhost/$image:latest" 2>/dev/null)" ]; then
    podman tag "localhost/$image:latest" "localhost/$image:previous" 2>/dev/null || true
    podman tag "localhost/$image:next" "localhost/$image:latest"
  fi
  podman untag "localhost/$image:next" "localhost/$image:next"  # with one name, untag strips every tag, :latest too
done

echo "==> restarting the API, worker and web app"
systemctl --user restart opsis-codex.service opsis-api.service opsis-worker.service opsis-web.service
systemctl --user enable --now opsis-backup.timer opsis-schema-check.timer opsis-offsite.timer >/dev/null

# HTTPS on the tailnet (tailnet only). Set on every deploy: it replaces the port's mapping, so a changed local port
# is picked up too.
tailscale serve --bg --https="$WEB_HTTPS" "http://127.0.0.1:$WEB_PORT" >/dev/null
tailscale serve --bg --https="$API_HTTPS" "http://127.0.0.1:$API_PORT" >/dev/null

health="http://127.0.0.1:$API_PORT/health"
echo -n "==> waiting for $health"
for _ in $(seq 1 90); do
  if curl -fsS "$health" >/dev/null 2>&1 && curl -fsS -o /dev/null "http://127.0.0.1:$WEB_PORT/"; then echo " ok"; break; fi
  echo -n "."; sleep 2
done
curl -fsS "$health" >/dev/null || { echo; echo "API not healthy: journalctl --user -u opsis-api -e"; exit 1; }
curl -fsS -o /dev/null "http://127.0.0.1:$WEB_PORT/" || { echo; echo "web not up: journalctl --user -u opsis-web -e"; exit 1; }
# The API answers even while the worker crash-loops (it restarts 15 s after each exit): watch it a little longer than that
echo -n "==> checking the worker stays up"
restarts="$(systemctl --user show -p NRestarts --value opsis-worker.service)"
sleep 30
if ! systemctl --user is-active --quiet opsis-worker.service ||
   [ "$(systemctl --user show -p NRestarts --value opsis-worker.service)" != "$restarts" ]; then
  echo; echo "worker keeps restarting: journalctl --user -u opsis-worker -e"; exit 1
fi
echo " ok"

podman image prune -f >/dev/null
# the runner's Codex has its own sign-in: until it's done, GPT Image goes to fal (billed). Only grep the status line,
# never print it (with an API key it shows part of the key).
if [ -n "$CODEX_BIN" ] && ! podman exec opsis-codex "$CODEX_BIN" login status 2>&1 | grep -q ChatGPT; then
  echo "WARNING: opsis-codex isn't signed in with ChatGPT, so GPT Image goes to fal (billed) until you run:"
  echo "  podman exec -it opsis-codex $CODEX_BIN login --device-auth"
fi
# never print it: only whether it's set
if ! grep -q '^ACCESS_TOKEN=..' .env; then
  echo "NOTE: no ACCESS_TOKEN in .env, so anyone on the tailnet can use the studio (and spend). See .env.example."
fi
grep -qE '^TIMEZONE=.' .env || echo "WARNING: TIMEZONE isn't set in .env, so the daily and monthly caps reset at midnight UTC."
echo "Studio: $WEB_ORIGIN  (API $API_URL)"
