"""Foto di profilo: dalla vista di lato, a filo del tavolo, i due dati della tasca.

Il contenitore non è un guanto: ha al massimo due livelli di fondo. Dalla foto di
lato servono quindi solo
  - lo SPESSORE MASSIMO, che decide profondità della tasca e altezza del bin;
  - dove l'oggetto è SOLLEVATO dal tavolo e di quanto: lì il fondo sale e lo
    sostiene. Non è «massimo meno minimo»: una pinza con testa da 20 mm e manici da
    8 mm centrati ha i manici sollevati di 6 mm, non di 12, e un mouse ha il fondo
    piatto anche se la cupola varia.

Nessun marker: la scala viene dalla lunghezza dell'oggetto, già misurata dalla foto
dall'alto. Lo sfondo deve essere chiaro e uniforme (un foglio in piedi dietro,
il telefono appoggiato sul foglio su cui sta l'oggetto).

Convenzione: «sinistra» nella foto di lato = estremo dell'oggetto con proiezione
minore sull'asse lungo orientato verso +X. Vale se la foto è fatta dal bordo del
foglio che nella foto dall'alto sta in basso; altrimenti si usa «Inverti».
"""
import base64, io
import cv2
import numpy as np
from PIL import Image, ImageDraw
from shapely.geometry import Polygon
from shapely.ops import unary_union
from .image_pipeline import DetectionError, flatten_lighting

MIN_LIFT_MM = 2.0          # sotto, è un bordo arrotondato o rumore: non un sollevamento
SUPPORT_MARGIN_MM = .5     # il rialzo resta un filo sotto l'oggetto: deve appoggiare la parte spessa
EDGE_TRIM_MM = 2.0         # il rialzo non arriva fino al passaggio con la parte spessa


def segment_side(image):
    """Silhouette dell'oggetto contro lo sfondo chiaro. Stessi principi della foto
    dall'alto: luce compensata, ombre neutre escluse, sagoma piena."""
    from scipy import ndimage
    h, w = image.shape[:2]
    lab = flatten_lighting(cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32))
    t = max(8, int(min(h, w) * .04))
    ring = np.zeros((h, w), bool)
    ring[:t] = True; ring[:, :t] = True; ring[:, -t:] = True      # sopra e ai lati: lo sfondo
    bg = np.median(lab[ring], axis=0)
    d = lab - bg
    dist = np.sqrt(d[..., 0] ** 2 * .55 + d[..., 1] ** 2 + d[..., 2] ** 2)
    chroma = np.hypot(d[..., 1], d[..., 2])
    shadow = (d[..., 0] < 0) & (d[..., 0] > -90) & (chroma < 5)
    mask = ((dist > 22) & ~shadow).astype(np.uint8) * 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    mask = cv2.morphologyEx(cv2.morphologyEx(mask, cv2.MORPH_OPEN, k), cv2.MORPH_CLOSE, k, iterations=2)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    # l'oggetto non tocca i lati né il bordo alto; il tavolo davanti, se si vede,
    # attraversa tutta la foto e viene scartato
    candidates = [(int(stats[i, cv2.CC_STAT_AREA]), i) for i in range(1, count)
                  if stats[i, 0] > 2 and stats[i, 1] > 2 and stats[i, 0] + stats[i, 2] < w - 2]
    if not candidates or max(candidates)[0] < h * w * .002:
        raise DetectionError("object_not_found")
    obj = (labels == max(candidates)[1]).astype(np.uint8) * 255
    obj = cv2.morphologyEx(obj, cv2.MORPH_CLOSE, cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (15, 15)))
    return ndimage.binary_fill_holes(obj > 0).astype(np.uint8) * 255


def support_line(columns, bottoms):
    """Linea del tavolo: fra i lati della forma convessa che sostengono la sagoma
    da sotto, quello su cui l'oggetto APPOGGIA per più tratto. Il lato più lungo
    non va bene: per una pinza va dalla testa alla punta dei manici, come se fosse
    inclinata, e lo spessore usciva 22,7 mm invece di 20. Assorbe una leggera
    rotazione del telefono."""
    pts = np.stack([columns, bottoms], axis=1).astype(np.float64)
    hull = cv2.convexHull(pts.astype(np.float32)).reshape(-1, 2).astype(np.float64)
    best = None
    for i in range(len(hull)):
        (x0, y0), (x1, y1) = hull[i], hull[(i + 1) % len(hull)]
        if abs(x1 - x0) < 1:
            continue
        slope = (y1 - y0) / (x1 - x0)
        if abs(slope) > np.tan(np.radians(8)):
            continue
        line = y0 + slope * (pts[:, 0] - x0)
        if (pts[:, 1] - line).max() > 1.5:          # deve stare sotto a tutti i punti
            continue
        contact = int((np.abs(pts[:, 1] - line) <= 1.5).sum())
        score = (contact, -abs(slope))
        if best is None or score > best[0]:
            best = (score, slope, y0 - slope * x0)
    if best is None:                                  # un solo punto d'appoggio: orizzontale
        return 0.0, float(bottoms.max())
    return float(best[1]), float(best[2])


