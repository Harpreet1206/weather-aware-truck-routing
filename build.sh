#!/usr/bin/env bash
# Production build used by Render: build the React app, then install the Python deps.
set -euo pipefail
cd "$(dirname "$0")"
(cd frontend && npm ci && npm run build)
pip install -r backend/requirements.txt
