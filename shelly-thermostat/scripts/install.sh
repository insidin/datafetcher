#!/usr/bin/env bash
# install.sh — (re)create and start the shelly-thermostat container.
#
# Usage:  bash scripts/install.sh [--build] [--dry-run]
#   --build     run scripts/build.sh first
#   --dry-run   start with DRY_RUN=true: the controller logs commands but never switches the plug
#
# Settings come from <app>/.env (copy .env.example and fill it in; it is git-ignored).
# Env overrides: NAME (thermostat) IMAGE (shelly-thermostat:latest) VOLUME (thermostat-data)
#                PORT (8080) BIND (127.0.0.1; use 0.0.0.0 to open it to the LAN) ENV_FILE
#
# The history database lives in the named volume, so re-running this keeps your data.
# Re-running replaces the container (e.g. after pulling new code and rebuilding).
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="${NAME:-thermostat}"
IMAGE="${IMAGE:-shelly-thermostat:latest}"
VOLUME="${VOLUME:-thermostat-data}"
PORT="${PORT:-8080}"
BIND="${BIND:-127.0.0.1}"
ENV_FILE="${ENV_FILE:-$APP_DIR/.env}"
CPUS="${CPUS:-1}"
MEMORY="${MEMORY:-256M}"

BUILD=0; DRY=()
for a in "$@"; do
  case "$a" in
    --build)   BUILD=1 ;;
    --dry-run) DRY=(-e DRY_RUN=true) ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 64 ;;
  esac
done

command -v container >/dev/null || { echo "error: 'container' CLI not found" >&2; exit 1; }
[ -f "$ENV_FILE" ] || { echo "error: $ENV_FILE not found — copy .env.example to .env and fill it in" >&2; exit 1; }
container system status 2>/dev/null | grep -q running || container system start

[ "$BUILD" = 1 ] && bash "$APP_DIR/scripts/build.sh"
container image inspect "$IMAGE" >/dev/null 2>&1 || { echo "error: image $IMAGE not found — run: bash scripts/build.sh" >&2; exit 1; }

if container inspect "$NAME" >/dev/null 2>&1; then
  echo "==> replacing existing container '$NAME'"
  container stop "$NAME" >/dev/null 2>&1 || true
  container rm "$NAME" >/dev/null
fi

echo "==> starting '$NAME' ($IMAGE, ${CPUS} cpu, ${MEMORY}, data volume '$VOLUME', port $BIND:$PORT)${DRY:+ [DRY RUN]}"
container run -d --name "$NAME" --cpus "$CPUS" --memory "$MEMORY" \
  --env-file "$ENV_FILE" -e HTTP_HOST=0.0.0.0 -e DB_PATH=/data/thermostat.db ${DRY[@]+"${DRY[@]}"} \
  -v "$VOLUME:/data" -p "$BIND:$PORT:8080" "$IMAGE" >/dev/null

echo -n "==> waiting for the dashboard "
for _ in $(seq 1 30); do
  if curl -fsS -m 2 -o /dev/null "http://127.0.0.1:$PORT/api/history?hours=1" 2>/dev/null; then
    echo " up"
    echo "    dashboard : http://127.0.0.1:$PORT/"
    echo "    logs      : container logs $NAME"
    echo "    stop      : container stop $NAME"
    echo "    note      : the container does not restart by itself after a reboot;"
    echo "                re-run this script (or: container system start && container start $NAME)"
    exit 0
  fi
  echo -n "."; sleep 1
done
echo
echo "error: dashboard did not come up; last log lines:" >&2
container logs "$NAME" 2>&1 | tail -15 >&2
exit 1
