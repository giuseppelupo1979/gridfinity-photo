# Gridfinity Photo

*Progettato e sviluppato da **Giuseppe Lupo***

Webapp **100 % locale** che trasforma la foto di un oggetto appoggiato su un foglio A4
in un bin Gridfinity su misura, esportabile in **STL** e **3MF**. Il foglio A4 fa da
riferimento metrico: nessuna API esterna, nessun CDN, nessuna telemetria — le immagini
non lasciano mai la macchina su cui gira il server.

> Il repository contiene anche `genera_modello.py`, lo script originale verificato
> da cui deriva il motore geometrico della webapp.

---

## Indice

1. [Come funziona (pipeline)](#come-funziona-pipeline)
2. [Struttura del progetto](#struttura-del-progetto)
3. [La codebase in dettaglio](#la-codebase-in-dettaglio)
4. [API HTTP](#api-http)
5. [Uso dell'interfaccia](#uso-dellinterfaccia)
6. [Requisiti](#requisiti)
7. [Avvio locale (macOS / Linux)](#avvio-locale-macos--linux)
8. [Docker](#docker)
9. [Provisioning su server (Ubuntu 24.04)](#provisioning-su-server-ubuntu-2404)
10. [Test e calibrazione](#test-e-calibrazione)
11. [Limiti noti](#limiti-noti)

---

## Come funziona (pipeline)

1. **Upload foto** (JPEG/PNG) con l'oggetto appoggiato su un A4 interamente visibile.
2. **Rilevamento foglio** — Canny + ricerca del quadrilatero convesso più grande
   (≥ 20 % del frame). Se fallisce, l'utente clicca i quattro angoli a mano.
3. **Rettifica prospettica** — omografia che riporta il foglio a 2100 × 2970 px
   (o ruotato se orizzontale): **0,1 mm per pixel**, la scala metrica dell'intero sistema.
4. **Segmentazione oggetto** — distanza colore nello spazio LAB dal fondo, dopo aver
   tolto l'illuminazione non uniforme (superficie di secondo grado adattata alla carta,
   in modo robusto). Le **ombre** (carta più scura ma senza colore proprio, croma ≤ 5)
   non contano come oggetto. Poi morfologia, componente connessa più grande,
   raffinamento GrabCut deterministico (stesso risultato a ogni analisi).
5. **Correzione manuale** (opzionale) — pennello Aggiungi/Cancella direttamente
   sull'anteprima; la maschera viene modificata lato server.
6. **Estrazione contorno** — `approxPolyDP` con tolleranza in mm, poi trasformazioni
   opzionali (convessa, rettangolo minimo, rettangolo raccordato, simmetrizzata),
   levigatura di Chaikin, **correzione di parallasse** e **flip dell'asse Y** (le immagini
   hanno Y verso il basso, i modelli 3D verso l'alto: senza flip la tasca risulterebbe
   specchiata). La parallasse si corregge attorno al punto del foglio sotto l'obiettivo
   (calcolato dai quattro angoli e dalla focale EXIF), a **metà dell'altezza** scritta:
   è dove un oggetto con bordi arrotondati è più largo. Scalare attorno al centro
   dell'oggetto stringeva anche i lati già corretti.
6b. **Foto di profilo** (facoltativa) — una foto di lato, a filo del tavolo, su sfondo
   chiaro. Dà lo **spessore massimo** e i tratti in cui l'oggetto sta sollevato dal
   tavolo (i manici di una pinza). Niente marker: la scala viene dalla lunghezza
   dell'oggetto già misurata dall'alto. La linea del tavolo è il lato su cui la
   sagoma appoggia per più tratto; il rialzo è quanto la parte sottile sta sollevata,
   meno 0,5 mm. Il contenitore non è un guanto: ha al massimo **due livelli di fondo**.
7. **Generazione mesh** — base Gridfinity a 4 livelli (piedini loft 35,6 → 41,5 mm su
   passo 42), corpo, tasca per differenza booleana (motore **Manifold**), optional:
   magneti, viti, smusso magneti, scassi dita, stacking lip col profilo di accoppiamento
   vero, linguetta etichetta, testo inciso, supporti interni, base alleggerita.
8. **Verifica ed export** — controllo watertight obbligatorio, STL + 3MF + ricetta JSON,
   anteprima GLB nel viewer Three.js.

Precisione realistica dell'ingombro: **± 0,5–1 mm** con una buona foto.

---

## Struttura del progetto

```
.
├── backend/
│   └── app/
│       ├── main.py            # API FastAPI, gestione errori, download, pulizia jobs
│       ├── models.py          # Schemi Pydantic (opzioni analisi, parametri bin)
│       ├── image_pipeline.py  # Visione: foglio, rettifica, luce, maschera, contorno, EXIF
│       ├── side_profile.py    # Foto di profilo: spessore massimo e parti sollevate
│       ├── geometry.py        # Motore 3D: loft, booleane Manifold, fondo a due livelli
│       └── scan_*.py, camera_pose.py, visual_hull.py, multiview_segmentation.py
│                              # scansione 3D a giro (spenta di default, v. sotto)
├── frontend/
│   ├── src/main.tsx           # SPA React: upload, pennello, parametri, viewer 3D
│   ├── src/style.css
│   └── dist/                  # build (generata, non versionata)
├── tests/
│   ├── test_pipeline.py       # A4 sintetico, prospettiva, parallasse, specchiatura, EXIF
│   └── test_geometry.py       # watertight, dimensioni, magneti, tasca, lip, 3MF
├── samples/                   # foto sintetica + STL/3MF attesi per confronto
├── genera_modello.py          # script originale di riferimento (Ricoh GR III)
├── run.sh                     # avvio locale: aggiorna da GitHub, venv, build, uvicorn
├── scripts/self_update.sh     # aggiornamento da GitHub (solo fast-forward di main)
├── deploy/                    # aggiornamento automatico della versione online
├── .github/workflows/ci.yml   # test, build e pubblicazione dell'immagine Docker
├── Dockerfile                 # build multi-stage (node → python slim)
├── docker-compose.yml
└── requirements.txt
```

---

## La codebase in dettaglio

### `backend/app/models.py`

Tutti i contratti dati, validati da Pydantic v2:

- **`AnalyzeOptions`** — opzioni dell'analisi foto: `corners` (esattamente 4, se
  manuali), `distance_mm` (100–5000), `object_height_mm`, `parallax_enabled`,
  `shadow_sensitivity` (0–1), `simplify_mm`, `smooth`, `shape_mode`
  (`raw | hull | min-rect | rounded-rect | symmetrised`), `corner_radius_mm`.
- **`BinParams`** — tutti i parametri del bin: griglia (`grid_x/y` 1–12, `height_z`
  1–20 in unità da 7 mm), `clearance_mm`, `floor_z_mm` (≥ 5,95), `pocket_depth_mm`
  (opzionale: se assente la tasca arriva fino al pavimento), smussi, cavità multiple,
  magneti/viti/smusso, scassi dita (lati, larghezza, raggio, profondità), stacking lip,
  base lite, supporti (`none | corners | perimeter | rib` + dimensione e altezza),
  linguetta etichetta, `embossed_text` + `text_depth_mm`, `filename_prefix`.
  Un validatore incrociato impedisce pavimento sopra la sommità.
- **`RefineRequest` / `MaskEdit`** — colpi di pennello in mm nello spazio
  dell'immagine rettificata (Y verso il basso), raggio 0–30 mm, modo `add | erase`.
- **`GenerateRequest`**, **`RecipeImport`** — contorno + parametri; import ricetta JSON.

### `backend/app/image_pipeline.py`

Scala globale `MM_PER_PX = 0.1`. Funzioni principali:

| Funzione | Cosa fa |
|---|---|
| `detect_sheet` | downscale a 2000 px, bilateral filter, Canny 40/120, dilata, contorni, quadrilatero convesso più grande ≥ 20 % del frame |
| `order_corners` | ordina 4 punti in senso orario partendo dall'alto-sinistra |
| `rectify` | omografia verso 2100×2970 (ritratto) o 2970×2100 (paesaggio) |
| `segment_object` | LAB, mediana del bordo (5 %) come colore carta, soglia `10 + sensibilità·24`, open/close morfologici, componente più grande, GrabCut 2 iterazioni |
| `outline_from_mask` | contorno esterno più grande → `approxPolyDP` → Shapely → modalità forma → **flip Y** → parallasse → Chaikin opzionale. `rounded-rect` raccorda con `buffer(-r).buffer(r)` |
| `exif_distance` | stima distanza da `FocalLengthIn35mmFilm` (cercato **anche nella sub-IFD Exif 0x8769**, dove sta nelle foto reali) |
| `analyze_bytes` | orchesttra tutto e salva lo stato in `ANALYSES` (max **8 voci FIFO**: ogni voce tiene ~25 MB di immagine rettificata) |
| `preview` | PNG 420 px con il bordo maschera evidenziato, base64 |

La larghezza reale del lato del foglio usata per il calcolo EXIF è **210 o 297 mm a
seconda dell'orientamento** rilevato.

### `backend/app/geometry.py`

Motore solido su **trimesh + Manifold** (booleane robuste) e **Shapely** (2D).

- `rrect` — rettangolo raccordato come lista punti; `loft` — solido per sezioni
  successive (usato per piedini e profilo lip); `prism` — estrusione Shapely;
  `frustum` — cono troncato per lo smusso magneti (revolve); `wall_scoop` — capsula
  orizzontale per gli scassi dita; `text_solid` — testo → bitmap Pillow → contorni
  OpenCV (con fori) → poligoni Shapely → estrusione.
- `build_mesh(outline, p)`:
  1. normalizza il contorno (buffer del gioco, centratura);
  2. calcola la **griglia minima** e rifiuta richieste troppo piccole (errore 422 con
     il minimo indicato);
  3. piedini profilo Gridfinity `(0; 35,6) (0,8; 37,2) (2,6; 37,2) (4,75; 41,5)` +
     corpo `42·n − 0,5`;
  4. base lite: svuota da sotto i piedini di ogni cella (pareti 1,2 mm, solaio 1,2 mm
     sotto la tasca); esclude magneti e viti, che cadrebbero nel vuoto;
  5. tasche (una o in griglia), apertura superiore, smusso bordo, supporti;
  6. magneti Ø6,5×2,4 ± smusso conico, viti Ø3×6, foro espulsione;
  7. **stacking lip**: anello col profilo speculare del piede (+0,5 mm di gioco), così
     il bin sopra si centra davvero;
  8. scassi dita: incavi ricavati sui bordi **di ogni cavità** (non sul perimetro del
     modulo, che non darebbe accesso all'oggetto), tagliati dopo lo stacking lip così
     l'incavo attraversa anche il bordo di impilamento. `scallop_width_mm` è l'ingombro
     totale lungo la parete (le calotte della capsula vengono scontate) e la profondità
     è limitata al raggio per non generare sottosquadri;
  9. linguetta etichetta **verso l'interno** (mai oltre il footprint: romperebbe il
     passo 42 mm);
  10. testo inciso sulla parete frontale;
  11. `merge_vertices` + **controllo watertight** (errore se la mesh non è chiusa).
- `export_3mf` — 3MF minimale scritto a mano (zip: content types, rels, modello XML in
  millimetri); `glb_b64` — GLB base64 per il viewer.

### `backend/app/main.py`

FastAPI. Punti chiave:

- errori JSON uniformi `{code, message, hint}`; l'handler 500 **non espone i dettagli
  interni** (li logga sul server);
- lavoro pesante (analisi, mesh, export, GLB) in **threadpool** per non bloccare
  l'event loop;
- `jobs/` con **pulizia automatica** dei file più vecchi di 24 h (all'avvio e a ogni
  generazione);
- `/api/download` usa il `filename_prefix` della ricetta per il nome file;
- il pennello (`/api/mask/refine`) riusa le opzioni dell'analisi originale
  (forma, levigatura, parallasse, raggio) e restituisce anche ingombro e area aggiornati;
- la SPA compilata viene servita da `/` se `frontend/dist` esiste.

### `frontend/src/main.tsx`

SPA React (Vite + TypeScript) in un solo file:

- **`App`** — stato foto/analisi/parametri; ogni modifica ai parametri rigenera il
  modello con debounce di 700 ms; le modifiche alle opzioni di acquisizione rianalizzano
  la foto (riusando gli angoli manuali se c'erano);
- **click 4 angoli** sulla foto quando il rilevamento automatico fallisce;
- **pennello maschera** — Aggiungi/Cancella con raggio 1–20 mm, tratto campionato e
  inviato a `/api/mask/refine` al rilascio, cursore circolare che segue il puntatore;
- **`Viewer`** — Three.js + GLTFLoader + OrbitControls, luci e griglia;
- **`Info`** — icona ⓘ su ogni controllo: popover con spiegazione, uno alla volta,
  ancoraggio automatico (destra/alto vicino ai bordi), accessibile da tastiera;
- **`Field`** — slider con etichetta, valore, unità e info.

### `genera_modello.py`

Script originale (bin 3×2×4 per Ricoh GR III) conservato come **riferimento
verificato**: stesso profilo a 4 livelli e stesso motore booleano della webapp, ma con
misure cablate. Non viene importato dalla webapp.
Si lancia con `python3 genera_modello.py [cartella]`: senza argomento scrive STL e 3MF
in `generated/ricoh_gr3/`.

### `tests/`

- `test_pipeline.py` — A4 sintetico con rettangolo 80×40 (tolleranza 0,5 mm frontale,
  0,8 mm in prospettiva), fattore di parallasse, **test anti-specchiatura** con sagoma
  asimmetrica, validazione 4 angoli, EXIF con entrambi gli orientamenti.
- `test_geometry.py` — watertight, dimensioni 125,5×83,5×28, 24 fori magnete,
  profondità tasca, pavimento con base lite, etichetta dentro il footprint, stacking
  lip, parametri incisione/smusso/scassi, round-trip 3MF (volume identico a 10⁻³).

---

## API HTTP

| Metodo | Percorso | Descrizione |
|---|---|---|
| `POST` | `/api/analyze` | multipart: `image` (file) + `options` (JSON `AnalyzeOptions`). Restituisce `analysis_id`, contorno mm, bbox, area, anteprima, quad foglio, distanza/EXIF, warning prospettiva |
| `POST` | `/api/mask/refine` | JSON `RefineRequest`: colpi di pennello. Restituisce contorno, anteprima, bbox, area aggiornati |
| `POST` | `/api/generate` | JSON `{outline_mm, params, raised_zones_mm?}`. Restituisce GLB base64, statistiche (volume, bbox, watertight, griglia minima, avvisi) e `job_id` |
| `POST` | `/api/profile` | multipart: foto di lato + `options` (`outline_mm`, `flip`). Restituisce spessore massimo, rialzo del fondo, zone da rialzare, anteprima |
| `POST` | `/api/profile/zones` | ricalcola le zone rialzate per una sagoma o un verso diversi, senza rifare l'analisi |
| `GET` | `/api/download/{job}.stl\|3mf\|json` | scarica i file del job (nome dal `filename_prefix`) |
| `POST` | `/api/recipe/import` | valida una ricetta JSON e restituisce i parametri normalizzati |
| `GET` | `/api/health` | `{"status": "ok"}` |

Errori sempre in forma `{"code": "...", "message": "...", "hint": "..."}` con status
422/404/500. Codici: `sheet_not_found`, `object_not_found`, `invalid_parameters`,
`invalid_image`, `geometry_invalid`, `analysis_expired`, `invalid_recipe`, `not_found`,
`internal_error`.

Esempio:

```bash
curl -s -X POST http://127.0.0.1:8000/api/analyze \
  -F image=@foto.jpg \
  -F 'options={"shadow_sensitivity":0.5,"object_height_mm":33.2}'
```

---

## Uso dell'interfaccia

Ogni controllo ha un'icona **ⓘ** con la spiegazione contestuale. In sintesi:

1. **01 · Foto** — due passi, uno sotto l'altro.
   **① Foto dall'alto**: trascina la foto dell'oggetto su un A4; l'analisi parte da
   sola. Se il foglio non viene trovato, clicca i quattro angoli sulla foto (in
   qualsiasi ordine; «Annulla angoli» o «Ridefinisci angoli» per rifarli).
   **② Foto di lato, facoltativa**: solo per oggetti con parti sollevate dal tavolo.
   Oggetto parallelo al lato lungo del foglio, foglio bianco in piedi dietro, telefono
   appoggiato sul foglio con l'obiettivo a filo del piano, dal bordo che nella foto
   dall'alto sta in basso. Compaiono spessore massimo e rialzo del fondo (modificabili),
   «Inverti verso» se la zona verde è dal lato sbagliato. Senza questa foto il fondo
   resta piatto e l'STL è già scaricabile.
2. **02 · Misure e forma** — altezza oggetto, **misurata col calibro** (la foto da
   sola non può ricavarla). Propone l'Altezza Z del contenitore e corregge la
   prospettiva considerando metà altezza, dove di solito l'oggetto è più largo:
   su un caricatore alto 23 mm e largo 106 la sagoma esce 106,4–106,9 mm, distanza di scatto (ignorata se la
   foto ha EXIF), sensibilità ombre, modalità forma, levigatura. Ogni modifica
   rianalizza da sola.
3. **Correzione maschera** — sopra l'anteprima: «+ Aggiungi» / «− Cancella» + raggio;
   trascina sul disegno. Contorno, misure e modello si aggiornano da soli.
4. **03 · Parametri** — griglia, altezza, gioco, quota pavimento, smussi, cavità,
   supporti, scassi dita, etichetta, testo inciso, magneti/viti, stacking lip, base
   lite. Rigenerazione automatica con debounce.

   Gli **scassi dita** si ricavano sui bordi della cavità, per arrivare con le dita
   all'oggetto; con più cavità ognuna ha i suoi. Misure di riferimento: un indice è
   largo circa 19 mm, quindi **22–26 mm di larghezza** stanno comodi per un dito,
   40 mm e oltre per due. La profondità viene limitata al raggio: oltre si creerebbe
   un sottosquadro non stampabile.
5. **Download** — STL (stampa), 3MF (unità già dichiarate), Ricetta (JSON da
   ricaricare con «Carica ricetta salvata»; JSON per
   riprodurre/modificare il modello in seguito).

### Dimensioni del contenitore

Il footprint segue il passo Gridfinity: **larghezza = Griglia X × 42 − 0,5 mm**,
**profondità = Griglia Y × 42 − 0,5 mm** (il mezzo millimetro è il gioco per l'incastro
nella base). L'altezza si regola con **Altezza Z**, in unità Gridfinity da **7 mm**:

| Altezza Z | Altezza totale | Uso tipico |
|---|---|---|
| 2 | 14 mm | minuterie piatte |
| 3 | 21 mm | bin basso |
| 4 (default) | 28 mm | bin standard |
| 6 | 42 mm | oggetti alti |
| … fino a 20 | 140 mm | |

Regole collegate:

- **Stacking lip** attivo aggiunge **4,75 mm** sopra la quota nominale (bordo di
  impilamento): non conta nel passo di stacking, il bin sopra si appoggia alla quota
  nominale.
- **Profondità della tasca = Altezza totale − Quota pavimento** (pavimento minimo
  5,95 mm, per lasciare spazio a piedini e magneti). Tasca più profonda → alzare
  Altezza Z oppure abbassare Quota pavimento. In alternativa `pocket_depth_mm` nella
  ricetta fissa la profondità esatta indipendentemente dal pavimento.
- Restare su **multipli interi di 7 mm** (cioè valori interi di Altezza Z) mantiene i
  bin affiancati allineati in altezza secondo lo standard Gridfinity.
- Se la sagoma non entra nella griglia scelta, l'app rifiuta la generazione indicando
  la **griglia minima** richiesta (es. «minimo 3 × 2»). In quel caso il modello a schermo
  viene marcato **«non aggiornato»**, i link di download spariscono (per non scaricare un
  file che non corrisponde ai parametri) e compare un pulsante **«Adatta griglia a N × M»**
  che applica il minimo necessario in un clic, senza ridurre la griglia già impostata.

### Più cavità e loro disposizione

**Cavità** ricava più copie identiche della stessa sagoma nello stesso bin, separate da
4 mm di parete. Con più di una cavità compare **Disposizione**:

| Disposizione | Effetto | Esempio con sagoma 70 × 34 mm |
|---|---|---|
| Automatica (compatta) | griglia più quadrata possibile | 2 cavità → in fila |
| In fila ↔ | tutte su una riga, si toccano lungo i lati verticali | serve un bin più largo (4 × 2) |
| In colonna ↕ | tutte incolonnate, si toccano lungo i lati orizzontali | sta in un bin 3 × 2 |

La disposizione cambia la **griglia minima richiesta**: incolonnare due sagome larghe
costa in profondità, affiancarle costa in larghezza. Se la griglia non basta, usa il
pulsante di adattamento descritto sopra.

### Come scattare una buona foto

- Oggetto su A4 piano, foglio **interamente** visibile.
- Fotocamera parallela al foglio, più lontana possibile, zoom per riempire il frame.
- Luce diffusa; sfondo che contrasti col bordo del foglio.
- Oggetti bianchi/trasparenti o ombre nette → correggere col pennello.

---

## Scansione 3D con lo smartphone

> **Sperimentale e spenta di default.** Dalla versione 1.5 la scansione a giro non è
> più nell'interfaccia del computer: la foto di lato dà spessore e rialzo con molta
> meno fatica e senza dipendere dal calcolo della posizione del telefono, che nelle
> viste basse sbaglia. Le rotte `/api/scan/*` esistono solo con `GF_ENABLE_SCAN=1`
> (e senza pannello sul computer: il codice resta in `frontend/src/scan/`). Questa
> sezione descrive come funzionava; sul server pubblico lasciala spenta.

Alternativa alla foto singola: il telefono scatta 8–16 foto girando attorno
all'oggetto e il computer ne ricostruisce l'**ingombro 3D**, ricavando anche
l'altezza senza calibro. Il flusso «foto singola» resta invariato e disponibile.

### Preparazione

1. Nella schermata di scansione premi **«Stampa il tappetino»** (oppure apri
   `assets/scan_mat_a4.pdf`) e stampalo su A4 con **«Dimensioni effettive» /
   100 %**, mai «adatta alla pagina».
2. Avvia il server in modo che il telefono possa raggiungerlo sulla rete locale:

   ```bash
   GF_HOST=0.0.0.0 ./run.sh
   ```

   Senza questa variabile il server ascolta **solo sul computer** e nessun QR può
   funzionare: il telefono riceve «impossibile connettersi al server». L'app se ne
   accorge da sola (prova a connettersi al proprio indirizzo di rete) e lo dice,
   invece di mostrare un QR che non porta da nessuna parte.
3. Sul computer premi **«Scansione 3D con smartphone»** e inquadra il QR col
   telefono collegato alla **stessa rete Wi‑Fi**. Non serve installare nulla:
   il QR porta all'indirizzo di rete del computer, non a `localhost`.

### Cattura: quali foto scattare

Il telefono chiede prima di misurare col righello il segmento da 100 mm stampato
sul tappetino: è l'unico modo di conoscere la scala di stampa (vedi *Limiti*).
Le stesse istruzioni che seguono sono ripetute sul telefono, sotto «Come scattare».

1. **Oggetto al centro** del tappetino, dentro il rettangolo tratteggiato.
   Da qui in poi **non spostarlo più**: la posizione sul foglio è il riferimento
   comune a tutte le foto.
2. **Tutto il foglio nell'inquadratura**, marker compresi. Ne basta uno intero
   perché la foto possa valere, ma due o più rendono la posa più stabile.
3. **Gira attorno all'oggetto**, non ruotare il tappetino. Sposta il telefono di
   circa un passo per volta: **8–16 foto** in tutto, coprendo tutti i lati.
4. **Metà foto dall'alto** (telefono inclinato di ~45°) e **metà quasi a filo del
   tavolo**. Questa è la regola che conta di più: le foto basse sono le uniche che
   misurano l'altezza, perché solo da lì si vede il profilo dell'oggetto contro lo
   sfondo. Con sole foto dall'alto l'altezza esce sovrastimata (vedi *Limiti*).
5. **Una foto dall'alto a picco** completa la copertura.
6. **Luce diffusa**, niente ombre nette; telefono fermo e **senza zoom**.

Quando il browser concede la fotocamera live, **Scansione continua** controlla
automaticamente il video mentre l'utente cammina lentamente attorno all'oggetto:
marker visibili, nitidezza, esposizione e distanza dalle viste precedenti. Per
ogni controllo viene congelato un fotogramma candidato; se il server lo approva,
viene caricato **esattamente quello stesso istante**, senza obbligare l'utente a
fermarsi o a raggiungere una coordinata precisa. L'app seleziona quindi da sola
le 8–16 viste utili e si mette in pausa quando la copertura è sufficiente. Il
pulsante per lo scatto manuale resta sempre disponibile.

Su iPhone si può inoltre premere **«Attiva bussola e movimento»**. Safari chiede
esplicitamente il permesso; una volta concesso, la prima posa ArUco calibra
automaticamente la bussola rispetto agli assi del tappetino. La pagina mostra
quindi in che direzione girare attorno all'oggetto, quanto alzare o abbassare il
telefono e se il giroscopio lo considera abbastanza fermo. Il movimento blocca
lo scatto automatico, ma negare il permesso non impedisce la scansione.

La guida compare anche **direttamente sopra l'anteprima video**: frecce grandi
indicano soltanto il verso generale del giro e se alzare o abbassare gradualmente
il telefono, senza mostrare un angolo esatto da inseguire. Quando posa, marker,
luce e nitidezza sono corretti, l'overlay diventa verde, mostra una spunta, vibra
brevemente e salva il candidato già congelato.

La fotocamera live richiede un contesto sicuro (**HTTPS** o `localhost`). Su una
pagina HTTP aperta dalla rete locale il browser mostra automaticamente la cattura
foto tradizionale; il resto della pipeline è identico.

Dopo ogni scatto l'app dice se è stato accettato, altrimenti perché no
(«foto mossa o sfocata», «tappetino non inquadrato»). Una vista già acquisita
viene conservata come avviso giallo invece di essere scartata. L'anello in cima
mostra i settori già coperti e avvisa finché manca una vista bassa.

Le foto vengono **ridotte sul telefono** prima dell'invio (lato lungo 2400 px): una
foto da 48 megapixel dell'iPhone passa da ~10 MB a poche centinaia di kB, senza
perdita di precisione misurabile. La lunghezza focale viene letta dai dati EXIF
**prima** della riduzione, perché serve alla ricostruzione e il ridimensionamento
nel browser cancella l'EXIF.

### Risultato

Sul computer compaiono la galleria degli scatti (un clic esclude quello che non
va), il pulsante **«Ricostruisci»**, poi misure, affidabilità e avvisi.
**«Usa per il bin»** porta impronta e altezza nel generatore, che propone
l'altezza Z adatta. La scansione si scarica in STL/GLB, il bin in STL/3MF.

### Le foto caricate

Restano **su questo server** (mai inviate altrove) dentro `jobs/scans/<sessione>/`
e vengono cancellate:

- **subito**, premendo «Annulla» nella schermata di scansione;
- **automaticamente entro 24 ore**, contate dall'ultima attività della sessione.
  La pulizia gira all'avvio, alla creazione di ogni nuova sessione e comunque
  **ogni ora** a server acceso, così la scadenza non dipende dal fatto che
  qualcuno usi l'app.

La sessione stessa scade dopo **30 minuti di inattività**: da lì il token non
vale più e il telefono deve ripartire da un QR nuovo.

### Limiti da conoscere

- **L'ingombro esce in eccesso**, tipicamente del 10–15 %: un visual hull è per
  costruzione un sovra-insieme dell'oggetto. È la direzione sicura per una tasca,
  ma tienine conto nel gioco.
- **Rientranze e cavità nascoste non si vedono** e restano piene. Per una tasca
  non è un problema: non sarebbero né stampabili né utili.
- **L'altezza dipende dalle foto basse.** Misurato su un oggetto alto 30 mm:
  38 mm ricostruiti stando solo a 30° di elevazione, 30 mm esatti scendendo a 8°.
  L'app stima e **dichiara** la sovrastima invece di nasconderla.
- **La scala di stampa non è verificabile dalle foto.** Un tappetino stampato al
  94 % dà immagini perfettamente coerenti e falsa ogni misura del 6 % senza alcun
  segnale: per questo la misura col righello è obbligatoria.
- **Oggetto quasi bianco su carta bianca**: può non essere isolabile. L'app lo
  dichiara invece di inventare una sagoma.
- **Oggetto grigio perfettamente neutro**: per l'app un'ombra è carta più scura
  dello stesso colore, quindi un grigio senza alcuna tinta può essere preso per
  ombra. Basta una leggera tinta (croma oltre 5) per distinguerlo; altrimenti
  pennello o sensibilità ombre più alta.

### Sul server pubblico

Lascia la scansione **spenta** (`GF_ENABLE_SCAN` non impostata): così nessuna rotta
`/api/scan/*` è raggiungibile e la Basic Auth può coprire tutto il sito, senza
l'esenzione per il telefono che serviva in passato.

---

## Requisiti

| Componente | Versione |
|---|---|
| Python | 3.11–3.14 (testato con 3.13). Il 3.15 non va: scikit-image non ha ancora pacchetti pronti |
| Node.js | ≥ 20 (solo per la build del frontend) |
| Librerie Python | vedi `requirements.txt` (FastAPI, OpenCV headless, NumPy, Shapely, trimesh, **manifold3d**, Pillow) |
| Sistema | macOS o Linux; su Linux servono `libgl1` e `libglib2.0-0` per OpenCV |

---

## Versione

L'applicazione segue il versionamento semantico `MAJOR.MINOR.PATCH`. La versione
corrente è definita una sola volta nel campo `version` di `frontend/package.json`;
Vite la inserisce nella build e l'interfaccia la mostra nell'intestazione sia sul
computer sia sulla pagina iPhone. Incrementare:

- `PATCH` per correzioni compatibili;
- `MINOR` per nuove funzionalità compatibili;
- `MAJOR` per modifiche incompatibili del flusso o delle API.

---

## Avvio locale (macOS / Linux)

```bash
chmod +x run.sh
./run.sh
```

A ogni avvio `run.sh` controlla GitHub e, se `main` è avanti, lo porta avanti
(**solo fast-forward, solo su `main`, solo a lavoro locale salvato**; se qualcosa non
torna salta l'aggiornamento e l'app parte lo stesso). Si disattiva con `GF_UPDATE=0`.
Variabili: `GF_PORT`, `GF_HOST=0.0.0.0` (visibile in rete locale), `GF_HTTPS=1`
(HTTPS con certificato locale, porta 8443), `GF_ENABLE_SCAN=1` (scansione a giro),
`GF_PYTHON`, `GF_JOBS_DIR`.

Al primo avvio crea `.venv` col primo Python supportato (3.13, 3.12, 3.14, 3.11; si
forza con `GF_PYTHON=python3.12`), e lo ricrea da solo se l'interprete originale non
esiste più. Reinstalla le dipendenze solo quando `requirements.txt` cambia (versioni
bloccate), compila il frontend e avvia
uvicorn su `http://127.0.0.1:8000`. I file generati finiscono in `jobs/` (auto-pulizia
dopo 24 h).

---

## Docker

```bash
docker compose up --build
```

Build multi-stage: Node 22 compila la SPA, l'immagine finale è `python:3.13-slim` con
le sole librerie di sistema necessarie. Porta 8000, volume `./jobs` per i file generati.

---

## Provisioning su server (Ubuntu 24.04)

> ⚠️ **L'applicazione non ha autenticazione né multi-utente**: nasce per uso locale.
> Su un server **non esporla mai direttamente su Internet**: mettila dietro nginx con
> HTTP Basic Auth (sotto), una VPN (WireGuard/Tailscale) o un tunnel privato.
> Lo stato delle analisi è in RAM (max 8 foto): un solo processo uvicorn, niente repliche.

### 1. Pacchetti di sistema

```bash
sudo apt update && sudo apt install -y \
  python3-venv python3-pip git nginx \
  libgl1 libglib2.0-0 curl
# Node 20 per la build del frontend (solo in fase di deploy)
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt install -y nodejs
```

### 2. Utente dedicato e codice

```bash
sudo useradd -r -m -d /opt/gridfinity -s /usr/sbin/nologin gridfinity
# con un fork privato: usare un deploy key o un fine-grained token in sola lettura
sudo -u gridfinity git clone git@github.com:giuseppelupo1979/gridfinity-photo.git /opt/gridfinity/app
cd /opt/gridfinity/app
sudo -u gridfinity python3 -m venv .venv
sudo -u gridfinity .venv/bin/pip install -r requirements.txt
cd frontend && sudo -u gridfinity npm install && sudo -u gridfinity npm run build && cd ..
sudo -u gridfinity .venv/bin/pytest -q   # tutti verdi prima di andare avanti
```

### 3. Servizio systemd

`/etc/systemd/system/gridfinity.service`:

```ini
[Unit]
Description=Gridfinity Photo Generator
After=network.target

[Service]
User=gridfinity
WorkingDirectory=/opt/gridfinity/app
ExecStart=/opt/gridfinity/app/.venv/bin/uvicorn backend.app.main:app \
  --host 127.0.0.1 --port 8000 --proxy-headers
Restart=on-failure
RestartSec=3
# hardening
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/opt/gridfinity/app/jobs
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now gridfinity
systemctl status gridfinity        # deve essere active (running)
curl -s http://127.0.0.1:8000/api/health   # {"status":"ok"}
```

### 4. nginx come reverse proxy con Basic Auth

```bash
sudo apt install -y apache2-utils
sudo htpasswd -c /etc/nginx/.htpasswd_gridfinity mioutente
```

`/etc/nginx/sites-available/gridfinity`:

```nginx
server {
    listen 80;
    server_name gridfinity.example.com;

    # le foto degli smartphone superano facilmente i 10 MB
    client_max_body_size 30m;

    auth_basic "Gridfinity";
    auth_basic_user_file /etc/nginx/.htpasswd_gridfinity;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        # l'analisi di una foto grande può richiedere 10-20 s
        proxy_read_timeout 120s;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/gridfinity /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

### 5. TLS e firewall

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d gridfinity.example.com
sudo ufw allow OpenSSH
sudo ufw allow "Nginx Full"
sudo ufw enable
```

### 6. Aggiornamenti

```bash
cd /opt/gridfinity/app
sudo -u gridfinity git pull
sudo -u gridfinity .venv/bin/pip install -r requirements.txt
cd frontend && sudo -u gridfinity npm install && sudo -u gridfinity npm run build && cd ..
sudo -u gridfinity .venv/bin/pytest -q
sudo systemctl restart gridfinity
```

### Aggiornamenti automatici (versione online)

Ogni push su `main` fa girare la CI (`.github/workflows/ci.yml`): test, build del
frontend, build e prova di avvio dell'immagine Docker. Solo se tutto passa, il ramo
**`release`** viene portato a quel commit. Il VPS controlla `release` ogni 5 minuti
(cron + `deploy/update-server.sh`): se è cambiato, ricostruisce, riavvia e aspetta che il
container sia sano; se qualcosa fallisce torna da solo all'immagine precedente e non
ritenta quel commit. Il server usa una deploy key di **sola lettura** per questo repo.
Installazione, comandi per sospendere, tornare indietro o revocare l'accesso:
[`deploy/SETUP_SERVER.md`](deploy/SETUP_SERVER.md).

### Alternativa: Docker sul server

```bash
docker compose up --build -d
```

e nginx che fa proxy verso `127.0.0.1:8000` come sopra. La pulizia di `jobs/` resta
automatica (24 h); il volume la rende persistente tra i riavvii.

---

## Test e calibrazione

```bash
.venv/bin/pytest -q      # ~130 test, circa 3 minuti; non toccano jobs/ (usano GF_JOBS_DIR)
```

La suite crea un A4 sintetico con rettangolo 80×40 mm e verifica: dimensioni frontali e
in prospettiva, parallasse, **non-specchiatura** delle sagome asimmetriche, validazione
angoli, EXIF in entrambi gli orientamenti, tenuta watertight di ogni feature geometrica,
profondità tasca, pavimento con base lite, footprint dell'etichetta, stacking lip e
round-trip 3MF.

**Calibrazione sul campo**: ritaglia o stampa un rettangolo **100 × 50 mm**, fotografalo
con la procedura normale e verifica che l'app riporti le stesse misure. Errore > 1 mm →
aumenta la distanza di scatto, controlla che tutto il foglio sia nel frame e ripeti.

---

## Limiti noti

- L'altezza dell'oggetto **non** si ricava dalla foto dall'alto: va misurata, o
  ricavata dalla foto di lato.
- La foto di lato è verificata su immagini sintetiche e a mano su un solo oggetto
  reale: serve ancora un collaudo su più oggetti (pinze, mouse, utensili).
- Il fondo ha al massimo due livelli: non copia il profilo di un oggetto complesso.
- Oggetti bianchi su foglio bianco, trasparenti o con ombre nette richiedono il
  pennello di correzione.
- Stato analisi in RAM (max 8 foto): riavviare il servizio invalida gli `analysis_id`
  in corso (i job già generati restano su disco fino alla pulizia delle 24 h).
- Il testo inciso usa il font di default di Pillow: niente scelta del font.
- Un solo worker uvicorn: lo stato in RAM non è condivisibile tra processi.
