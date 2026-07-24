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

## Prossimo passo — M2

Tappetino ArUco generato da script (`SVG` + `PDF` + `JSON` coordinate),
`camera_pose.py` con stima intrinseci da viste planari, `solvePnPRansac` +
`solvePnPRefineLM`, errore di riproiezione, azimut/elevazione, test sintetici
con pose note (compresa la verifica di non specchiatura).
