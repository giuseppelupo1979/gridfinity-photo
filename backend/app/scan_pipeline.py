"""Orchestrazione: da un fotogramma caricato alla ricostruzione.

Tiene insieme posa, controllo qualità, copertura e visual hull. I moduli sotto
restano indipendenti e testabili da soli; qui c'è solo la colla e le decisioni
di prodotto (cosa accettare, cosa chiedere all'utente).
"""
import math
import numpy as np
import cv2
from .camera_pose import (DEFAULT_REPROJ_LIMIT_PX, PoseError, calibrate_from_views,
                          camera_position_mm, detect_markers, estimate_pose, guess_intrinsics,
                          load_mat_spec, spherical_from_position)
from .multiview_segmentation import apply_mask_edits, segment_frame, silhouette_verdict
from .scan_models import CameraIntrinsics, CameraPose, ScanCoverage, ScanFrameQuality
from .scan_quality import coverage, missing_views, next_hint

MIN_SHARPNESS = 45.0            # varianza del laplaciano su immagine ridotta
# Un A4 bianco occupa legittimamente gran parte dell'inquadratura: con una soglia
# stretta ogni foto corretta verrebbe scartata come "bruciata".
MAX_CLIPPED_FRACTION = 0.45
MIN_ANGULAR_SEPARATION = 12.0   # gradi: sotto è la stessa vista
# Durante la cattura gli intrinseci sono ancora una stima: si assume la fotocamera
# principale di un telefono, ma l'utente può usare il grandangolo o il tele, e ogni
# modello ha la sua focale. Lì l'errore di riproiezione non nasce dal rumore di
# misura ma da quello scarto: misurato, uno scarto del 13% sulla focale produce già
# 8 px su lato lungo 1600. La soglia va quindi tenuta larga — tanto le pose vengono
# ricalcolate alla ricostruzione, dopo aver calibrato sulle viste raccolte, e lì
# vale la soglia stretta. Meglio accettare qualche posa provvisoria imprecisa che
# rifiutare scatti buoni: il rifiuto è la cosa che rende la scansione inutilizzabile.
PROVISIONAL_REPROJ_LIMIT_PX = 20.0
# Le soglie in pixel valgono per un'immagine di questo lato lungo; sopra e sotto
# vengono scalate, perché l'errore in pixel cresce con la risoluzione.
REFERENCE_LONG_SIDE_PX = 2400


def measure_quality(image_bgr, limits):
    """Nitidezza ed esposizione su una copia ridotta: la piena risoluzione serve
    solo alla segmentazione finale."""
    h, w = image_bgr.shape[:2]
    # Stessa scala per anteprima della guida (lato corto ~540) e foto vera (1440): la
    # nitidezza misurata dipende dalla scala, e con scale diverse la guida approvava
    # uno scatto che poi veniva scartato come mosso (4 su 20 in una scansione reale).
    scale = 480 / max(1, min(h, w))
    small = cv2.resize(image_bgr, None, fx=min(1.0, scale), fy=min(1.0, scale)) \
        if scale < 1 else image_bgr
    grey = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    sharpness = float(cv2.Laplacian(grey, cv2.CV_64F).var())
    clipped = float((grey >= 250).mean())
    reasons = []
    if min(h, w) < limits.min_short_side_px:
        reasons.append(f"risoluzione troppo bassa ({w}×{h})")
    if sharpness < MIN_SHARPNESS:
        reasons.append("foto mossa o sfocata")
    if clipped > MAX_CLIPPED_FRACTION:
        reasons.append("foto bruciata dalla luce")
    return ScanFrameQuality(sharpness=round(sharpness, 1), exposure_clipped=round(clipped, 4),
                            width=w, height=h, reasons=reasons)


def angular_separation(a, b):
    """Distanza angolare fra due direzioni di ripresa, sulla sfera."""
    az1, el1 = math.radians(a[0]), math.radians(a[1])
    az2, el2 = math.radians(b[0]), math.radians(b[1])
    v1 = (math.cos(el1) * math.cos(az1), math.cos(el1) * math.sin(az1), math.sin(el1))
    v2 = (math.cos(el2) * math.cos(az2), math.cos(el2) * math.sin(az2), math.sin(el2))
    return math.degrees(math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(v1, v2))))))


