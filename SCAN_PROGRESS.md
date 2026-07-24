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

## M6 — Visual hull, mesh, affidabilità, viste mancanti ✅

**Anticipata rispetto all'ordine delle milestone**, e la scelta si è rivelata
giusta: è l'unico pezzo che poteva non funzionare, ed è emerso che due regole
della specifica erano sbagliate. Costruirci sopra l'interfaccia prima di
verificarlo sarebbe stato lavoro a rischio. È testabile in modo puramente
sintetico, quindi non serviva la UI.

File nuovi:
- `backend/app/visual_hull.py` — carving vettorializzato a blocchi, pulizia,
  marching cubes, allineamento a Z=0, impronta 2D.
- `backend/app/scan_quality.py` — copertura, affidabilità, viste mancanti,
  incertezza sull'altezza, avvisi.
- `tests/test_visual_hull.py` — 14 test su box, cilindro e L asimmetrica.

Risultati sui solidi noti (12 azimut × 2 elevazioni, voxel 2 → 1 mm, ~2 s):

| Solido | Atteso | Ricostruito | Impronta |
|---|---|---|---|
| box 80×40×30 | 80×40×30 | 86×46×32 | 85×45 |
| cilindro r25 h40 | 50×50×40 | 50×50×42 | 49×49 |
| L asimmetrica | 80×40×26 | 84×44×28 | 83×43 |

L'eccesso è intrinseco al visual hull (è per costruzione un sovra-insieme) più
la quantizzazione: direzione **sicura** per una tasca, dove un ingombro
abbondante si stampa e uno stretto no. I test verificano proprio questo:
mai sotto il vero, mai oltre +7 mm.

### Due regole della specifica che erano sbagliate

1. **«Consenso al 90%, tollerando una piccola percentuale di outlier».**
   Rompe il visual hull. Le viste che *scavano* un dato voxel sono pochissime
   (solo quelle allineate col lato giusto), quindi una soglia percentuale le
   mette sistematicamente in minoranza: il box usciva **90 mm invece di 80** e
   il volume non si stringeva mai. Sostituita con una tolleranza in **numero
   assoluto di viste** (`max_outlier_views`, default 0 = intersezione stretta).
   La robustezza agli outlier si ottiene escludendo il fotogramma intero, non
   ammettendo dissenso su ogni voxel. Con una silhouette completamente sbagliata:
   in modalità stretta la ricostruzione fallisce con errore esplicito
   (meglio che una mesh vuota), con tolleranza 1 l'oggetto sopravvive.

2. **«Elevazione 30–45°» come guida di cattura.** Non basta per l'altezza.
   Misurato sul box da 30 mm, al variare dell'elevazione **più bassa** usata:

   | elevazione minima | 30° | 25° | 20° | 15° | 12° | 10° | 8° |
   |---|---|---|---|---|---|---|---|
   | altezza ricostruita | 38 | 36 | 34 | 33 | 32 | 31 | 30 |

   Il motivo è geometrico: da 38° un punto sospeso sopra il centro dell'oggetto
   si proietta comunque dentro la silhouette in **ogni** vista dell'anello, e
   nessuna lo può tagliare. Solo le viste quasi a filo del piano vedono il
   profilo. Da qui `height_uncertainty_mm(footprint, min_elevation)` ≈
   `r · tan(e)`: l'incertezza viene **dichiarata all'utente** invece di
   spacciare per esatta una misura che non lo è.

   Questo è anche il compromesso centrale della funzionalità: le viste basse
   servono per l'altezza ma sono quelle in cui l'oggetto si staglia contro la
   stanza invece che contro il tappetino, dove la segmentazione è difficile.
   Per questo i pixel **incerti non scavano** (test dedicato).

### Altri difetti trovati e corretti

- `cv2.fillPoly` su più poligoni insieme applica la regola pari-dispari: le
  facce davanti e dietro dei solidi di prova si annullavano e le silhouette
  uscivano quasi vuote (2 816 px invece di 49 838). Si riempie un triangolo
  per volta.
- `cv2.findContours` restituisce (colonna, riga): l'impronta usciva con gli
  assi scambiati, cioè ruotata di 90°.

Test: 64 verdi in totale.

## M5 (parte backend) — Segmentazione multi-vista ✅

File nuovi: `backend/app/multiview_segmentation.py`,
`tests/test_multiview_segmentation.py` (9 test). Resta da fare la galleria di
correzione lato desktop (parte UI, va con M3/M7).

