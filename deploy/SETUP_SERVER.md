# Aggiornamento automatico della versione online

Ogni volta che `main` su GitHub cambia, la CI esegue i test, costruisce l'immagine
Docker e la pubblica su GHCR (`ghcr.io/giuseppelupo1979/gridfinity-photo:latest`).
Il VPS la scarica da solo ogni 5 minuti. Va fatto **una volta sola** sul server.

## 1. Token di sola lettura per scaricare l'immagine (sul sito GitHub)

Il repository è privato, quindi anche l'immagine lo è. GitHub → Settings → Developer
settings → Personal access tokens (classic) → scope **`read:packages`**, nient'altro.

## 2. Sul VPS

```bash
# accesso a GHCR con il token creato sopra
echo "<TOKEN>" | docker login ghcr.io -u giuseppelupo1979 --password-stdin

cd /opt/stack/gridfinity
cp compose.yml compose.yml.bak
```

In `compose.yml`, nel servizio `gridfinity`, sostituisci la riga `build: ...` con:

```yaml
    image: ghcr.io/giuseppelupo1979/gridfinity-photo:latest
```

Il resto (rete `edge`, volume `gridfinity-jobs`, `mem_limit`) resta com'è. Poi:

Dal Mac, copia lo script sul server:

```bash
scp deploy/update-server.sh <utente>@<server>:/opt/stack/gridfinity/
```

Poi sul server:

```bash
chmod +x update-server.sh
./update-server.sh                     # primo scaricamento, da fare a mano
(crontab -l 2>/dev/null; echo '*/5 * * * * /opt/stack/gridfinity/update-server.sh >> /var/log/gridfinity-update.log 2>&1') | crontab -
```

## 3. Verifica

```bash
docker ps --filter name=gridfinity     # l'immagine deve essere ghcr.io/...
curl -s https://gridfinity.giuseppelupo.net/api/health
```

## Importante: togli l'esenzione dalla Basic Auth

Nel `Caddyfile` il blocco `gridfinity.giuseppelupo.net` esentava `/api/scan/*` per
il telefono. La scansione 3D ora è spenta di default (`GF_ENABLE_SCAN`), quindi
l'esenzione non serve più: lascia la Basic Auth su tutto il sito.

## Tornare indietro

Ogni commit di `main` è pubblicato anche col suo hash. Per tornare a una versione
precedente, nel `compose.yml` metti `:<hash>` al posto di `:latest`, lancia
`docker compose up -d gridfinity` e togli la riga dal cron finché non vuoi riprendere.
