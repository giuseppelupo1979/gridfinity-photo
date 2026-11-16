import base64, io, math, uuid
from dataclasses import dataclass
import cv2
import numpy as np
from PIL import Image, ImageFilter
from shapely import affinity
from shapely.geometry import Polygon
from .models import AnalyzeOptions

MM_PER_PX = 0.1
ANALYSES: dict[str, "AnalysisState"] = {}
MAX_ANALYSES = 8  # ogni voce tiene ~25 MB di immagine rettificata


class DetectionError(Exception):
    pass


@dataclass
class AnalysisState:
    rectified: np.ndarray
    mask: np.ndarray
    portrait: bool
    options: AnalyzeOptions
    parallax: tuple | None              # (scala, punto sotto l'obiettivo in mm)


def order_corners(points):
    p = np.asarray(points, np.float32)
    c = p.mean(axis=0)
    angles = np.arctan2(p[:, 1] - c[1], p[:, 0] - c[0])
    p = p[np.argsort(angles)]
    start = np.argmin(p.sum(axis=1))
    p = np.roll(p, -start, axis=0)
    if p[1, 0] < p[-1, 0]:
        p = p[[0, 3, 2, 1]]
    return p


def detect_sheet(image):
    scale = min(1, 2000 / max(image.shape[:2]))
    small = cv2.resize(image, None, fx=scale, fy=scale) if scale < 1 else image
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    edge = cv2.Canny(cv2.bilateralFilter(gray, 9, 50, 50), 40, 120)
    edge = cv2.dilate(edge, np.ones((5, 5), np.uint8), iterations=2)
    contours, _ = cv2.findContours(edge, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    frame_area = small.shape[0] * small.shape[1]
    quads = []
    for contour in contours:
        if cv2.contourArea(contour) < frame_area * .2:
            continue
        approx = cv2.approxPolyDP(contour, .02 * cv2.arcLength(contour, True), True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            quads.append((cv2.contourArea(approx), approx[:, 0] / scale))
    if not quads:
        raise DetectionError("sheet_not_found")
    return order_corners(max(quads, key=lambda x: x[0])[1])


def rectify(image, quad):
    q = order_corners(quad)
    top = np.linalg.norm(q[1] - q[0]); side = np.linalg.norm(q[3] - q[0])
    portrait = side >= top
    w, h = (2100, 2970) if portrait else (2970, 2100)
    dst = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    matrix = cv2.getPerspectiveTransform(q.astype(np.float32), dst)
    return cv2.warpPerspective(image, matrix, (w, h)), portrait, matrix


# L'utente scrive l'altezza totale; in foto però il contorno esterno è la fascia dove
# l'oggetto è più largo, che per bordi arrotondati sta a metà altezza. Correggere con
# l'altezza intera stringeva troppo: su un caricatore alto 23 mm e largo 106 la tasca
# usciva 104,3. Con metà: 106,4-106,9. Per pareti dritte resta ~1 mm in eccesso, la
# direzione sicura per una tasca.
PARALLAX_HEIGHT_FRACTION = .5
MIN_OBJECT_MM2 = 25            # sotto è un granello o una macchia, non l'oggetto
BORDER_BAND_PX = 30            # 3 mm: dove il foglio rettificato può includere il tavolo


def flatten_lighting(lab):
    """Toglie dal foglio l'illuminazione non uniforme.

    Il confronto col colore mediano del foglio non regge una luce che cala da un
    lato: su una foto reale il bordo sinistro era più scuro di ~30 livelli, veniva
    preso per oggetto e si saldava all'oggetto vero fino al bordo del foglio. E un
    oggetto che tocca il bordo viene scartato: restava un puntino da 2 mm.

    La luminosità della carta si stima con una superficie di secondo grado, adattata
    in modo robusto: a ogni giro si escludono i punti che non somigliano alla carta
    (l'oggetto, il tavolo ai bordi), così non spostano la stima.
    """
    L = lab[:, :, 0]
    h, w = L.shape
    step = 8
    v = L[::step, ::step].ravel().astype(np.float64)
    ys, xs = np.mgrid[0:h:step, 0:w:step]
    x = xs.ravel() / w - .5; y = ys.ravel() / h - .5
    A = np.stack([np.ones_like(x), x, y, x * x, x * y, y * y], axis=1)
    # si parte dai pixel più chiari: la carta è sempre la maggioranza, e un oggetto
    # scuro grande, incluso nella prima stima, la trascinava in basso al punto da
    # far scartare la carta stessa ai giri successivi
    keep = v >= np.percentile(v, 30)
    for _ in range(5):
        coef, *_ = np.linalg.lstsq(A[keep], v[keep], rcond=None)
        residual = v - A @ coef
        sigma = 1.4826 * np.median(np.abs(residual[keep])) + 1e-6
        keep = np.abs(residual) < max(3 * sigma, 6)
    X = (np.arange(w, dtype=np.float32) / w - .5)[None, :]
    Y = (np.arange(h, dtype=np.float32) / h - .5)[:, None]
    surface = (coef[0] + coef[1] * X + coef[2] * Y + coef[3] * X * X
               + coef[4] * X * Y + coef[5] * Y * Y).astype(np.float32)
    out = lab.copy()
    out[:, :, 0] = L - surface + np.float32(np.median(v[keep]))
    return out


def segment_object(rectified, sensitivity=.5):
    lab = flatten_lighting(cv2.cvtColor(rectified, cv2.COLOR_BGR2LAB).astype(np.float32))
    h, w = lab.shape[:2]
    ring = np.zeros((h, w), np.uint8)
    t = max(10, int(min(h, w) * .05))
    ring[:t] = ring[-t:] = 1; ring[:, :t] = ring[:, -t:] = 1
    bg = np.median(lab[ring == 1], axis=0)
    delta = lab - bg
    dist = np.sqrt(delta[:, :, 0] ** 2 * .55 + delta[:, :, 1] ** 2 + delta[:, :, 2] ** 2)
    # Come dice la spiegazione del cursore: sensibilità alta = cattura più dettagli
    # (soglia più bassa) ma tiene più ombra. Prima il calcolo era al contrario.
    threshold = 34 - sensitivity * 24
    # Ombra = carta più scura ma dello stesso colore. Misurato su una foto reale:
    # l'ombra morbida attorno a un oggetto scuro scende fino a -75 di luminosità,
    # l'oggetto sta sotto -120, e il passaggio fra i due è un salto netto. Tenendo
    # l'ombra, il contorno usciva 132 × 81 mm invece di 106 × 68.
    shadow_limit = 130 - sensitivity * 80
    chroma = np.sqrt(delta[:, :, 1] ** 2 + delta[:, :, 2] ** 2)
    shadow = (delta[:, :, 0] < 0) & (delta[:, :, 0] > -shadow_limit) & (chroma < 5)   # ombre reali: croma ≤ 3,2
    mask = ((dist > threshold) & ~shadow).astype(np.uint8) * 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k, iterations=2)
    # Il bordo del foglio rettificato può contenere qualche pixel di tavolo, se gli
    # angoli non sono perfetti: lì non si giudica, così quelle strisce non si saldano
    # all'oggetto né lo fanno risultare «a contatto col bordo».
    b = BORDER_BAND_PX
    mask[:b] = 0; mask[-b:] = 0; mask[:, :b] = 0; mask[:, -b:] = 0
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    candidates = []
    for i in range(1, count):
        x, y, ww, hh, area = stats[i]
        if x > b and y > b and x + ww < w - b and y + hh < h - b:
            candidates.append((area, i))
    min_px = MIN_OBJECT_MM2 / MM_PER_PX ** 2
    # meglio dire «non lo trovo» che consegnare una sagoma da 2 mm come se fosse buona
    if not candidates or max(candidates)[0] < min_px:
        raise DetectionError("object_not_found")
    mask = np.where(labels == max(candidates)[1], 255, 0).astype(np.uint8)
    gc = np.where(mask > 0, cv2.GC_PR_FGD, cv2.GC_PR_BGD).astype(np.uint8)
    gc[ring == 1] = cv2.GC_BGD
    try:
        # GrabCut parte da un k-means col generatore casuale di OpenCV: senza seme fisso
        # la stessa foto dava misure diverse fino a 0,7 mm da una volta all'altra
        cv2.setRNGSeed(0)
        cv2.grabCut(rectified, gc, None, np.zeros((1, 65)), np.zeros((1, 65)), 2, cv2.GC_INIT_WITH_MASK)
        mask = np.where((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    except cv2.error:
        pass
    return mask


def chaikin(points, iterations=2):
    pts = np.asarray(points)
    for _ in range(iterations):
        out = []
        for a, b in zip(pts, np.roll(pts, -1, axis=0)):
            out.extend((.75 * a + .25 * b, .25 * a + .75 * b))
        pts = np.asarray(out)
    return pts


def correct_parallax(poly, parallax):
    """Dalla sagoma vista in foto all'impronta reale.

    Vista dall'alto, la faccia superiore di un oggetto alto h appare ingrandita di
    D/(D-h) attorno al punto che sta SOTTO l'obiettivo, non attorno al centro
    dell'oggetto. Quindi la sagoma si allarga solo dai lati lontani da quel punto;
    sui lati rivolti verso di esso il bordo visibile è già quello di base, vero.
    Rimpicciolire tutto attorno al baricentro stringeva anche quei lati: su una foto
    reale 104,3 × 67,5 mm per un oggetto da 106 × 68, cioè una tasca in cui
    l'oggetto non entra. Qui si riporta la faccia superiore alla sua misura (scala
    attorno al punto sotto l'obiettivo) e si tiene solo ciò che è in entrambe.
    """
    if not parallax:
        return poly
    scale, (nx, ny) = parallax
    if scale >= 1:
        return poly
    out = poly.intersection(affinity.scale(poly, scale, scale, origin=(nx, ny))).buffer(0)
    if out.is_empty:
        return poly
    return out if out.geom_type == "Polygon" else max(out.geoms, key=lambda g: g.area)


def camera_over_sheet(image_shape, quad, sheet_w_mm, sheet_h_mm, focal_35mm=None):
    """Punto del foglio sotto l'obiettivo e altezza della fotocamera, in mm, dai
    quattro angoli. Coordinate del foglio rettificato (origine in alto a sinistra,
    y verso il basso), le stesse della maschera."""
    h, w = image_shape[:2]
    f = float(focal_35mm or 26.0) * max(w, h) / 36.0
    K = np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1]], np.float64)
    obj = np.array([[0, 0, 0], [sheet_w_mm, 0, 0], [sheet_w_mm, sheet_h_mm, 0],
                    [0, sheet_h_mm, 0]], np.float64)
    try:
        ok, rvec, tvec = cv2.solvePnP(obj, np.asarray(quad, np.float64), K, None,
                                      flags=cv2.SOLVEPNP_IPPE)
    except cv2.error:
        return None
    if not ok:
        return None
    R, _ = cv2.Rodrigues(rvec)
    cx, cy, cz = (-R.T @ tvec).ravel()
    return float(cx), float(cy), abs(float(cz))