def lifted_ranges(xs_mm, gaps_mm, length_mm):
    """Tratti in cui la parte inferiore sta sollevata dal tavolo, e il rialzo che li
    sostiene senza alzare la parte spessa."""
    lifted = gaps_mm >= MIN_LIFT_MM
    ranges, start = [], None
    for i, flag in enumerate(list(lifted) + [False]):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            a, b = xs_mm[start], xs_mm[i - 1]
            # un bordo arrotondato agli estremi dà un piccolo vuoto corto: va ignorato
            if b - a >= max(8.0, .08 * length_mm):
                ranges.append((a, b, float(np.percentile(gaps_mm[start:i], 10))))
            start = None
    if not ranges:
        return [], 0.0
    height = min(r[2] for r in ranges) - SUPPORT_MARGIN_MM
    height = float(np.floor(height * 2) / 2)          # mezzi millimetri
    if height < 1.0:
        return [], 0.0
    trimmed = []
    for a, b, _ in ranges:
        a2 = a + (EDGE_TRIM_MM if a > xs_mm[0] + 1 else 0)
        b2 = b - (EDGE_TRIM_MM if b < xs_mm[-1] - 1 else 0)
        if b2 - a2 > 3:
            trimmed.append([round(float(a2), 2), round(float(b2), 2)])
    return trimmed, height


def analyse_side(image, length_mm):
    """Profilo, spessore massimo e tratti sollevati da una foto di lato."""
    if length_mm <= 0:
        raise ValueError("Lunghezza dell'oggetto sconosciuta: analizza prima la foto dall'alto.")
    obj = segment_side(image)
    cols = np.nonzero(obj.any(axis=0))[0]
    tops = np.array([np.argmax(obj[:, c] > 0) for c in cols], np.float64)
    bottoms = np.array([obj.shape[0] - 1 - np.argmax(obj[::-1, c] > 0) for c in cols], np.float64)
    slope, intercept = support_line(cols, bottoms)
    base = intercept + slope * cols
    width_px = (cols[-1] - cols[0] + 1) * np.sqrt(1 + slope ** 2)
    mm_per_px = length_mm / width_px
    xs = (cols - cols[0]) * mm_per_px * np.sqrt(1 + slope ** 2)
    heights = np.clip((base - tops) * mm_per_px, 0, None)
    gaps = np.clip((base - bottoms) * mm_per_px, 0, None)
    ranges, raise_mm = lifted_ranges(xs, gaps, length_mm)
    max_mm = float(np.percentile(heights, 98))
    step = max(1, len(xs) // 120)
    profile = [[round(float(x), 2), round(float(t), 2), round(float(g), 2)]
               for x, t, g in zip(xs[::step], heights[::step], gaps[::step])]
    return {"length_mm": round(float(length_mm), 2), "max_thickness_mm": round(max_mm, 1),
            "raised_floor_mm": raise_mm, "raised_ranges_mm": ranges, "profile_mm": profile,
            "preview_png_b64": side_preview(image, obj, cols, base, ranges, xs)}


def side_preview(image, obj, cols, base, ranges, xs):
    rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    scale = 480 / rgb.shape[1]
    small = Image.fromarray(rgb).resize((480, max(1, round(rgb.shape[0] * scale)))).convert("RGBA")
    overlay = Image.new("RGBA", small.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    contours, _ = cv2.findContours(obj, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for c in contours:
        pts = [(float(x) * scale, float(y) * scale) for x, y in c[:, 0]]
        if len(pts) > 2:
            draw.line(pts + pts[:1], fill=(237, 104, 75, 255), width=2)
    draw.line([(cols[0] * scale, base[0] * scale), (cols[-1] * scale, base[-1] * scale)],
              fill=(76, 175, 125, 255), width=2)                       # linea del tavolo
    for a, b in ranges:                                                # tratti sollevati
        ca = cols[int(np.searchsorted(xs, a))] * scale
        cb = cols[min(len(cols) - 1, int(np.searchsorted(xs, b)))] * scale
        y = base[0] * scale
        draw.rectangle([ca, y - 6, cb, y], fill=(76, 175, 125, 110))
    out = io.BytesIO()
    Image.alpha_composite(small, overlay).save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


def outline_axis(outline_mm):
    """Asse lungo della sagoma vista dall'alto, orientato verso +X, e la sua lunghezza."""
    poly = Polygon(outline_mm).buffer(0)
    if poly.is_empty or poly.area < 1:
        raise ValueError("Sagoma non valida.")
    rect = np.array(poly.minimum_rotated_rectangle.exterior.coords)[:4]
    edges = [rect[1] - rect[0], rect[2] - rect[1]]
    axis = max(edges, key=np.linalg.norm)
    axis = axis / np.linalg.norm(axis)
    if axis[0] < -1e-9 or (abs(axis[0]) <= 1e-9 and axis[1] < 0):
        axis = -axis
    proj = rect @ axis
    return poly, axis, float(proj.min()), float(proj.max() - proj.min())


def raised_zones(outline_mm, ranges_mm, flip=False):
    """Dai tratti lungo la lunghezza alle zone della sagoma dove il fondo sale."""
    if not ranges_mm:
        return []
    poly, axis, start, length = outline_axis(outline_mm)
    normal = np.array([-axis[1], axis[0]])
    across = np.array(poly.exterior.coords) @ normal
    n0, n1 = across.min() - 5, across.max() + 5
    parts = []
    for a, b in ranges_mm:
        if flip:
            a, b = length - b, length - a
        s0, s1 = start + a, start + b
        band = Polygon([s0 * axis + n0 * normal, s1 * axis + n0 * normal,
                        s1 * axis + n1 * normal, s0 * axis + n1 * normal])
        parts.append(poly.intersection(band))
    zone = unary_union(parts)
    geoms = [zone] if zone.geom_type == "Polygon" else list(getattr(zone, "geoms", []))
    return [[[round(float(x), 3), round(float(y), 3)] for x, y in g.exterior.coords[:-1]]
            for g in geoms if g.geom_type == "Polygon" and g.area > 1]
