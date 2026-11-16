#!/bin/sh
# Aggiornamento da GitHub, chiamato da run.sh a ogni avvio.
#   exit 10 = aggiornato (run.sh si rilancia con il codice nuovo)
#   exit 0  = niente da fare o aggiornamento saltato: l'app parte comunque.
# Non tocca mai il lavoro locale: solo fast-forward, solo su main, solo a albero pulito.
cd "$(dirname "$0")/.." || exit 0
[ -d .git ] || exit 0
command -v git >/dev/null 2>&1 || exit 0

branch="$(git symbolic-ref --short -q HEAD || true)"
if [ "$branch" != "main" ]; then
  echo "Aggiornamento saltato: sei sul ramo '${branch:-detached}', non su main."; exit 0
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "Aggiornamento saltato: ci sono modifiche locali non salvate."; exit 0
fi
# niente richieste di password e niente attese infinite se la rete è lenta o assente
if ! GIT_TERMINAL_PROMPT=0 git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=15 \
      fetch --quiet origin main >/dev/null 2>&1; then
  echo "Aggiornamento saltato: GitHub non raggiungibile."; exit 0
fi
local_head="$(git rev-parse HEAD)"; remote_head="$(git rev-parse origin/main)"
[ "$local_head" = "$remote_head" ] && exit 0
if git merge-base --is-ancestor "$local_head" "$remote_head"; then
  if git merge --ff-only --quiet origin/main >/dev/null 2>&1; then
    echo "Aggiornato: $(git log --oneline -1)"; exit 10
  fi
  echo "Aggiornamento saltato: non riesco a portare avanti main."; exit 0
fi
echo "Aggiornamento saltato: il tuo main ha commit che non sono su GitHub."
exit 0