def outline_from_mask(mask, simplify=.3, mode="raw", smooth=False, parallax=None, corner_radius=3.0):
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        raise DetectionError("object_not_found")
    c = max(contours, key=cv2.contourArea)
    c = cv2.approxPolyDP(c, simplify / MM_PER_PX, True)[:, 0].astype(float) * MM_PER_PX
    poly = correct_parallax(Polygon(c).buffer(0), parallax)
    if mode == "hull": poly = poly.convex_hull
    elif mode in ("min-rect", "rounded-rect"):
        poly = poly.minimum_rotated_rectangle
        if mode == "rounded-rect" and corner_radius > 0:
            shrunk = poly.buffer(-corner_radius)
            if not shrunk.is_empty:
                poly = shrunk.buffer(corner_radius)
    elif mode == "symmetrised":
        minx, miny, maxx, maxy = poly.bounds
        reflected = np.array([[2 * (minx + maxx) / 2 - x, y] for x, y in poly.exterior.coords])
        poly = poly.union(Polygon(reflected)).convex_hull
    pts = np.asarray(poly.exterior.coords[:-1])
    pts[:, 1] = -pts[:, 1]  # immagine y verso il basso -> modello y verso l'alto, altrimenti tasca specchiata
    if smooth: pts = chaikin(pts)
    return [[round(float(x), 3), round(float(y), 3)] for x, y in pts]


