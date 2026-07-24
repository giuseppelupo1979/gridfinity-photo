import base64, io, math, uuid
from dataclasses import dataclass
import cv2
import numpy as np
from PIL import Image, ImageFilter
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
    parallax: float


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


def segment_object(rectified, sensitivity=.5):
    lab = cv2.cvtColor(rectified, cv2.COLOR_BGR2LAB).astype(np.float32)
    h, w = lab.shape[:2]
    ring = np.zeros((h, w), np.uint8)
    t = max(10, int(min(h, w) * .05))
    ring[:t] = ring[-t:] = 1; ring[:, :t] = ring[:, -t:] = 1
    bg = np.median(lab[ring == 1], axis=0)
    delta = lab - bg
    dist = np.sqrt(delta[:, :, 0] ** 2 * .55 + delta[:, :, 1] ** 2 + delta[:, :, 2] ** 2)
    threshold = 10 + sensitivity * 24
    mask = (dist > threshold).astype(np.uint8) * 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k, iterations=2)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    candidates = []
    for i in range(1, count):
        x, y, ww, hh, area = stats[i]
        if x > 1 and y > 1 and x + ww < w - 1 and y + hh < h - 1:
            candidates.append((area, i))
    if not candidates:
        raise DetectionError("object_not_found")
    mask = np.where(labels == max(candidates)[1], 255, 0).astype(np.uint8)
    gc = np.where(mask > 0, cv2.GC_PR_FGD, cv2.GC_PR_BGD).astype(np.uint8)
    gc[ring == 1] = cv2.GC_BGD
    try:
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


def outline_from_mask(mask, simplify=.3, mode="raw", smooth=False, parallax=1.0, corner_radius=3.0):
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        raise DetectionError("object_not_found")
    c = max(contours, key=cv2.contourArea)
    c = cv2.approxPolyDP(c, simplify / MM_PER_PX, True)[:, 0].astype(float) * MM_PER_PX
    poly = Polygon(c).buffer(0)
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
    centroid = pts.mean(axis=0)
    pts = centroid + (pts - centroid) * parallax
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


def exif_distance(data, image_width, sheet_width_px, sheet_width_mm, fallback, declared_focal_35mm=None):
    try:
        f35 = declared_focal_35mm
        if not f35:
            im = Image.open(io.BytesIO(data))
            exif = im.getexif()
            # FocalLengthIn35mmFilm sta nella sub-IFD Exif nelle foto reali, in IFD0 in alcuni encoder
            f35 = exif.get(41989) or exif.get_ifd(0x8769).get(41989)
        if f35:
            fpx = float(f35) * image_width / 36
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
    sheet_width_px = (np.linalg.norm(quad[1]-quad[0]) + np.linalg.norm(quad[2]-quad[3])) / 2
    distance, exif = exif_distance(data, image.shape[1], sheet_width_px, 210 if portrait else 297,
                                    options.distance_mm, options.focal_35mm)
    scale = float(max(.1, (distance-options.object_height_mm)/distance)) if options.parallax_enabled else 1.0
    outline = outline_from_mask(mask, options.simplify_mm, options.shape_mode, options.smooth, scale, options.corner_radius_mm)
    aid = uuid.uuid4().hex
    ANALYSES[aid] = AnalysisState(rect, mask, portrait, options, scale)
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