def intrinsics_from_exif(width, height, focal_35mm):
    """Focale in pixel dalla focale equivalente 35 mm scritta nell'EXIF.

    Il fotogramma 35 mm è largo 36 mm, quindi f_px = f35 · larghezza / 36. È un
    dato molto migliore di qualunque stima: su un bersaglio planare la focale è
    mal condizionata, e sbagliarla gonfia la ricostruzione.
    """
    if not focal_35mm:
        return None
    f = float(focal_35mm) * max(width, height) / 36.0
    return CameraIntrinsics(fx=f, fy=f, cx=width / 2.0, cy=height / 2.0,
                            ref_width=width, ref_height=height, dist=[],
                            source="exif", reduced_accuracy=False)


def frame_intrinsics(session, meta, width, height):
    """Intrinseci giusti per QUESTO fotogramma.

    La focale dell'EXIF vale solo per la foto che la porta. I fotogrammi del video
    dal vivo non hanno EXIF e hanno un campo visivo diverso (l'iPhone ritaglia il
    video per stabilizzarlo): applicare loro la focale di una foto singola sbagliava
    del 10% (1280 px contro 1405 calibrati), le pose uscivano storte e il volume
    veniva scavato nei posti sbagliati. Gli intrinseci di sessione valgono quindi
    solo per i fotogrammi senza EXIF.
    """
    if meta is not None and meta.focal_35mm:
        return intrinsics_from_exif(width, height, meta.focal_35mm)
    return session.intrinsics


def intrinsics_for(session, image_shape, views):
    """Intrinseci di sessione per i fotogrammi senza EXIF: calibrazione dalle viste
    planari, altrimenti un campo visivo tipico dichiarando la minore precisione."""
    h, w = image_shape[:2]
    spec = load_mat_spec()
    estimated = calibrate_from_views(views, (w, h), spec) if len(views) >= 3 else None
    if estimated is not None:
        K, dist = estimated
        return CameraIntrinsics(fx=float(K[0, 0]), fy=float(K[1, 1]), cx=float(K[0, 2]),
                                cy=float(K[1, 2]), ref_width=w, ref_height=h,
                                dist=[float(x) for x in dist],
                                source="planar_refined", reduced_accuracy=False)
    K = guess_intrinsics(w, h)
    return CameraIntrinsics(fx=float(K[0, 0]), fy=float(K[1, 1]), cx=float(K[0, 2]),
                            cy=float(K[1, 2]), ref_width=w, ref_height=h, dist=[],
                            source="fallback_fov", reduced_accuracy=True)


def matrix_of(intrinsics: CameraIntrinsics, width: int = 0, height: int = 0):
    """Matrice della fotocamera adattata al fotogramma che si sta esaminando.

    Gli intrinseci valgono per l'immagine da cui sono stati ricavati. Applicarli
    a un fotogramma di dimensioni o orientamento diversi è l'errore che rendeva
    inutilizzabile la scansione, in due modi distinti misurati su foto reali:

    - telefono ruotato: il centro ottico restava quello del verticale (900, 1200)
      anche sulle foto orizzontali, dove vale (1200, 900). Errore di riproiezione
      da 20-27 px, contro 2-4 px col centro corretto: tutte le foto orizzontali
      venivano rifiutate;
    - anteprime della guida: 720 px contro i 2400 px degli scatti, con la focale
      piena applicata a un'immagine tre volte più piccola. Errore di 21 px, cioè
      la guida non poteva mai diventare verde.

    Qui gli intrinseci vengono riportati alla geometria del fotogramma: scala per
    la risoluzione, scambio degli assi per la rotazione di 90°.
    """
    fx, fy, cx, cy = intrinsics.fx, intrinsics.fy, intrinsics.cx, intrinsics.cy
    ref_w, ref_h = intrinsics.ref_width, intrinsics.ref_height
    if width and height and ref_w and ref_h:
        rotated = (width >= height) != (ref_w >= ref_h)
        if rotated:
            # ruotando di 90° gli assi del sensore si scambiano, e con essi lo
            # scarto del centro ottico dal centro dell'immagine
            fx, fy = fy, fx
            dx, dy = cx - ref_w / 2.0, cy - ref_h / 2.0
            ref_w, ref_h = ref_h, ref_w
            cx, cy = ref_w / 2.0 + dy, ref_h / 2.0 + dx
        scale_x, scale_y = width / ref_w, height / ref_h
        fx, fy = fx * scale_x, fy * scale_y
        cx, cy = cx * scale_x, cy * scale_y
    return np.array([[fx, 0, cx], [0, fy, cy], [0, 0, 1]], np.float64)


