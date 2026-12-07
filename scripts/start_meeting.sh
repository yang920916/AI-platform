#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

cd "${PROJECT_ROOT}/meeting-system"
if [[ -f ".env.local" ]]; then
    set -a
    # Local-only secrets and runtime endpoints; .env.local is ignored by Git.
    source ".env.local"
    set +a
fi
exec .venv/bin/python run_gateway.py
