#!/bin/sh
# Installazione una tantum sul VPS (idempotente). Prerequisiti, già fatti:
#   - chiave ~/.ssh/gridfinity_repo_ro registrata sul repo come deploy key di sola lettura
#   - ~/.ssh/gridfinity_known_hosts con le chiavi host di GitHub (da `gh api meta`)
set -eu
BASE=/opt/stack/gridfinity
SSH="ssh -i $HOME/.ssh/gridfinity_repo_ro -o IdentitiesOnly=yes -o UserKnownHostsFile=$HOME/.ssh/gridfinity_known_hosts -o StrictHostKeyChecking=yes"
cd "$BASE"

if [ ! -d repo/.git ]; then
  GIT_SSH_COMMAND="$SSH" git clone --quiet --branch release git@github.com:giuseppelupo1979/gridfinity-photo.git repo
fi
git -C repo config core.sshCommand "$SSH"

[ -f compose.yml.bak-prima-aggiornamenti ] || cp compose.yml compose.yml.bak-prima-aggiornamenti
if grep -q '^    build: ./app' compose.yml; then
  sed -i 's|^    build: ./app|    build: ./repo|' compose.yml
fi
grep -q '^    build: ./repo' compose.yml

chmod +x update-server.sh
( crontab -l 2>/dev/null | grep -v update-server.sh || true
  echo '*/5 * * * * flock -n /tmp/gridfinity-update.lock /opt/stack/gridfinity/update-server.sh >> /home/ubuntu/gridfinity-update.log 2>&1'
) | crontab -
echo "installato: il primo giro lo fa il cron, oppure lancia ./update-server.sh"
