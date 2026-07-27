#!/bin/sh
# Apple Health workout ingest wrapper (for cron / a service manager).
# iCloud files may be "dataless" (not downloaded), which makes parsing fail, so
# force-download the folder first, then run the parser.
#
# Configure via environment (see .env.example):
#   HAE_ICLOUD_DIR  - HAE app's iCloud container Documents folder
#   HEALTH_OUTPUT_DIR - where normalized Markdown is written
#
# NOTE: launchd on macOS may lack the iCloud (TCC) permission and hit a
# PermissionError; if so, run this from an already-authorized context (e.g. a
# user cron / login session) rather than a bare launchd job.
set -eu

HAE_ICLOUD_DIR="${HAE_ICLOUD_DIR:-./data/hae}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Best-effort materialize iCloud placeholders (macOS only; harmless elsewhere).
if command -v brctl >/dev/null 2>&1; then
    brctl download "$HAE_ICLOUD_DIR" 2>/dev/null || true
    sleep 3
fi

exec python3 "$SCRIPT_DIR/apple_health_workout_ingest.py"