def preview(rectified, mask, outline_mm=None):
    """Anteprima con il bordo della maschera e, sopra, il contorno effettivo.

    Mostrare solo la maschera nascondeva il risultato delle scelte dell'utente:
    levigatura, modalità forma e semplificazione agiscono sul contorno, non sulla
    maschera, e l'immagine restava identica. Chi attivava «levigatura contorno»
    concludeva ragionevolmente che l'opzione non facesse nulla.
    """
    from PIL import ImageDraw
    rgb = cv2.cvtColor(rectified, cv2.COLOR_BGR2RGB)
    small = Image.fromarray(rgb).resize((420, round(420 * rgb.shape[0] / rgb.shape[1])))
    m = Image.fromarray(mask).resize(small.size)
    overlay = Image.new("RGBA", small.size, (0, 0, 0, 0))
    edge = m.filter(ImageFilter.FIND_EDGES)
    overlay.paste((255, 168, 140, 150), mask=edge)          # maschera: tenue, sullo sfondo
    if outline_mm:
        scale = small.size[0] / rectified.shape[1]
        # outline_from_mask ribalta Y (immagine giù -> modello su) lasciando l'origine
        # in alto a sinistra: le ordinate sono quindi negative e si tornano in pixel
        # cambiando semplicemente segno
        points = [(x / MM_PER_PX * scale, -y / MM_PER_PX * scale) for x, y in outline_mm]
        if len(points) >= 2:
            ImageDraw.Draw(overlay).line(points + points[:1], fill=(237, 104, 75, 255), width=2)
    small = Image.alpha_composite(small.convert("RGBA"), overlay)
    out = io.BytesIO(); small.save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


