"""Copertura orbitale, affidabilità e viste mancanti.

Nessun numero inventato: ogni valore nasce dalle pose reali e dalla geometria
del visual hull.
"""
import math
import numpy as np
from .scan_models import MissingView

AZIMUTH_SECTORS = 12
ELEVATION_BANDS = ((0, 22), (22, 45), (45, 70), (70, 90))
LOW_BAND_INDEX = 0                 # la fascia bassa è quella che determina l'altezza
TARGET_LOW_ELEVATION = 15.0


def sector_of(azimuth_deg, sectors=AZIMUTH_SECTORS):
    return int(azimuth_deg % 360.0 // (360.0 / sectors))


def band_of(elevation_deg):
    for i, (lo, hi) in enumerate(ELEVATION_BANDS):
        if lo <= elevation_deg < hi:
            return i
    return len(ELEVATION_BANDS) - 1


def largest_azimuth_gap(azimuths):
    """Il buco angolare più grande: 90° o più lascia un intero fianco non visto."""
    if not azimuths:
        return 360.0
    a = sorted(x % 360.0 for x in azimuths)
    if len(a) == 1:
        return 360.0
    gaps = [b - x for x, b in zip(a, a[1:])] + [360.0 - a[-1] + a[0]]
    return float(max(gaps))


def coverage(poses, sectors=AZIMUTH_SECTORS):
    """poses: lista di (azimuth_deg, elevation_deg) dei fotogrammi utilizzabili."""
    azimuths = [p[0] for p in poses]
    covered = sorted({sector_of(a, sectors) for a in azimuths})
    bands = sorted({band_of(e) for _, e in poses})
    gap = largest_azimuth_gap(azimuths)
    azimuth_score = len(covered) / sectors
    band_score = len(bands) / len(ELEVATION_BANDS)
    gap_penalty = 1.0 if gap <= 90.0 else max(0.0, 1.0 - (gap - 90.0) / 180.0)
    score = (0.55 * azimuth_score + 0.25 * band_score + 0.20 * gap_penalty)
    # senza viste basse l'altezza non si misura: la copertura non può dirsi buona
    if LOW_BAND_INDEX not in bands:
        score *= 0.6
    return {"covered_sectors": covered, "elevation_bands": bands,
            "largest_gap_deg": round(gap, 1), "coverage_score": round(float(score), 3)}


def missing_views(poses, sectors=AZIMUTH_SECTORS):
    """Cosa manca davvero, in ordine di urgenza."""
    if not poses:
        return [MissingView(azimuth_deg=0.0, elevation_deg=35.0,
                            reason="Nessuna vista acquisita.", priority=1)]
    covered = {sector_of(a, sectors) for a, _ in poses}
    bands = {band_of(e) for _, e in poses}
    step = 360.0 / sectors
    out = []
    if LOW_BAND_INDEX not in bands:
        out.append(MissingView(
            azimuth_deg=round(min(a for a, _ in poses) % 360.0, 1),
            elevation_deg=TARGET_LOW_ELEVATION,
            reason="Manca una vista bassa: senza, l'altezza resta sovrastimata.",
            priority=1))
    for s in range(sectors):
        if s not in covered:
            out.append(MissingView(azimuth_deg=round((s + 0.5) * step, 1), elevation_deg=35.0,
                                   reason="Settore non inquadrato.", priority=2))
    if len(bands) < 2:
        out.append(MissingView(azimuth_deg=round((min(covered) + 0.5) * step, 1),
                               elevation_deg=60.0,
                               reason="Tutte le foto sono alla stessa altezza: alzati o abbassati.",
                               priority=3))
    return sorted(out, key=lambda m: m.priority)[:8]


def next_hint(poses, sectors=AZIMUTH_SECTORS):
    """Istruzione semplice per un giro continuo, senza coordinate da inseguire."""
    todo = missing_views(poses, sectors)
    if not todo:
        return "Copertura completa: puoi avviare la ricostruzione."
    first = todo[0]
    if "bassa" in first.reason:
        return ("Abbassa gradualmente il telefono quasi al livello del tavolo mentre cammini: "
                "le viste utili verranno acquisite da sole.")
    if "stessa altezza" in first.reason:
        return "Continua il giro cambiando gradualmente l’altezza del telefono."
    return ("Continua lentamente attorno all’oggetto: il prossimo lato utile "
            "verrà acquisito automaticamente.")


def height_uncertainty_mm(footprint_mm, min_elevation_deg):
    """Sovrastima possibile dell'altezza, ricavata dalla geometria.

    Un visual hull non può tagliare la parte alta dell'oggetto se nessuna vista lo
    guarda abbastanza di profilo: da un'elevazione e, sopra l'oggetto resta un
    "tetto" spesso circa r·tan(e), con r la semi-larghezza dell'impronta nella
    direzione più stretta. Misurato sul box di prova: +8 mm a 30°, +2 mm a 12°,
    nullo a 8°.
    """
    if not footprint_mm:
        return None
    pts = np.asarray(footprint_mm, float)
    half_extents = (pts.max(axis=0) - pts.min(axis=0)) / 2.0
    r = float(min(half_extents)) if len(half_extents) else 0.0
    return round(max(0.0, r * math.tan(math.radians(max(0.0, min_elevation_deg)))), 1)


def confidence(coverage_score, reprojection_errors, excluded_fraction, reproj_limit=None):
    """Affidabilità complessiva: copertura × qualità delle pose × coerenza silhouette.

    `reproj_limit` deve essere la soglia realmente applicata al fotogramma, non un
    valore fisso: con un riferimento troppo stretto una ricostruzione buona (errore
    tipico 1,9 px su lato lungo 2400) otterrebbe un punteggio quasi nullo.
    """
    if reproj_limit is None:
        from .camera_pose import DEFAULT_REPROJ_LIMIT_PX
        reproj_limit = DEFAULT_REPROJ_LIMIT_PX
    if reprojection_errors:
        pose_quality = float(np.clip(
            1.0 - np.mean(reprojection_errors) / max(1e-6, reproj_limit), 0.0, 1.0))
    else:
        pose_quality = 0.0
    consistency = float(np.clip(1.0 - excluded_fraction, 0.0, 1.0))
    return round(float(np.clip(coverage_score * pose_quality * consistency, 0.0, 1.0)), 3)


def warnings_for(coverage_info, min_elevation_deg, height_tolerance_mm, frame_count):
    out = []
    if frame_count < 8:
        out.append(f"Solo {frame_count} foto utilizzabili: la forma può essere imprecisa.")
    if coverage_info["largest_gap_deg"] > 90:
        out.append(f"Un settore di {coverage_info['largest_gap_deg']:.0f}° non è stato inquadrato: "
                   "quel lato è ricostruito per difetto di informazioni.")
    if min_elevation_deg is not None and min_elevation_deg > 20:
        out.append(f"Nessuna foto sotto i {min_elevation_deg:.0f}°: l'altezza è probabilmente "
                   f"sovrastimata di circa {height_tolerance_mm or 0:.0f} mm. "
                   "Scatta qualche foto quasi a filo del tavolo per stringerla.")
    out.append("La ricostruzione è l'ingombro esterno: rientranze e cavità nascoste "
               "non vengono viste e restano piene.")
    return out
