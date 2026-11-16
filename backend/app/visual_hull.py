"""Visual hull metrico: da silhouette + pose note al volume dell'oggetto.

Un voxel sopravvive se cade dentro la silhouette nei fotogrammi che lo vedono
con certezza. Le concavità nascoste non si ricostruiscono — è un limite della
tecnica, non un difetto: per scavare una tasca serve l'ingombro, non il dettaglio.

Convenzione: array indicizzato [ix, iy, iz] con x, y, z in millimetri del
tappetino (X a destra, Y in alto, Z in alto). Nessuno scambio di assi lungo la
pipeline, così la forma non può uscire specchiata.
"""
import math
from dataclasses import dataclass, field
import cv2
import numpy as np
from .camera_pose import project_points_mm

# valori della maschera di silhouette
OBJECT = 255          # oggetto: il voxel è confermato
BACKGROUND = 0        # fondo certo (il tappetino): il voxel viene scavato
UNCERTAIN = 128       # fuori dal piano noto o colore ambiguo: non scava

MIN_CERTAIN_VIEWS = 2


class HullError(Exception):
    def __init__(self, code, message, hint=""):
        self.code, self.message, self.hint = code, message, hint
        super().__init__(message)


@dataclass
class HullResult:
    occupancy: np.ndarray
    origin_mm: np.ndarray
    voxel_mm: float
    mesh: object = None
    bbox_mm: tuple = ()
    height_mm: float = 0.0
    volume_cm3: float = 0.0
    surface_area_cm2: float = 0.0
    watertight: bool = False
    footprint_mm: list = field(default_factory=list)
    view_support: np.ndarray | None = None      # quante viste confermano ogni voxel
    dropped_views: list = field(default_factory=list)   # frame_id esclusi perché incoerenti


def _grid(origin, shape, voxel):
    """Centri dei voxel in mm, come array (N,3) nell'ordine [ix, iy, iz]."""
    ix, iy, iz = np.meshgrid(np.arange(shape[0]), np.arange(shape[1]), np.arange(shape[2]),
                             indexing="ij")
    centres = np.stack([ix.ravel(), iy.ravel(), iz.ravel()], axis=1).astype(np.float64)
    return origin + (centres + 0.5) * voxel


def carve(frames, origin_mm, shape, voxel_mm, max_outlier_views=0, memory_budget_mb=512,
          min_certain_views=MIN_CERTAIN_VIEWS, progress=None):
    """Scava il volume con le silhouette. Vettorializzato e a blocchi: proiettare
    mezzo milione di voxel per fotogramma in un colpo solo farebbe esplodere la RAM."""
    total = int(np.prod(shape))
    if total == 0:
        raise HullError("empty_volume", "Volume di ricostruzione vuoto.", "")
    inside = np.zeros(total, np.int16)
    certain = np.zeros(total, np.int16)
    # ogni voxel costa 2 float64 per la proiezione più gli indici: dimensiona il blocco
    per_voxel_bytes = 8 * 3 + 8 * 2 + 2 * 4
    chunk = max(4096, min(total, int(memory_budget_mb * 1024 * 1024 / max(1, per_voxel_bytes))))
    for start in range(0, total, chunk):
        stop = min(total, start + chunk)
        block = _grid(origin_mm, shape, voxel_mm)[start:stop] if total <= chunk \
            else _grid_slice(origin_mm, shape, voxel_mm, start, stop)
        for n, f in enumerate(frames):
            uv = project_points_mm(block, f["rvec"], f["tvec"], f["K"], f.get("dist"))
            mask = f["silhouette"]
            h, w = mask.shape[:2]
            u = np.rint(uv[:, 0]).astype(np.int64)
            v = np.rint(uv[:, 1]).astype(np.int64)
            visible = (u >= 0) & (u < w) & (v >= 0) & (v < h)
            # fuori inquadratura = non osservato: non conferma e non scava
            values = np.full(len(block), UNCERTAIN, np.uint8)
            values[visible] = mask[v[visible], u[visible]]
            is_object = values >= 200
            is_background = values <= 40
            inside[start:stop] += is_object
            certain[start:stop] += is_object | is_background
        if progress:
            progress(min(1.0, stop / total))
    # Tolleranza in NUMERO di viste, non in percentuale: le viste che scavano un
    # dato voxel sono pochissime (solo quelle allineate col lato giusto), quindi
    # una soglia percentuale le mette sistematicamente in minoranza e il volume
    # non si stringe mai. Con il 90% il box di prova usciva 90 mm invece di 80.
    dissent = certain - inside
    keep = (certain >= min_certain_views) & (dissent <= max_outlier_views)
    return keep.reshape(shape), inside.reshape(shape)


