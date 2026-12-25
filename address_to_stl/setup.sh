#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
if [[ "${1:-}" == "--dependencies-only" ]]; then
  npm install --no-audit --no-fund
else
  npm ci
  npm run build
fi