def reprojection_limit(width: int, height: int, provisional: bool = False) -> float:
    """Soglia di accettazione della posa, proporzionale alla risoluzione.

    Un errore in pixel non è confrontabile fra immagini di dimensioni diverse: lo
    stesso scatto a 2400 px e a 720 px produce errori in rapporto 3:1, perché la
    localizzazione dell'angolo di un marker sbaglia di una frazione costante del
    fotogramma, non di un numero fisso di pixel.

    Il valore di riferimento non è arbitrario: misurato su venti foto reali di un
    tappetino stampato, con intrinseci corretti, l'errore sta fra 1,2 e 3,8 px su
    lato lungo 2400. La soglia precedente di 2,0 px era sotto il rumore di fondo
    del metodo — carta non perfettamente piana, tolleranza di stampa, marker da
    26 mm — e scartava metà degli scatti buoni.
    """
    base = PROVISIONAL_REPROJ_LIMIT_PX if provisional else DEFAULT_REPROJ_LIMIT_PX
    longest = max(width, height) or REFERENCE_LONG_SIDE_PX
    return base * longest / REFERENCE_LONG_SIDE_PX


MIN_MARKERS = 2                 # un marker solo da 26 mm dà pose ambigue (IPPE)
# Camminando si tiene il telefono alto: in una scansione reale 13 foto su 15 erano
# fra 50° e 73°, e l'altezza è uscita 62 mm invece di 23. Oltre questo numero di
# viste alte, un'altra vista alta non aggiunge nulla: la guida chiede di abbassarsi.
ENOUGH_HIGH_VIEWS = 8
HIGH_VIEW_ELEVATION = 45.0
ENOUGH_HIGH_REASON = "abbastanza viste dall'alto: abbassa il telefono quasi a filo del tavolo"


def analyse_frame(image_bgr, session, limits, spec=None, focal_35mm=None, exclude_frame_id=None):
    """Posa e qualità di un fotogramma. Restituisce (pose, quality).

    `exclude_frame_id`: lo scatto stesso, se è già in sessione (reinvio dopo una
    rete caduta). Senza, veniva giudicato «vista già acquisita» rispetto a sé stesso.
    """
    spec = spec or load_mat_spec()
    quality = measure_quality(image_bgr, limits)
    grey = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    ids, corners = detect_markers(grey, spec)
    if len(ids) == 0:
        quality.reasons.append("tappetino non inquadrato")
        return None, quality
    if len(ids) < MIN_MARKERS:
        # quattro angoli ravvicinati non fissano bene l'inclinazione: la posa può
        # «ribaltarsi» e scavare il volume dal lato sbagliato
        quality.reasons.append("serve almeno due marker interi nell'inquadratura")
        return None, quality
    frame_h, frame_w = image_bgr.shape[:2]
    if focal_35mm:
        intrinsics = intrinsics_from_exif(frame_w, frame_h, focal_35mm)   # solo per questo scatto
    else:
        intrinsics = session.intrinsics
        # «exif» qui è un residuo delle versioni precedenti: non vale per il video
        if intrinsics is None or intrinsics.source == "exif":
            intrinsics = intrinsics_for(session, image_bgr.shape, [(ids, corners)])
        session.intrinsics = intrinsics
    K = matrix_of(intrinsics, frame_w, frame_h)
    dist = np.array(intrinsics.dist) if intrinsics.dist else None
    limit = reprojection_limit(frame_w, frame_h, provisional=intrinsics.reduced_accuracy)
    try:
        rvec, tvec, error, used = estimate_pose(ids, corners, spec, K, dist, reproj_limit=limit)
    except PoseError as exc:
        quality.reasons.append(exc.message.rstrip("."))
        return None, quality
    position = camera_position_mm(rvec, tvec)
    azimuth, elevation, distance = spherical_from_position(position)
    pose = CameraPose(rvec=[float(x) for x in rvec], tvec=[float(x) for x in tvec],
                      reprojection_error_px=round(error, 3), azimuth_deg=round(azimuth, 2),
                      elevation_deg=round(elevation, 2), distance_mm=round(distance, 1),
                      markers_used=used)
    for other in session.frames:
        if other.frame_id == exclude_frame_id:
            continue
        if other.pose and other.state == "accepted":
            if angular_separation((azimuth, elevation),
                                  (other.pose.azimuth_deg, other.pose.elevation_deg)) \
                    < MIN_ANGULAR_SEPARATION:
                quality.reasons.append("vista già acquisita: spostati di più")
                break
    high = sum(1 for o in session.frames if o.frame_id != exclude_frame_id and o.pose
               and o.state == "accepted" and o.pose.elevation_deg >= HIGH_VIEW_ELEVATION)
    if elevation >= HIGH_VIEW_ELEVATION and high >= ENOUGH_HIGH_VIEWS:
        quality.reasons.append(ENOUGH_HIGH_REASON)
    return pose, quality