Rispetto alla foto singola cambia una cosa sostanziale: qui la posa è nota,
quindi si sa **esattamente** dove finisce il tappetino nell'immagine. Da lì le
tre classi: oggetto, fondo certo (il foglio), incerto.

### Il compromesso centrale, risolto misurando il contrasto

Clippare l'oggetto alla regione del tappetino sembrava la scelta prudente, ma
rendeva **inutili proprio le viste basse**: lì la parte alta dell'oggetto esce
dal foglio e si staglia contro la stanza, finiva fra i pixel incerti e
l'altezza non si stringeva più (43 mm invece di 30 nel test end-to-end).

Soluzione: si modella anche il colore della stanza e si misura quanto
l'oggetto se ne distingue. Se il contrasto è netto, fuori dal tappetino si può
scavare e le viste basse fanno il loro lavoro; se oggetto e ambiente si
somigliano, quella regione resta incerta e si preferisce un ingombro
abbondante. Il valore `room_contrast` e il flag `room_is_certain` finiscono nei
metadati del fotogramma, quindi la scelta è ispezionabile e non nascosta.

Un anello attorno all'oggetto resta comunque incerto: il bordo esatto non lo si
conosce al pixel, e scavare troppo vicino eroderebbe la forma.

### Errore trovato durante l'implementazione

Applicare il criterio "diverso dal bianco della carta" a tutta l'immagine
marcava come oggetto **l'intera stanza** (un'unica componente da 1,36 milioni
di pixel): ovvio a posteriori, la stanza non è bianca. Ogni modello di colore
vale solo nella propria regione.

Verificati anche: oggetto scuro e oggetto chiaro (IoU > 0,85), marker stampati
mai scambiati per oggetto (nemmeno dopo il rifinimento GrabCut, che può
sconfinare), ombra proiettata rifiutata, maschere vuote/piene/che toccano il
bordo segnalate in rosso, correzioni manuali col pennello.

Test: 73 verdi in totale.

## M4 — Quality gate, copertura, ricostruzione via API ✅

File nuovi: `backend/app/scan_pipeline.py` (colla fra posa, qualità, copertura e
hull), `tests/test_scan_end_to_end.py` (8 test che attraversano tutta l'API con
foto sintetiche realistiche). Endpoint aggiunti: `reconstruct`,
`reconstruction`, `scan.glb`, `scan.stl`.

**Il backend è ora completo e funzionante da capo a fondo**: crea sessione →
carica foto → posa e controllo qualità con motivo del rifiuto → copertura e
suggerimento della prossima inquadratura → ricostruzione → mesh scaricabile →
impronta che genera un bin Gridfinity chiuso (test dedicato).

### Tre difetti trovati collegando i pezzi

1. **Ogni foto veniva scartata come "bruciata dalla luce".** Il controllo
   contava i pixel chiari, ma un A4 bianco occupa legittimamente un terzo
   dell'inquadratura. Soglia portata al 45%; e la carta della scena di test,
   che era bianco puro 255, è ora 246 come la carta vera.

2. **Ogni posa veniva rifiutata come imprecisa.** Durante la cattura gli
   intrinseci sono una stima da campo visivo tipico, che su una fotocamera
   qualunque sbaglia abbastanza da produrre 8 px di errore: preteso subito il
   limite stretto di 2 px, non passava niente. Ora durante la cattura la soglia
   è larga (le pose servono solo a guidare la copertura) e alla ricostruzione
   `refine_calibration()` calibra sull'insieme delle viste raccolte e
   **ricalcola tutte le pose** con la soglia stretta.

3. **Alone di incertezza troppo spesso.** L'anello attorno all'oggetto che non
   autorizza lo scavo era di ~7 px: gonfiava il volume del 20% (96 mm invece di
   80). Ridotto a 1 px. Misurato che segmentazione e incertezza insieme costano
   solo 2 mm: l'eccesso residuo viene dalla calibrazione stimata.

### Limiti misurati, dichiarati e non nascosti

- **Eccesso dell'ingombro ~15%** sul box di prova attraverso l'API completa
  (93 × 50 × 34 contro 80 × 40 × 30), contro l'8% con pose esatte. La differenza
  è l'errore residuo della calibrazione da sole viste planari. Sempre in eccesso,
  mai in difetto: per una tasca è la direzione sicura.
