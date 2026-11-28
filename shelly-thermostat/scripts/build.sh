#!/usr/bin/env bash
# build.sh — build the shelly-thermostat container image with Apple's `container` CLI.
#
# Usage:  bash scripts/build.sh
# Env:    IMAGE  image tag to build (default: shelly-thermostat:latest)
#
# Requires Apple silicon + macOS 26 and the `container` CLI (https://github.com/apple/container).
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="${IMAGE:-shelly-thermostat:latest}"

command -v container >/dev/null || { echo "error: 'container' CLI not found (install it from https://github.com/apple/container)" >&2; exit 1; }
container system status 2>/dev/null | grep -q running || container system start

echo "==> building $IMAGE from $APP_DIR"
container build -t "$IMAGE" "$APP_DIR"
echo "==> done: $IMAGE   (next: bash scripts/install.sh)"
