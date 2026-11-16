"""Silhouette dell'oggetto in ogni fotogramma della scansione.

Generalizza la pipeline LAB + GrabCut della foto singola, con una differenza
sostanziale: qui la posa della fotocamera è nota, quindi si sa esattamente dove
finisce il tappetino nell'immagine. Fuori da lì non si può dire nulla di certo.

Tre classi, non due:
  OBJECT      pixel dell'oggetto
  BACKGROUND  tappetino: fondo certo, autorizzato a scavare il volume
  UNCERTAIN   fuori dal tappetino (la stanza) o colore ambiguo: NON scava

La distinzione è il cuore della robustezza. Nelle viste basse — quelle che
servono per misurare l'altezza — la parte alta dell'oggetto si staglia contro
la stanza, non contro il foglio: trattare quei pixel come fondo mangerebbe
l'oggetto. Meglio un ingombro abbondante che un oggetto amputato.
"""
import cv2
import numpy as np
from .camera_pose import project_points_mm
from .visual_hull import BACKGROUND, OBJECT, UNCERTAIN

# Quanto può scurirsi il tappetino restando "ombra". Era 26: su una scansione reale
# l'ombra morbida attorno a un caricatore nero scendeva fino a -75, finiva nella
# sagoma e allargava l'impronta di 10-16 mm. Un oggetto scuro sta sotto -120.
SHADOW_LIGHTNESS_DROP = 90
SHADOW_MAX_CHROMA = 5


def mat_plane_mask(shape, spec, rvec, tvec, K, dist=None, margin_mm=2.0):
    """Regione dell'immagine occupata dal tappetino, dalla posa nota."""
    w_mm, h_mm = spec["page_mm"]
    half_w, half_h = w_mm / 2 - margin_mm, h_mm / 2 - margin_mm
    corners = np.array([[-half_w, -half_h, 0], [half_w, -half_h, 0],
                        [half_w, half_h, 0], [-half_w, half_h, 0]], np.float64)
    uv = project_points_mm(corners, rvec, tvec, K, dist)
    mask = np.zeros(shape[:2], np.uint8)
    cv2.fillConvexPoly(mask, np.rint(uv).astype(np.int32), 255)
    return mask


def marker_mask(shape, spec, rvec, tvec, K, dist=None, grow_mm=3.0):
    """Marker e righello: stampati sul foglio, non sono oggetto. Vanno tolti o
    ogni marker verrebbe scambiato per una parte dell'oggetto."""
    mask = np.zeros(shape[:2], np.uint8)
    for m in spec["markers"]:
        cx, cy = m["center_mm"]; half = m["size_mm"] / 2 + grow_mm
        quad = np.array([[cx - half, cy - half, 0], [cx + half, cy - half, 0],
                         [cx + half, cy + half, 0], [cx - half, cy + half, 0]], np.float64)
        cv2.fillConvexPoly(mask, np.rint(project_points_mm(quad, rvec, tvec, K, dist))
                           .astype(np.int32), 255)
    ruler = spec.get("ruler")
    if ruler:
        (x0, y0), (x1, y1) = ruler["from_mm"], ruler["to_mm"]
        pad = 6.0
        quad = np.array([[x0 - pad, y0 - pad, 0], [x1 + pad, y0 - pad, 0],
                         [x1 + pad, y1 + pad, 0], [x0 - pad, y1 + pad, 0]], np.float64)
        cv2.fillConvexPoly(mask, np.rint(project_points_mm(quad, rvec, tvec, K, dist))
                           .astype(np.int32), 255)
    return mask


def object_zone_mask(shape, spec, rvec, tvec, K, dist=None, margin_mm=6.0):
    """Zona centrale in cui l'utente appoggia l'oggetto."""
    zone = spec["object_zone_mm"]
    half_w = zone["width"] / 2 + margin_mm
    half_h = zone["height"] / 2 + margin_mm
    quad = np.array([[-half_w, -half_h, 0], [half_w, -half_h, 0],
                     [half_w, half_h, 0], [-half_w, half_h, 0]], np.float64)
    mask = np.zeros(shape[:2], np.uint8)
    cv2.fillConvexPoly(mask, np.rint(project_points_mm(quad, rvec, tvec, K, dist))
                       .astype(np.int32), 255)
    return mask


