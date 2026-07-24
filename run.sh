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
# Di norma il server ascolta solo sul computer. Per la scansione col telefono serve
# che sia raggiungibile dalla rete locale:
#     GF_HOST=0.0.0.0 ./run.sh
# Resta un'esposizione sulla rete, quindi non è il valore predefinito: usalo su reti
# di cui ti fidi.
exec uvicorn backend.app.main:app --host "${GF_HOST:-127.0.0.1}" --port "${GF_PORT:-8000}"

