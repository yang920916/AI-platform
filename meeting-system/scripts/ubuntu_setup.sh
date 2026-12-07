#!/usr/bin/env bash
set -euo pipefail

python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt

mkdir -p uploads outputs prompts

if [ ! -f .env ]; then
  cp .env.example .env
fi

echo "Setup complete. Edit .env if needed, then run: ./scripts/run_ubuntu.sh"
