#!/bin/sh
# Sul VPS: scarica l'immagine pubblicata da GitHub e riavvia il container solo se è
# cambiata. Si lancia ogni 5 minuti da cron (v. SETUP_SERVER.md).
set -eu
cd /opt/stack/gridfinity
docker compose pull --quiet gridfinity
docker compose up -d --no-build gridfinity
docker image prune -f >/dev/null
