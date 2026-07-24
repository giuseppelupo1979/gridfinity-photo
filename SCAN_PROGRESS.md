# Scansione 3D guidata da smartphone — diario di avanzamento

Stato del lavoro per milestone. Serve a riprendere da dove si era rimasti se la
sessione di sviluppo si interrompe.

## Verifiche preliminari sul repository (fatte)

| Fatto atteso | Verificato | Nota |
|---|---|---|
| `cv2.aruco` disponibile senza opencv-contrib | ✅ | OpenCV è **5.0.0**, non 4.10; `ArucoDetector` e `generateImageMarker` funzionano |
| scipy/rtree assenti nel venv | ✅ | `trimesh.contains` e `mesh.section` restano inutilizzabili → nei test si usa il probe booleano `material_at` |
| marching cubes richiede scikit-image | ✅ | scikit-image **porta con sé scipy**: installato e verificato, i 22 test preesistenti restano verdi |
| `segno` presente ma non in requirements | ✅ | era un residuo non versionato: ora è in `requirements.txt` |
| `StaticFiles(html=True)` senza fallback SPA | ✅ | la pagina mobile vive in `/?scan=<id>` |
| `cv2.imdecode` ignora l'orientamento EXIF | ✅ | normalizzazione con `ImageOps.exif_transpose` all'ingresso di ogni frame |

## M1 — Modelli, storage sessioni, API base, cleanup, test ✅

File nuovi:
- `backend/app/scan_models.py` — modelli Pydantic v2 della scansione.
- `backend/app/scan_sessions.py` — `ScanStore`: directory per sessione sotto
  `jobs/scans/<id>/`, `session.json` scritto atomicamente (tempfile + `os.replace`),
  lock per la concorrenza, cleanup a 24 h, validazione immagini.
- `backend/app/scan_api.py` — router `/api/scan/*`.
- `tests/test_scan_api.py` — 15 test.

Decisioni prese:
- **Token nel fragment dell'URL** (`/?scan=<id>#t=<token>`), mai in querystring:
  uvicorn logga path e query di ogni richiesta. Poi viaggia nell'header
  `X-Scan-Token`. Su disco è salvato solo l'hash SHA-256, confrontato con
  `secrets.compare_digest`.
- **Nessun SQLite**: una directory per sessione basta e sopravvive ai riavvii.
- **Idempotenza upload su `frame_id`**: un reinvio dopo una rete caduta non duplica.
- **Nomi file generati dal server** (`frame_NNN.jpg`) e validati da regex prima di
  ogni accesso: niente path traversal.
- **Validazione MIME reale**: l'immagine viene decodificata, non ci si fida
  dell'estensione né del content-type dichiarato.

Test: 37 verdi in totale (22 preesistenti + 15 nuovi).

## M2 — Tappetino ArUco, calibrazione, pose ✅

File nuovi:
- `backend/tools/make_scan_mat.py` — genera `assets/scan_mat_a4.svg`, `.pdf` e
  `.json` dalla stessa sorgente: grafica e coordinate non possono divergere.
- `backend/app/camera_pose.py` — rilevamento marker, intrinseci, posa, azimut ed
  elevazione, controllo geometria del tappetino.
- `tests/scan_scene.py` — scena sintetica riusabile (tappetino renderizzato da
  pose note, silhouette proiettate matematicamente, solidi box/cilindro/L).
- `tests/test_camera_pose.py` — 12 test.

### Tre correzioni nate dai test (tutte trovate perché i test erano veri)

1. **Layout marker sbagliato.** I marker mediani distavano 25,75 mm da quelli
   d'angolo pur essendo larghi 26 mm: si sovrapponevano e ArUco, che pretende
   una cornice bianca attorno a ogni marker, non ne rilevava **nessuno**.
   Ridistribuiti su angoli + metà lati: distanza minima 83 mm. Ora tutti e 8
   vengono rilevati e i centri coincidono col JSON entro 0,05 mm.

2. **`solvePnPRansac` è la scelta sbagliata su un bersaglio planare.** Produceva
   errori di riproiezione fino a 170 000 px con dati perfetti: campiona quaterne
   di punti complanari, che sono configurazioni degeneri. Sostituito con
   `SOLVEPNP_IPPE` (il solver dedicato ai piani) + raffinamento LM; RANSAC resta
   solo come seconda passata se l'errore rimane alto, quando ha senso sospettare
   un marker mal rilevato. Errore tipico ora: 0,5 px.

3. **Calibrazione planare con centro ottico libero.** Focale sbagliata del 6,3%:
   su un bersaglio planare focale e centro ottico sono fortemente correlati.
   Aggiunto `CALIB_FIX_PRINCIPAL_POINT` (sui telefoni il centro è di fatto al
   centro del sensore).

### Requisito della specifica che era irrealizzabile

La specifica chiedeva di **rilevare dall'immagine** una stampa in scala errata e
bloccare oltre l'1%. **Non è possibile** e il test lo dimostra: con il tappetino
stampato al 94% l'errore di riproiezione resta 0,37 px — cioè perfetto — perché
solvePnP assorbe tutto stimando la camera più lontana (361 mm invece di 340).
L'errore di scala scivola per intero nelle misure, in silenzio.

Serve un riferimento fisico esterno, quindi:
- `scale_from_ruler(measured_mm)` — l'utente misura col righello il segmento da
  100 mm stampato sul tappetino e inserisce il valore; entro l'1% si applica il
  fattore, oltre si blocca chiedendo di ristampare al 100%.
  Endpoint `POST /api/scan/sessions/{id}/mat-scale`.
- `mat_geometry_error(...)` — intercetta ciò che dalle immagini si vede davvero:
  le deformazioni **non uniformi** (foglio ondulato, formato carta sbagliato),
  che emergono come errore di riproiezione.

Il test `test_uniform_print_scale_is_invisible_to_the_images` documenta il limite:
se un giorno fallisse, vorrebbe dire che esiste un segnale sfruttabile.

Test: 50 verdi in totale.

## Prossimo passo — M3

QR di pairing già servito da `/api/scan/qr/{id}.svg`. Manca la pagina mobile
dentro la SPA (attivata da `?scan=<id>` con token nel fragment), la cattura
universale con `<input type="file" capture="environment">` e l'upload guidato
con riconnessione.
