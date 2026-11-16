# Aggiornamento automatico della versione online

**Come funziona.** Quando `main` su GitHub cambia, la CI esegue i test e prova l'immagine
Docker; solo se tutto passa sposta il ramo **`release`** su quel commit. Il VPS controlla
`release` ogni 5 minuti: se è cambiato, costruisce l'immagine, riavvia il container e
aspetta che risulti sano. Il server non vede mai codice che la CI non ha approvato.

Se la build o l'avvio falliscono, torna da solo all'immagine precedente e **non ritenta
quel commit** finché non ne arriva uno nuovo. Il sito resta su.

## Cosa c'è sul server (`/opt/stack/gridfinity/`)

| File | Ruolo |
|---|---|
| `repo/` | clone del repository, sul ramo `release` |
| `compose.yml` | `build: ./repo` (prima era `./app`) |
| `update-server.sh` | lo script del cron (v. `deploy/update-server.sh`) |
| `deployed.sha` | l'ultimo commit andato in produzione **e** sano |
| `failed.sha` | l'ultimo commit fallito, che non si ritenta |
| `compose.yml.bak-prima-aggiornamenti` | il compose originale |

Cron (utente `ubuntu`): `*/5 * * * * flock -n /tmp/gridfinity-update.lock …/update-server.sh >> /home/ubuntu/gridfinity-update.log`

Accesso a GitHub: una **deploy key di sola lettura** (`~/.ssh/gridfinity_repo_ro`, titolo
«vps-ovh gridfinity (sola lettura)» tra le Deploy keys del repo), con le chiavi host di
GitHub fissate in `~/.ssh/gridfinity_known_hosts`. La chiave privata non lascia il server.

## Installazione una tantum

```bash
# sul VPS: chiave dedicata (non riusare altre chiavi)
ssh-keygen -t ed25519 -N '' -C 'vps-ovh gridfinity (sola lettura)' -f ~/.ssh/gridfinity_repo_ro
# chiavi host di GitHub, da una fonte fidata (dal Mac):  gh api meta -q '.ssh_keys[]' | grep ed25519 | sed 's/^/github.com /'
#   → salvale in ~/.ssh/gridfinity_known_hosts sul server

# dal Mac: registra la chiave pubblica sul repo, in sola lettura
gh repo deploy-key add gridfinity_repo_ro.pub --title "vps-ovh gridfinity (sola lettura)"

# sul VPS, dopo aver copiato in /opt/stack/gridfinity/ update-server.sh e install-server.sh
cd /opt/stack/gridfinity && sh install-server.sh && ./update-server.sh
```

## Comandi utili

```bash
# stato: cosa c'è in produzione e il log
cat /opt/stack/gridfinity/deployed.sha; tail -20 /home/ubuntu/gridfinity-update.log

# forzare ora un giro (senza aspettare il cron)
/opt/stack/gridfinity/update-server.sh

# SOSPENDERE gli aggiornamenti: togli la riga dal cron
crontab -l | grep -v update-server.sh | crontab -

# TORNARE alla versione precedente (per tag, non per file)
cd /opt/stack/gridfinity && docker tag gridfinity-gridfinity:previous gridfinity-gridfinity:latest \
  && docker compose up -d --no-build gridfinity   # e sospendi il cron, o tornerà all'ultima release

# REVOCARE l'accesso del server a GitHub: elimina la deploy key
gh repo deploy-key list      # poi: gh repo deploy-key delete <id>
```

L'immagine costruita a luglio (prima degli aggiornamenti automatici) è conservata col tag
`gridfinity-gridfinity:july-backup`.

## Note

- La build avviene sul server (circa 3-5 minuti la prima volta, meno con la cache) e usa
  RAM mentre gira: il server ospita anche gli altri servizi, per questo c'è `flock`.
- La Basic Auth di Caddy resta com'è. Con la scansione 3D spenta di default
  (`GF_ENABLE_SCAN`), le rotte `/api/scan/*` esentate rispondono 404.
- Su GHCR esiste ancora un'immagine pubblicata durante la prima prova: non serve a nulla e
  si può cancellare dalla pagina del pacchetto su GitHub.