def segment_frame(image, spec, rvec, tvec, K, dist=None, sensitivity=0.5,
                  shadow_rejection=True, refine=True):
    """Silhouette a tre stati per un fotogramma. `image` in BGR.

    Restituisce (silhouette, info) dove silhouette ha valori OBJECT/BACKGROUND/
    UNCERTAIN e info riporta le frazioni utili a giudicare la maschera.
    """
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    h, w = image.shape[:2]
    mat = mat_plane_mask(image.shape, spec, rvec, tvec, K, dist)
    markers = marker_mask(image.shape, spec, rvec, tvec, K, dist)
    zone = object_zone_mask(image.shape, spec, rvec, tvec, K, dist)

    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    # colore del foglio preso dove il tappetino è certamente libero: dentro il mat,
    # fuori dalla zona dell'oggetto e lontano dai marker
    free = (mat > 0) & (zone == 0) & (markers == 0)
    if free.sum() < 500:
        free = (mat > 0) & (markers == 0)
    if free.sum() < 100:
        return np.full((h, w), UNCERTAIN, np.uint8), {"mat_visible": 0.0, "object_ratio": 0.0,
                                                      "reason": "tappetino non inquadrato"}
    paper = np.median(lab[free], axis=0)

    def distance_from(colour):
        d = lab - colour
        return np.sqrt(d[:, :, 0] ** 2 * .55 + d[:, :, 1] ** 2 + d[:, :, 2] ** 2)

    threshold = 10 + sensitivity * 24
    inside = mat > 0
    outside = ~inside

    # Ogni criterio vale solo nella sua regione: rispetto alla carta bianca tutta la
    # stanza risulta "diversa", quindi applicare il modello del foglio fuori dal
    # tappetino marcherebbe come oggetto l'intera inquadratura.
    candidate = np.zeros(inside.shape, bool)
    candidate[inside] = distance_from(paper)[inside] > threshold
    shadow = np.zeros(inside.shape, bool)
    if shadow_rejection:
        # un'ombra è più scura ma dello stesso colore: cala L, non a e b
        d = lab - paper
        chroma = np.sqrt(d[:, :, 1] ** 2 + d[:, :, 2] ** 2)
        # croma misurata sulle ombre reali: al massimo 3,2. Un oggetto anche solo
        # leggermente colorato sta sopra (quello chiaro dei test: 9,5)
        shadow = (d[:, :, 0] < 0) & (d[:, :, 0] > -SHADOW_LIGHTNESS_DROP) & (chroma < SHADOW_MAX_CHROMA)
        candidate &= ~shadow

    # Fuori dal tappetino c'è la stanza. Ignorarla renderebbe inutili le viste basse,
    # che sono proprio quelle che misurano l'altezza: lì la parte alta dell'oggetto
    # si staglia contro l'ambiente, non contro il foglio. Si modella quindi anche il
    # fondo della stanza, e si scaverà solo se il contrasto risulta netto.
    room = np.median(lab[outside], axis=0) if outside.sum() > 500 else None
    if room is not None:
        candidate[outside] = distance_from(room)[outside] > threshold * 1.6

    raw = (candidate & (markers == 0)).astype(np.uint8) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    raw = cv2.morphologyEx(raw, cv2.MORPH_OPEN, kernel)
    raw = cv2.morphologyEx(raw, cv2.MORPH_CLOSE, kernel, iterations=2)

    count, labels, stats, _ = cv2.connectedComponentsWithStats(raw)
    best, best_area = 0, 0
    for i in range(1, count):
        area = stats[i, cv2.CC_STAT_AREA]
        blob = labels == i
        if area > best_area and (blob & (zone > 0)).sum() > area * 0.3:
            best, best_area = i, area
    if best == 0:
        return np.where(mat > 0, BACKGROUND, UNCERTAIN).astype(np.uint8), \
            {"mat_visible": float((mat > 0).mean()), "object_ratio": 0.0,
             "reason": "nessun oggetto isolato"}
    obj = (labels == best).astype(np.uint8) * 255
    obj = cv2.morphologyEx(obj, cv2.MORPH_CLOSE, kernel, iterations=2)

    if refine:
        seed = obj
        obj = _grabcut(image, obj, mat, markers)
        # GrabCut può accendere zone lontane dello stesso colore (bordo del foglio,
        # scarpe, mobili: visto su foto reali). Conta solo ciò che tocca il seme.
        obj = _connected_to(obj, seed)
    obj = _solid(obj)
    obj[markers > 0] = 0                      # grabCut può sconfinare sui marker

    # quanto l'oggetto si distingue dalla stanza: decide se fuori dal tappetino si
    # può scavare o se conviene astenersi
    contrast = None
    if room is not None and obj.any():
        contrast = float(np.linalg.norm(np.median(lab[obj > 0], axis=0) - room))
    room_is_certain = contrast is not None and contrast > threshold * 2.0

    silhouette = np.full((h, w), UNCERTAIN, np.uint8)
    silhouette[mat > 0] = BACKGROUND          # il tappetino è sempre fondo certo
    if room_is_certain:
        silhouette[outside] = BACKGROUND
    # Un anello sottile attorno all'oggetto resta incerto: il bordo non si conosce
    # al pixel. Sottile per forza: ogni pixel di alone non scavato gonfia il volume,
    # e con un anello spesso il box di prova usciva 96 mm invece di 80.
    halo = cv2.dilate(obj, np.ones((3, 3), np.uint8), iterations=1) & ~obj
    silhouette[halo > 0] = UNCERTAIN
    silhouette[markers > 0] = UNCERTAIN       # sui marker non si giudica
    silhouette[obj > 0] = OBJECT

    info = {"mat_visible": float((mat > 0).mean()),
            "object_ratio": float((silhouette == OBJECT).mean()),
            "uncertain_ratio": float((silhouette == UNCERTAIN).mean()),
            "room_contrast": round(contrast, 1) if contrast is not None else None,
            "room_is_certain": bool(room_is_certain),
            "touches_border": bool(_touches_border(obj)),
            "reason": ""}
    return silhouette, info