def apply_mask_edits(mask, edits):
    """Pennello in mm sull'immagine rettificata (y verso il basso). Restituisce una
    copia: chi chiama decide se tenerla, così una correzione che svuota la maschera
    non distrugge lo stato buono."""
    out = mask.copy()
    for edit in edits:
        center = (round(edit.x_mm / MM_PER_PX), round(edit.y_mm / MM_PER_PX))
        cv2.circle(out, center, round(edit.radius_mm / MM_PER_PX), 255 if edit.mode == "add" else 0, -1)
    return out


def exif_distance(data, image_long_side, sheet_width_px, sheet_width_mm, fallback, declared_focal_35mm=None):
    try:
        f35 = declared_focal_35mm
        if not f35:
            im = Image.open(io.BytesIO(data))
            exif = im.getexif()
            # FocalLengthIn35mmFilm sta nella sub-IFD Exif nelle foto reali, in IFD0 in alcuni encoder
            f35 = exif.get(41989) or exif.get_ifd(0x8769).get(41989)
        if f35:
            # 36 mm è il lato LUNGO del fotogramma 35 mm: va riferito al lato lungo
            # dell'immagine. Con la larghezza, ogni foto verticale dava una distanza
            # del 22% più corta e una parallasse sbagliata (misurato: 202 vs 260 mm).
            fpx = float(f35) * image_long_side / 36
            # float(): sheet_width_px arriva da np.linalg.norm, i suoi scalari non sono serializzabili in JSON
            return float(fpx * sheet_width_mm / sheet_width_px), {"focal_35mm": float(f35)}
    except Exception:
        pass
    return float(fallback), {}


def analyze_bytes(data, options):
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None: raise ValueError("Formato immagine non leggibile")
    quad = order_corners(options.corners) if options.corners else detect_sheet(image)
    rect, portrait, _ = rectify(image, quad)
    mask = segment_object(rect, options.shadow_sensitivity)
    if options.mask_edits:
        mask = apply_mask_edits(mask, options.mask_edits)
    sheet_width_px = (np.linalg.norm(quad[1]-quad[0]) + np.linalg.norm(quad[2]-quad[3])) / 2
    distance, exif = exif_distance(data, max(image.shape[:2]), sheet_width_px, 210 if portrait else 297,
                                    options.distance_mm, options.focal_35mm)
    sheet_w_mm, sheet_h_mm = (210, 297) if portrait else (297, 210)
    camera = camera_over_sheet(image.shape, quad, sheet_w_mm, sheet_h_mm, exif.get("focal_35mm"))
    if camera and exif.get("focal_35mm"):
        distance = camera[2]            # altezza vera sul foglio, non la distanza obliqua
    nadir = camera[:2] if camera else (sheet_w_mm / 2, sheet_h_mm / 2)
    lifted = options.object_height_mm * PARALLAX_HEIGHT_FRACTION
    scale = float(max(.1, (distance-lifted)/distance)) if options.parallax_enabled else 1.0
    parallax = (scale, nadir) if scale < 1 else None
    outline = outline_from_mask(mask, options.simplify_mm, options.shape_mode, options.smooth, parallax, options.corner_radius_mm)
    aid = uuid.uuid4().hex
    ANALYSES[aid] = AnalysisState(rect, mask, portrait, options, parallax)
    while len(ANALYSES) > MAX_ANALYSES:
        ANALYSES.pop(next(iter(ANALYSES)))
    p = Polygon(outline); minx, miny, maxx, maxy = p.bounds
    qratio = np.linalg.norm(quad[1]-quad[0]) / np.linalg.norm(quad[3]-quad[0])
    expected = 210/297 if portrait else 297/210
    warnings = ["Prospettiva elevata: verifica gli angoli del foglio."] if abs(qratio/expected-1) > .04 else []
    return {"analysis_id": aid, "sheet_quad": quad.round(2).tolist(), "mm_per_px": MM_PER_PX,
            "outline_mm": outline, "bbox_mm": [round(maxx-minx,2), round(maxy-miny,2)],
            "area_mm2": round(p.area,2), "exif": exif, "distance_mm": round(distance,1),
            "parallax_scale": round(scale,6), "preview_png_b64": preview(rect, mask, outline), "warnings": warnings}
