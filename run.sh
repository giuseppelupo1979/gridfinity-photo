#!/bin/sh
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$ROOT"
if [ ! -d .venv ]; then python3 -m venv .venv; fi
. .venv/bin/activate
python -m pip install -r requirements.txt
cd frontend
npm install
npm run build
cd "$ROOT"
exec uvicorn backend.app.main:app --host 127.0.0.1 --port 8000

