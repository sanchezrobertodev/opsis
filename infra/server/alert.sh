#!/usr/bin/env bash
# Run by opsis-alert@<unit>.service when a timer job fails (each one's OnFailure=). It notes the failure in
# data/logs/alerts.log and, with ALERT_URL set in .env, posts a line there: an ntfy topic (https://ntfy.sh/<a topic
# no one would guess>, or your own ntfy server) or anything else that takes a plain-text POST. A unit that keeps
# failing (the off-site copy runs hourly) is posted once every 12 hours.
set -u
unit="${1:?usage: alert.sh <unit>}"
APP_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)"
LOGS="$APP_DIR/data/logs"
mkdir -p "$LOGS"
msg="Opsis: $unit failed at $(date '+%F %H:%M'). Its log is in data/logs/ (journalctl --user -u $unit)."
echo "$msg" >> "$LOGS/alerts.log"

stamp="$LOGS/.alerted-$unit"
if [ -n "$(find "$stamp" -mmin -720 2>/dev/null)" ]; then exit 0; fi
url="$(sed -n -E 's/^ALERT_URL=["'"'"']?([^"'"'"']*)["'"'"']?$/\1/p' "$APP_DIR/.env" 2>/dev/null | tail -1)"
[ -n "$url" ] || exit 0
if curl -fsS -m 20 -H "Title: Opsis: $unit failed" -H "Tags: warning" -d "$msg" "$url" >/dev/null; then
  touch "$stamp"
else
  echo "couldn't post the alert to ALERT_URL" >> "$LOGS/alerts.log"
fi