def _grabcut(image, seed, mat, markers, iterations=2):
    """Rifinisce il bordo. Semi: sicuro-oggetto al centro della macchia, sicuro-fondo
    sul tappetino lontano dall'oggetto."""
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    sure_fg = cv2.erode(seed, kernel, iterations=2)
    near = cv2.dilate(seed, kernel, iterations=3)
    # La fascia attorno al seme parte come probabile FONDO: come probabile oggetto
    # insegnava a GrabCut il colore della carta e dell'ombra, e la sagoma si gonfiava.
    gc = np.full(seed.shape, cv2.GC_PR_BGD, np.uint8)
    gc[seed > 0] = cv2.GC_PR_FGD
    gc[sure_fg > 0] = cv2.GC_FGD
    gc[(mat > 0) & (near == 0)] = cv2.GC_BGD
    if (gc == cv2.GC_FGD).sum() < 50 or (gc == cv2.GC_BGD).sum() < 50:
        return seed
    try:
        # GrabCut parte da un k-means col generatore casuale di OpenCV: senza seme fisso
        # la stessa foto dava misure diverse fino a 0,7 mm da una volta all'altra
        cv2.setRNGSeed(0)
        cv2.grabCut(image, gc, None, np.zeros((1, 65)), np.zeros((1, 65)), iterations,
                    cv2.GC_INIT_WITH_MASK)
    except cv2.error:
        return seed
    out = np.where((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    return out if out.any() else seed


def _solid(mask):
    """La sagoma di un oggetto pieno non ha buchi. Una parte grigio neutro in mezzo
    all'oggetto (la piastrina metallica di un caricatore) somiglia a un'ombra e
    restava un buco: attraverso quel buco ogni vista dall'alto scavava un tunnel
    dentro l'oggetto, e l'altezza usciva 18 mm invece di 23. Si riempiono i buchi e
    si chiudono le tacche strette sul bordo (la stessa piastrina vista di taglio)."""
    from scipy import ndimage
    if not mask.any():
        return mask
    size = max(15, int(round(min(mask.shape[:2]) * .015)) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    return ndimage.binary_fill_holes(closed > 0).astype(np.uint8) * 255


def _connected_to(mask, seed):
    count, labels = cv2.connectedComponents((mask > 0).astype(np.uint8))
    keep = np.unique(labels[(seed > 0) & (mask > 0)])
    keep = keep[keep > 0]
    if not len(keep):
        return mask
    return np.isin(labels, keep).astype(np.uint8) * 255


def _touches_border(mask, band=2):
    return bool(mask[:band].any() or mask[-band:].any() or mask[:, :band].any()
                or mask[:, -band:].any())


def silhouette_verdict(info, min_object_ratio=0.0008, max_object_ratio=0.6):
    """verde / giallo / rosso, con il motivo in italiano.

    Una maschera vuota, piena o che esce dal fotogramma non va usata in
    automatico: falserebbe il volume senza che nessuno se ne accorga.
    """
    ratio = info.get("object_ratio", 0.0)
    if info.get("reason"):
        return "rosso", info["reason"]
    if ratio < min_object_ratio:
        return "rosso", "oggetto non riconosciuto nella foto"
    if ratio > max_object_ratio:
        return "rosso", "la maschera copre quasi tutta la foto"
    if info.get("touches_border"):
        return "giallo", "l'oggetto tocca il bordo della foto: inquadralo tutto"
    if info.get("uncertain_ratio", 0.0) > 0.45:
        return "giallo", "gran parte dell'inquadratura è fuori dal tappetino"
    return "verde", ""


def apply_mask_edits(silhouette, edits, radius_default=12):
    """Correzioni manuali dal pennello del desktop, in coordinate immagine."""
    out = silhouette.copy()
    for edit in edits or []:
        try:
            x, y = int(edit["x"]), int(edit["y"])
            r = int(edit.get("radius", radius_default))
            value = OBJECT if edit.get("mode") == "add" else BACKGROUND
        except (KeyError, TypeError, ValueError):
            continue
        cv2.circle(out, (x, y), max(1, r), int(value), -1)
    return out
