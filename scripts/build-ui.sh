#!/bin/sh
# Build the UI (web/) into public/, which the Worker serves as static assets.
# Run it on its own (sh scripts/build-ui.sh); wrangler also runs it before every
# `pywrangler dev` and `pywrangler deploy` (the "build" block in wrangler.jsonc).
set -e
cd "$(dirname "$0")/../web"
# Install the exact locked packages the first time, and again when the lock file changes.
if [ ! -d node_modules ] || [ package-lock.json -nt node_modules/.package-lock.json ]; then
  npm ci --no-audit --no-fund
fi
npm run build
