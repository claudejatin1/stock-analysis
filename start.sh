#!/usr/bin/env bash
# Installs what is missing, builds the interface when it changed, and starts MarketLab.
#   ./start.sh            live data (needs .env)
#   ./start.sh --demo     labelled sample data, no account needed
#   ./start.sh --dev      also runs the interface with hot reload on http://localhost:5173
set -euo pipefail
cd "$(dirname "$0")"
dev=0; args=()
for a in "$@"; do [ "$a" = --dev ] && dev=1 || args+=("$a"); done

py=""
for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then py=$c; break; fi
done
[ -n "$py" ] || { echo "MarketLab needs Python 3.11 or newer: https://www.python.org/downloads/"; exit 1; }
command -v npm >/dev/null || { echo "MarketLab needs Node.js 20 or newer: https://nodejs.org/"; exit 1; }

[ -d .venv ] || "$py" -m venv .venv
if [ backend/requirements.txt -nt .venv/installed ]; then
    echo "Installing the Python packages"
    .venv/bin/pip install -q -r backend/requirements.txt
    touch .venv/installed
fi
if [ ! -d frontend/node_modules ] || [ frontend/package-lock.json -nt frontend/node_modules/.package-lock.json ]; then
    echo "Installing the interface's packages"
    (cd frontend && npm ci --no-audit --no-fund)
fi
if [ "$dev" = 0 ] && { [ ! -f frontend/dist/index.html ] || [ -n "$(find frontend/src frontend/vendor frontend/index.html frontend/vite.config.ts -newer frontend/dist/index.html -print -quit)" ]; }; then
    echo "Building the interface"
    (cd frontend && npm run -s build)
fi
[ -f .env ] || echo "No .env file yet: MarketLab will ask for Groww credentials. Copy .env.example to .env, or use --demo."

export PYTHONPATH=backend
if [ "$dev" = 1 ]; then
    (cd frontend && npm run dev) &
    trap 'kill 0' EXIT
    .venv/bin/python -m marketlab.main ${args[@]+"${args[@]}"}
else
    exec .venv/bin/python -m marketlab.main ${args[@]+"${args[@]}"}
fi