def _grid_slice(origin, shape, voxel, start, stop):
    """Centri dei voxel per gli indici [start, stop) senza materializzare tutto."""
    idx = np.arange(start, stop)
    iz = idx % shape[2]
    iy = (idx // shape[2]) % shape[1]
    ix = idx // (shape[1] * shape[2])
    centres = np.stack([ix, iy, iz], axis=1).astype(np.float64)
    return origin + (centres + 0.5) * voxel


def clean_occupancy(occupancy, close_iterations=1):
    """Chiude piccoli fori e tiene la componente connessa principale: schegge
    isolate nate da una silhouette sporca diventerebbero artefatti nella mesh."""
    from scipy import ndimage
    if not occupancy.any():
        return occupancy
    filled = occupancy
    if close_iterations:
        filled = ndimage.binary_closing(filled, iterations=close_iterations)
        filled = ndimage.binary_fill_holes(filled)
    labels, count = ndimage.label(filled)
    if count > 1:
        sizes = ndimage.sum(filled, labels, range(1, count + 1))
        filled = labels == (int(np.argmax(sizes)) + 1)
    return filled


def occupancy_to_mesh(occupancy, origin_mm, voxel_mm, simplify_tolerance_mm=0.2):
    """Marching cubes sull'occupazione, poi pulizia. Il padding evita che la mesh
    resti aperta dove il volume tocca il bordo dell'array."""
    import trimesh
    from skimage import measure
    if not occupancy.any():
        raise HullError("empty_hull", "Nessun volume ricostruito.",
                        "Le silhouette non si intersecano: controlla la copertura e le maschere.")
    padded = np.pad(occupancy.astype(np.float32), 1)
    try:
        verts, faces, _, _ = measure.marching_cubes(padded, level=0.5)
    except Exception as exc:
        raise HullError("mesh_failed", "Non riesco a estrarre la superficie del volume.",
                        "Riprova con più viste o con una griglia più fine.") from exc
    verts = (verts - 1.0) * voxel_mm + origin_mm            # indici -> mm, tolto il padding
    mesh = trimesh.Trimesh(verts, faces, process=True)
    mesh.remove_unreferenced_vertices()
    mesh.merge_vertices()
    if mesh.body_count > 1:                                  # tieni il corpo più grande
        parts = mesh.split(only_watertight=False)
        if len(parts):
            mesh = max(parts, key=lambda m: m.volume if m.is_volume else len(m.faces))
    mesh.fix_normals()
    return mesh


def align_to_plane(mesh, tolerance_mm=0.6):
    """Porta il punto più basso a Z=0: l'oggetto appoggia sul tappetino, e il
    generatore del bin dà per scontato che la base sia a quota zero."""
    zmin = float(mesh.bounds[0][2])
    if abs(zmin) > 1e-9:
        mesh.apply_translation((0, 0, -zmin))
    return mesh


def footprint_from_occupancy(occupancy, origin_mm, voxel_mm, simplify_mm=0.4):
    """Impronta a terra: proiezione del volume sul piano, come contorno in mm.

    Y del tappetino cresce verso l'alto, come nel modello 3D: nessun ribaltamento,
    a differenza delle maschere immagine dove Y cresce verso il basso.
    """
    flat = occupancy.any(axis=2).astype(np.uint8) * 255       # [ix, iy]
    if not flat.any():
        return []
    grid = cv2.copyMakeBorder(flat, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    contours, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contour = max(contours, key=cv2.contourArea)
    epsilon = max(1e-6, simplify_mm / voxel_mm)
    contour = cv2.approxPolyDP(contour, epsilon, True)[:, 0].astype(np.float64) - 1.0
    # findContours restituisce (colonna, riga): la colonna è l'indice sul SECONDO
    # asse dell'array, cioè Y, e la riga è X. Scambiarli darebbe un'impronta ruotata.
    idx = np.stack([contour[:, 1], contour[:, 0]], axis=1)
    pts = origin_mm[:2] + (idx + 0.5) * voxel_mm
    return [[round(float(x), 3), round(float(y), 3)] for x, y in pts]


MAX_VIEW_DISSENT = .15


def inconsistent_views(frames, origin, shape, voxel_mm, max_dissent=MAX_VIEW_DISSENT):
    """Viste che contraddicono la maggioranza su una parte grossa del volume.

    Una posa sbagliata (succede con viste radenti e pochi marker: la soluzione
    planare ha due minimi quasi equivalenti) proietta la silhouette nel posto
    sbagliato e scava via l'oggetto. In una scansione reale 4 viste consecutive ne
    scavavano dal 32 al 68%, mentre le altre nove concordavano (1-7%): il risultato
    era un guscio a L da 51 cm³ invece di un blocco da 166. Qui si misura, per ogni
    vista, quanta parte dei voxel che la maggioranza vede come oggetto lei vede
    come fondo, e si escludono quelle oltre la soglia.
    """
    n = len(frames)
    if n < 4:
        return []
    pts = _grid(origin, shape, voxel_mm)
    values = np.empty((n, len(pts)), np.uint8)
    for i, f in enumerate(frames):
        uv = project_points_mm(pts, f["rvec"], f["tvec"], f["K"], f.get("dist"))
        mask = f["silhouette"]; h, w = mask.shape[:2]
        u = np.rint(uv[:, 0]).astype(np.int64); v = np.rint(uv[:, 1]).astype(np.int64)
        seen = (u >= 0) & (u < w) & (v >= 0) & (v < h)
        values[i] = UNCERTAIN
        values[i, seen] = mask[v[seen], u[seen]]
    is_obj, is_bg = values >= 200, values <= 40
    votes_obj, votes_bg = is_obj.sum(0), is_bg.sum(0)
    core = (votes_obj >= .6 * (votes_obj + votes_bg)) & (votes_obj + votes_bg >= max(3, n // 2))
    if core.sum() < 50:
        return []
    dissent = (is_bg & core).sum(1) / np.maximum(1, (is_obj | is_bg)[:, core].sum(1))
    # Soglia relativa: ogni vista buona scava una parte dei voxel «di maggioranza»
    # (vede di profilo solo i propri lati), quindi conta lo scarto dalle altre. Sui
    # dati reali le viste sbagliate scavavano 32-68%, le buone 1-7%.
    limit = max(.25, 3 * float(np.median(dissent)))
    order = np.argsort(-dissent)
    bad = [int(i) for i in order if dissent[i] > limit][: max(0, n - 3)]
    return sorted(bad)


def reconstruct(frames, mat_spec, voxel_coarse_mm=2.0, voxel_fine_mm=1.0, max_outlier_views=0,
                max_height_mm=200.0, margin_mm=5.0, memory_budget_mb=512, progress=None):
    """Ricostruzione completa in due passate: una griglia grossolana su tutta la
    zona utile, poi una fine solo dove c'è qualcosa."""
    if len(frames) < 2:
        raise HullError("not_enough_views", "Servono almeno due viste.",
                        "Scatta altre foto girando attorno all'oggetto.")
    zone = mat_spec["object_zone_mm"]
    half_w, half_d = zone["width"] / 2 + margin_mm, zone["height"] / 2 + margin_mm
    origin = np.array([-half_w, -half_d, 0.0])
    extent = np.array([2 * half_w, 2 * half_d, max_height_mm])

    def shape_for(voxel, org, ext):
        return tuple(max(1, int(math.ceil(e / voxel))) for e in ext), org

    say = progress or (lambda phase, value: None)
    say("hull_coarse", 0.0)
    shape, org = shape_for(voxel_coarse_mm, origin, extent)
    check_voxel = max(voxel_coarse_mm, 3.0)
    check_shape, _ = shape_for(check_voxel, origin, extent)
    bad = inconsistent_views(frames, org, check_shape, check_voxel)
    dropped = [frames[i].get("frame_id") for i in bad]
    frames = [f for i, f in enumerate(frames) if i not in bad]
    # la tolleranza in numero di viste vale per l'insieme rimasto
    max_outlier_views = min(max_outlier_views, max(0, len(frames) - 2))
    occupancy, _ = carve(frames, org, shape, voxel_coarse_mm, max_outlier_views, memory_budget_mb,
                         progress=lambda p: say("hull_coarse", p))
    occupancy = clean_occupancy(occupancy)
    if not occupancy.any():
        raise HullError("empty_hull", "Nessun oggetto ricostruito.",
                        "Controlla che l'oggetto sia nella zona centrale e che le "
                        "silhouette lo isolino davvero.")

    # restringi alla scatola occupata, con un margine di un voxel grossolano
    idx = np.array(np.nonzero(occupancy))
    lo = (idx.min(axis=1) - 1).clip(0)
    hi = idx.max(axis=1) + 2
    fine_origin = org + lo * voxel_coarse_mm
    fine_extent = (hi - lo) * voxel_coarse_mm

    say("hull_fine", 0.0)
    fine_shape, fine_org = shape_for(voxel_fine_mm, fine_origin, fine_extent)
    fine, support = carve(frames, fine_org, fine_shape, voxel_fine_mm, max_outlier_views,
                          memory_budget_mb, progress=lambda p: say("hull_fine", p))
    fine = clean_occupancy(fine)
    if not fine.any():
        fine, support = occupancy, None
        fine_org, voxel_used = org, voxel_coarse_mm
    else:
        voxel_used = voxel_fine_mm

    say("mesh", 0.0)
    mesh = occupancy_to_mesh(fine, fine_org, voxel_used)
    mesh = align_to_plane(mesh)
    say("mesh", 1.0)

    extents = mesh.extents
    return HullResult(
        occupancy=fine, origin_mm=fine_org, voxel_mm=voxel_used, mesh=mesh,
        bbox_mm=tuple(round(float(v), 2) for v in extents),
        height_mm=round(float(extents[2]), 2),
        volume_cm3=round(float(mesh.volume) / 1000.0, 2) if mesh.is_volume else 0.0,
        surface_area_cm2=round(float(mesh.area) / 100.0, 2),
        watertight=bool(mesh.is_watertight),
        footprint_mm=footprint_from_occupancy(fine, fine_org, voxel_used),
        view_support=support, dropped_views=dropped)