- **Oggetto quasi bianco su carta bianca**: alla soglia predefinita non si isola,
  e l'app lo **dichiara** invece di inventare una maschera. Si recupera
  abbassando la soglia e disattivando il rifiuto ombre, che ha un punto cieco
  noto: un oggetto chiaro e poco colorato è più scuro della carta con tinta
  neutra, esattamente come un'ombra.

Test: 82 verdi in totale.

## M3 + M7 — Pagina mobile, pannello desktop, integrazione col bin ✅

File nuovi: `frontend/src/scan/api.ts`, `coverage.ts`, `MobileScan.tsx`,
`ScanPanel.tsx`; `backend/app/scan_pipeline.py` esteso con l'innesco EXIF.

Percorso verificato nel browser dall'inizio alla fine: pannello desktop → QR →
pagina del telefono (accoppiamento, verifica righello, scatti guidati con motivo
del rifiuto) → galleria e ricostruzione dal computer → **«Usa per il bin»**, che
compila impronta e altezza e propone l'altezza Z. Con 20 foto sintetiche:
93 × 50 × 34 mm, bin generato da 278 cm³ chiuso, senza toccare nulla a mano.

### Difetti trovati provando davvero, non solo compilando

1. **Il QR portava a `localhost`** (segnalato dall'utente): dal telefono
   significa collegarsi a sé stesso. Ora il server sostituisce il proprio
   indirizzo di rete quando l'app è aperta su localhost.
2. **Il server ascoltava solo su 127.0.0.1**, quindi anche con l'indirizzo giusto
   Safari diceva «connessione al server non riuscita». Aggiunto `GF_HOST` a
   `run.sh` e, soprattutto, un **controllo reale**: l'app prova a connettersi al
   proprio indirizzo di rete e, se non risponde, lo dice con il comando da usare
   invece di mostrare un QR che non porta da nessuna parte.
3. **Il tappetino aveva elementi sovrapposti** (segnalato dall'utente): il
   righello attraversava il marker centrale e i due testi si sovrapponevano a
   entrambi. Causa: in SVG la Y cresce verso il basso, e l'avviso che doveva
   stare in alto finiva in fondo. Layout rifatto a fasce esplicite, più un test
   geometrico che verifica che non si tocchino.
4. **Il trattino lungo usciva come «?»** nel PDF: il font standard è latin-1.
5. **QR e miniature non potevano autenticarsi**: un `<img src>` non manda header.
   Il QR viaggia ora dentro la risposta di creazione come data URL (e non esiste
   più un endpoint pubblico che esporrebbe il token); le miniature si scaricano
   come blob con l'header e si rilasciano gli object URL.
6. **Con l'impronta da scansione non c'è una foto**, e il palco mostrava ancora
   la schermata iniziale invece del modello 3D appena generato.

### Focale dall'EXIF

`intrinsics_from_exif` usa `FocalLengthIn35mmFilm` quando la fotocamera la
scrive: verificato 1333 px contro 1331 reali. La focale va letta **prima** della
normalizzazione, che ricodificando il JPEG perde l'EXIF. Non cambia i test
sintetici (lì la calibrazione planare correggeva già), ma è ciò che rende
affidabile il caso reale con poche foto, dove la calibrazione non parte nemmeno.

Test: 89 verdi. `npm run build` e `tsc --noEmit` puliti.

## Cosa resta fuori

- **Cattura live** con `getUserMedia` e anello orbitale sovrapposto: serve HTTPS
  in locale (mkcert). La modalità a scatti singoli funziona ovunque ed è quella
  attiva.
- **WebSocket**: si usa il polling, più semplice e sufficiente.
- **Pennello di correzione sulle silhouette** dal desktop: l'API c'è
  (`apply_mask_edits`, `PATCH .../frames/{id}`), manca il disegno nella galleria.
- **Ricetta v2** con hash dei fotogrammi e pose: non ancora scritta.
- **Culla 3D conformale** e animazione di inserimento: fuori scope dichiarato.

## Storico milestone precedenti

QR di pairing già servito da `/api/scan/qr/{id}.svg`. Manca la pagina mobile
dentro la SPA (attivata da `?scan=<id>` con token nel fragment), la cattura
universale con `<input type="file" capture="environment">` e l'upload guidato
con riconnessione. Poi M4 (quality gate, che deve pretendere viste basse),
M5 (segmentazione multi-vista con la regola dei pixel incerti) e M7
(integrazione col bin, che è già dimostrata funzionante da
`test_footprint_feeds_the_bin_generator`).
