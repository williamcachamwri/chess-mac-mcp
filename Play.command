#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python || ! -x stockfish ]]; then
    ./Install.command --project
fi
exec .venv/bin/python play.py