def update_coverage(session) -> ScanCoverage:
    poses = [(f.pose.azimuth_deg, f.pose.elevation_deg) for f in session.frames
             if f.pose and f.state == "accepted"]
    info = coverage(poses)
    return ScanCoverage(covered_sectors=info["covered_sectors"],
                        elevation_bands=info["elevation_bands"],
                        largest_gap_deg=info["largest_gap_deg"],
                        coverage_score=info["coverage_score"],
                        missing_views=missing_views(poses),
                        next_hint=next_hint(poses))


def refine_calibration(session, store, spec=None):
    """Calibra sugli scatti raccolti e ricalcola tutte le pose.

    Durante la cattura gli intrinseci sono una stima da campo visivo tipico, che
    su un telefono qualunque sbaglia parecchio: le pose provvisorie servono solo a
    guidare la copertura. Qui si usa l'insieme completo di viste planari per
    ottenere la focale vera e si rifanno le pose con la soglia stretta.
    """
    spec = spec or load_mat_spec()
    detections, metas, sizes = [], [], []
    for meta in sorted(session.frames, key=lambda f: f.filename):
        if meta.state == "excluded":
            continue
        path = store.frames_dir(session.id) / meta.filename
        image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            continue
        ids, corners = detect_markers(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), spec)
        if len(ids) >= 1:
            detections.append((ids, corners))
            metas.append(meta)
            sizes.append((image.shape[1], image.shape[0]))
    if not metas:
        return session.intrinsics

    # Si calibra solo sui fotogrammi senza EXIF (il video): le foto con EXIF hanno
    # già la loro focale e un campo visivo diverso.
    plain = [i for i, m in enumerate(metas) if not m.focal_35mm]
    # cv2.calibrateCamera accetta una sola dimensione d'immagine: mescolare scatti
    # verticali e orizzontali darebbe intrinseci privi di senso. Si calibra sul
    # gruppo più numeroso e si adatta poi ogni singolo fotogramma.
    landscape = [i for i in plain if sizes[i][0] >= sizes[i][1]]
    portrait = [i for i in plain if sizes[i][0] < sizes[i][1]]
    group = landscape if len(landscape) >= len(portrait) else portrait
    size = sizes[group[0]] if group else sizes[0]
    calibration_views = [detections[i] for i in group
                         if len(detections[i][0]) >= 2 and sizes[i] == size]
    calibrated = (calibrate_from_views(calibration_views, size, spec)
                  if len(calibration_views) >= 3 else None)
    if calibrated is not None:
        K, dist = calibrated
        session.intrinsics = CameraIntrinsics(
            fx=float(K[0, 0]), fy=float(K[1, 1]), cx=float(K[0, 2]), cy=float(K[1, 2]),
            ref_width=size[0], ref_height=size[1],
            dist=[float(x) for x in dist], source="planar_refined", reduced_accuracy=False)
    elif plain and (session.intrinsics is None or session.intrinsics.source == "exif"):
        K = guess_intrinsics(*sizes[plain[0]])
        session.intrinsics = CameraIntrinsics(
            fx=float(K[0, 0]), fy=float(K[1, 1]), cx=float(K[0, 2]), cy=float(K[1, 2]),
            ref_width=sizes[plain[0]][0], ref_height=sizes[plain[0]][1], dist=[],
            source="fallback_fov", reduced_accuracy=True)
    for meta, (ids, corners), (frame_w, frame_h) in zip(metas, detections, sizes):
        # ogni fotogramma ha la sua geometria: la matrice va adattata al suo
        # orientamento e alla sua risoluzione, non presa tale e quale
        intrinsics = frame_intrinsics(session, meta, frame_w, frame_h)
        if intrinsics is None:
            continue
        K = matrix_of(intrinsics, frame_w, frame_h)
        dist = np.array(intrinsics.dist) if intrinsics.dist else None
        limit = reprojection_limit(frame_w, frame_h, provisional=intrinsics.reduced_accuracy)
        try:
            rvec, tvec, error, used = estimate_pose(ids, corners, spec, K, dist,
                                                    reproj_limit=limit)
        except PoseError as exc:
            meta.state = "rejected"
            meta.quality.reasons = [exc.message.rstrip(".")]
            meta.pose = None
            continue
        azimuth, elevation, distance = spherical_from_position(camera_position_mm(rvec, tvec))
        meta.pose = CameraPose(rvec=[float(x) for x in rvec], tvec=[float(x) for x in tvec],
                               reprojection_error_px=round(error, 3),
                               azimuth_deg=round(azimuth, 2), elevation_deg=round(elevation, 2),
                               distance_mm=round(distance, 1), markers_used=used)
        if meta.state == "rejected" and not meta.quality.reasons:
            meta.state = "accepted"
    return session.intrinsics


