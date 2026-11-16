#!/bin/sh
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$ROOT"

# Aggiornamento da GitHub a ogni avvio (fast-forward di main, mai a lavoro non salvato).
# Si disattiva con GF_UPDATE=0. Se è cambiato qualcosa, ci si rilancia col codice nuovo:
# questo stesso file potrebbe essere stato aggiornato.
if [ "${GF_UPDATE:-1}" = "1" ] && [ "${GF_UPDATED:-0}" != "1" ] && [ -f scripts/self_update.sh ]; then
  update_code=0
  sh scripts/self_update.sh || update_code=$?
  if [ "$update_code" -eq 10 ]; then GF_UPDATED=1 exec sh "$ROOT/run.sh" "$@"; fi
fi

# Primo interprete supportato. scikit-image non ha pacchetti pronti per Python 3.15
# e la sua compilazione fallisce: il "python3" di sistema non va preso alla cieca.
pick_python() {
  for candidate in ${GF_PYTHON:-} python3.13 python3.12 python3.14 python3.11; do
    if command -v "$candidate" >/dev/null 2>&1; then echo "$candidate"; return 0; fi
  done
  echo "Serve Python 3.11-3.14 (per esempio: brew install python@3.13)." >&2
  return 1
}

# Controllare che la cartella esista non basta: se l'interprete con cui è stata creata
# sparisce (Python aggiornato, symlink persi dalla sincronizzazione di Drive) l'ambiente
# resta lì ma non funziona. Si prova davvero a eseguirlo e, se serve, lo si ricrea.
if ! .venv/bin/python -c "import sys" >/dev/null 2>&1; then
  PY="$(pick_python)"
  echo "Ricreo .venv con $PY…"
  "$PY" -m venv --clear .venv
fi
# reinstalla solo se requirements.txt è cambiato dall'ultima installazione riuscita
if [ ! -f .venv/.installed ] || [ requirements.txt -nt .venv/.installed ]; then
  .venv/bin/python -m pip install -r requirements.txt
  touch .venv/.installed
fi

cd frontend
npm install
npm run build
cd "$ROOT"
# Di norma il server ascolta solo sul computer. Per la scansione col telefono serve
# che sia raggiungibile dalla rete locale:
#     GF_HOST=0.0.0.0 ./run.sh
# Resta un'esposizione sulla rete, quindi non è il valore predefinito: usalo su reti
# di cui ti fidi.
#
# Scansione continua dal telefono: il browser concede fotocamera dal vivo e sensori
# solo in HTTPS. In rete locale basta un certificato fatto in casa:
#     GF_HTTPS=1 ./run.sh        (poi apri https://<ip-del-mac>:8443 e accetta l'avviso)
SSL=""
HOST="${GF_HOST:-127.0.0.1}"
PORT="${GF_PORT:-8000}"
if [ "${GF_HTTPS:-0}" = "1" ]; then
  HOST="${GF_HOST:-0.0.0.0}"; PORT="${GF_PORT:-8443}"
  if [ ! -f .certs/cert.pem ]; then
    mkdir -p .certs
    IP="$(ipconfig getifaddr en0 2>/dev/null || hostname -I 2>/dev/null | cut -d' ' -f1 || true)"
    SAN="DNS:localhost,IP:127.0.0.1${IP:+,IP:$IP}"
    openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj "/CN=Gridfinity Photo locale" \
      -addext "subjectAltName=$SAN" -keyout .certs/key.pem -out .certs/cert.pem 2>/dev/null
  fi
  SSL="--ssl-keyfile .certs/key.pem --ssl-certfile .certs/cert.pem"
fi
# shellcheck disable=SC2086
exec .venv/bin/python -m uvicorn backend.app.main:app --host "$HOST" --port "$PORT" $SSL
