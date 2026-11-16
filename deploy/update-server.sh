#!/bin/sh
# Sul VPS, da cron ogni 5 minuti (con flock): porta in produzione il ramo `release`,
# che la CI sposta solo dopo test verdi. Silenzioso se non c'è nulla da fare.
#  - un commit conta come «in produzione» (deployed.sha) solo dopo che il container
#    risulta healthy;
#  - se la build o l'avvio falliscono si torna all'immagine precedente (per tag, non
#    per file) e quel commit non viene ritentato (failed.sha) finché non ne arriva uno nuovo.
set -u
BASE=/opt/stack/gridfinity
REPO="$BASE/repo"
cd "$BASE" || exit 1
log() { echo "$(date -u '+%Y-%m-%d %H:%M:%S') UTC  $*"; }

git -C "$REPO" fetch --quiet origin release 2>/dev/null \
  || { log "GitHub non raggiungibile: riprovo al prossimo giro"; exit 0; }
NEW="$(git -C "$REPO" rev-parse origin/release)"
[ "$NEW" = "$(cat deployed.sha 2>/dev/null || true)" ] && exit 0
[ "$NEW" = "$(cat failed.sha 2>/dev/null || true)" ] && exit 0

log "nuova versione ${NEW} ($(git -C "$REPO" log -1 --format=%s origin/release))"
docker tag gridfinity-gridfinity:latest gridfinity-gridfinity:previous 2>/dev/null || true
git -C "$REPO" checkout -q --detach origin/release

healthy() {
  i=0
  while [ "$i" -lt 40 ]; do
    [ "$(docker inspect -f '{{.State.Health.Status}}' gridfinity 2>/dev/null)" = "healthy" ] && return 0
    i=$((i + 1)); sleep 5
  done
  return 1
}

if docker compose build gridfinity >/tmp/gridfinity-build.log 2>&1 \
   && docker compose up -d gridfinity >>/tmp/gridfinity-build.log 2>&1 && healthy; then
  echo "$NEW" > deployed.sha; rm -f failed.sha
  docker image prune -f >/dev/null 2>&1
  log "in produzione: $NEW"
else
  echo "$NEW" > failed.sha
  log "FALLITO, torno alla versione precedente. Ultime righe:"
  tail -15 /tmp/gridfinity-build.log
  docker tag gridfinity-gridfinity:previous gridfinity-gridfinity:latest
  docker compose up -d --no-build gridfinity
  exit 1
fi