def usable_frames(session, store, spec=None, progress=None):
    """Fotogrammi accettati con posa valida, con la silhouette calcolata.

    È la fase più lenta della ricostruzione (GrabCut su ogni scatto a piena
    risoluzione): riporta l'avanzamento, altrimenti l'utente resta minuti davanti
    a un messaggio immobile.
    """
    spec = spec or load_mat_spec()
    out, rejected = [], []
    candidates = sorted(session.frames, key=lambda f: f.filename)
    for done, meta in enumerate(candidates):                        # ordine stabile
        if progress:
            progress(done / max(1, len(candidates)))
        if meta.state != "accepted" or meta.pose is None:
            rejected.append(meta)
            continue
        data = (store.frames_dir(session.id) / meta.filename).read_bytes()
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        intrinsics = frame_intrinsics(session, meta, image.shape[1], image.shape[0]) \
            if image is not None else None
        if intrinsics is None:
            rejected.append(meta)
            continue
        dist = np.array(intrinsics.dist) if intrinsics.dist else None
        K = matrix_of(intrinsics, image.shape[1], image.shape[0])
        silhouette, info = segment_frame(image, spec, meta.pose.rvec, meta.pose.tvec, K, dist)
        verdict, reason = silhouette_verdict(info)
        if meta.mask_edits:
            silhouette = apply_mask_edits(silhouette, meta.mask_edits)
            verdict = "verde"
        if verdict == "rosso":
            rejected.append(meta)
            continue
        out.append({"silhouette": silhouette, "rvec": meta.pose.rvec, "tvec": meta.pose.tvec,
                    "K": K, "dist": dist, "azimuth_deg": meta.pose.azimuth_deg,
                    "elevation_deg": meta.pose.elevation_deg, "frame_id": meta.frame_id,
                    "width": image.shape[1], "height": image.shape[0],
                    "reprojection_error_px": meta.pose.reprojection_error_px})
    return out, rejected
