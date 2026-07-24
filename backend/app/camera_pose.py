"""Intrinseci e posa della fotocamera rispetto al tappetino di scansione.

Il tappetino è il piano Z=0 con origine al centro, X a destra, Y in alto, Z in
alto. Ogni fotogramma che ne vede almeno un marker dà la posa completa: non
serve structure-from-motion.
"""
import json, math
from pathlib import Path
import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
MAT_SPEC_PATH = ROOT / "assets" / "scan_mat_a4.json"
# Soglia riferita a un'immagine con lato lungo 2400 px (v. scan_pipeline.
# reprojection_limit, che la scala alle altre risoluzioni). Misurata su venti foto
# reali di un tappetino stampato: con intrinseci corretti l'errore sta fra 1,2 e
# 3,8 px. Il valore precedente di 2,0 px stava sotto il rumore di fondo del metodo
# — carta non perfettamente piana, tolleranza di stampa, angoli dei marker — e
# scartava metà degli scatti validi. Su una sessione reale successiva, con scatti
# a 1920 px dalla cattura live, restavano rifiutati errori di 3,6 e 3,9 px, pari a
# 4,5 e 4,9 px in equivalente 2400: la soglia va tenuta con margine sopra il
# massimo osservato, non incollata ad esso.
DEFAULT_REPROJ_LIMIT_PX = 6.0
TYPICAL_PHONE_HFOV_DEG = 68.0        # ripiego quando non si può stimare nulla


class PoseError(Exception):
    def __init__(self, code, message, hint=""):
        self.code, self.message, self.hint = code, message, hint
        super().__init__(message)


def load_mat_spec(path: Path | None = None) -> dict:
    return json.loads((path or MAT_SPEC_PATH).read_text(encoding="utf-8"))


def mat_object_points(spec: dict) -> dict[int, np.ndarray]:
    """id marker -> 4 angoli in mm sul piano del tappetino."""
    return {m["id"]: np.array(m["corners_mm"], np.float32) for m in spec["markers"]}


def detect_markers(gray: np.ndarray, spec: dict):
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, spec["dictionary"]))
    corners, ids, _ = cv2.aruco.ArucoDetector(dictionary, cv2.aruco.DetectorParameters()) \
        .detectMarkers(gray)
    if ids is None:
        return [], []
    known = mat_object_points(spec)
    order = np.argsort(ids.flatten())          # ordine stabile: il risultato è deterministico
    out_ids, out_corners = [], []
    for k in order:
        marker_id = int(ids.flatten()[k])
        if marker_id in known:
            out_ids.append(marker_id)
            out_corners.append(corners[k].reshape(4, 2).astype(np.float32))
    return out_ids, out_corners


TYPICAL_PHONE_EQUIV_MM = 26.0        # fotocamera principale di un telefono moderno


def guess_intrinsics(width: int, height: int, equiv_mm=TYPICAL_PHONE_EQUIV_MM):
    """Stima grezza degli intrinseci: innesco per solvePnP e ripiego dichiarato
    quando le viste planari non bastano a calibrare.

    Il campo visivo di una fotocamera riguarda il lato lungo del sensore, non la
    larghezza dell'immagine: tenendo il telefono in verticale i due non
    coincidono. Legare la stima alla larghezza sottostimava la focale del 23% su
    ogni scatto verticale, e con una focale così sbagliata nessuna posa poteva
    risultare precisa. Qui si parte dall'equivalente 35 mm, la stessa convenzione
    del dato EXIF, applicato al lato lungo.
    """
    f = float(equiv_mm) * max(width, height) / 36.0
    return np.array([[f, 0, width / 2], [0, f, height / 2], [0, 0, 1]], np.float64)


def calibrate_from_views(views, image_size, spec):
    """Intrinseci da più viste planari del tappetino.

    views: lista di (ids, corners). Servono almeno 3 viste con inquadrature
    diverse: con meno, cv2.calibrateCamera su un bersaglio planare è mal
    condizionato e restituisce numeri plausibili ma sbagliati.
    """
    known = mat_object_points(spec)
    obj, img = [], []
    for ids, corners in views:
        if len(ids) < 2:                       # un solo marker: piano troppo poco vincolato
            continue
        obj.append(np.vstack([known[i] for i in ids]).astype(np.float32))
        img.append(np.vstack(corners).astype(np.float32))
    if len(obj) < 3:
        return None
    # Su un bersaglio planare focale e centro ottico sono fortemente correlati: se
    # si lascia libero anche il centro, la focale esce sistematicamente storta.
    # Sui telefoni il centro è a tutti gli effetti al centro del sensore.
    flags = (cv2.CALIB_FIX_K3 | cv2.CALIB_ZERO_TANGENT_DIST | cv2.CALIB_FIX_PRINCIPAL_POINT)
    ok, K, dist, _, _ = cv2.calibrateCamera(obj, img, image_size,
                                            guess_intrinsics(*image_size), None, flags=flags)
    if not ok or not np.isfinite(K).all():
        return None
    return K, dist.ravel()[:5]


def estimate_pose(ids, corners, spec, K, dist=None, reproj_limit=DEFAULT_REPROJ_LIMIT_PX):
    """Posa del tappetino nel riferimento camera, con errore di riproiezione."""
    known = mat_object_points(spec)
    if len(ids) == 0:
        raise PoseError("mat_not_visible", "Tappetino non inquadrato.",
                        "Inquadra il foglio con i marker agli angoli.")
    obj = np.vstack([known[i] for i in ids]).astype(np.float32)
    img = np.vstack(corners).astype(np.float32)
    if len(obj) < 4 or np.linalg.matrix_rank(obj[:, :2] - obj[:, :2].mean(0)) < 2:
        raise PoseError("degenerate_view", "Punti del tappetino allineati o insufficienti.",
                        "Inquadra almeno un marker per intero, meglio due.")
    dist = np.zeros(5) if dist is None else np.asarray(dist, np.float64).ravel()

    def residuals(rv, tv):
        projected, _ = cv2.projectPoints(obj, rv, tv, K, dist)
        return np.linalg.norm(projected.reshape(-1, 2) - img, axis=1)

    # I marker sono complanari: IPPE è il solver fatto per questo caso. RANSAC no,
    # perché su punti complanari campiona quaterne degeneri e può restituire pose
    # senza senso anche quando i dati sono perfetti.
    ok, rvec, tvec = cv2.solvePnP(obj, img, K, dist, flags=cv2.SOLVEPNP_IPPE)
    if not ok:
        raise PoseError("pose_failed", "Non riesco a calcolare la posizione della fotocamera.",
                        "Riprova con il tappetino ben visibile e a fuoco.")
    rvec, tvec = cv2.solvePnPRefineLM(obj, img, K, dist, rvec, tvec)
    err = float(residuals(rvec, tvec).mean())

    # solo se resta alto vale la pena sospettare un marker mal rilevato: allora si
    # riprova scartando gli outlier, con RANSAC vincolato al solver planare
    if err > reproj_limit and len(obj) >= 8:
        ok_r, rv, tv, inliers = cv2.solvePnPRansac(
            obj, img, K, dist, flags=cv2.SOLVEPNP_IPPE,
            reprojectionError=max(4.0, reproj_limit * 2), confidence=0.999, iterationsCount=200)
        if ok_r and inliers is not None and len(inliers) >= 8:
            keep = inliers.ravel()
            rv, tv = cv2.solvePnPRefineLM(obj[keep], img[keep], K, dist, rv, tv)
            if float(residuals(rv, tv).mean()) < err:
                rvec, tvec = rv, tv
                err = float(residuals(rvec, tvec).mean())
    if err > reproj_limit:
        raise PoseError("pose_inaccurate",
                        f"Posizione della fotocamera imprecisa ({err:.1f} px).",
                        "Tieni fermo il telefono e assicurati che i marker siano nitidi.")
    return rvec.ravel(), tvec.ravel(), err, len(ids)


def camera_position_mm(rvec, tvec) -> np.ndarray:
    """Centro ottico in coordinate tappetino: C = -R^T · t."""
    R, _ = cv2.Rodrigues(np.asarray(rvec, np.float64))
    return (-R.T @ np.asarray(tvec, np.float64).reshape(3, 1)).ravel()


def spherical_from_position(pos: np.ndarray):
    """Azimut (0 = +X, antiorario) ed elevazione (0 = a filo del piano, 90 = a picco)."""
    x, y, z = map(float, pos)
    azimuth = math.degrees(math.atan2(y, x)) % 360.0
    horizontal = math.hypot(x, y)
    elevation = math.degrees(math.atan2(z, horizontal)) if horizontal or z else 0.0
    return azimuth, elevation, float(np.linalg.norm(pos))


def projection_matrix(rvec, tvec, K, dist=None):
    R, _ = cv2.Rodrigues(np.asarray(rvec, np.float64))
    return np.asarray(K, np.float64) @ np.hstack([R, np.asarray(tvec, np.float64).reshape(3, 1)])


def project_points_mm(points_mm: np.ndarray, rvec, tvec, K, dist=None):
    """Proietta punti in mm del tappetino su pixel immagine. Vettorializzato: il
    carving ne proietta milioni."""
    pts = np.ascontiguousarray(np.asarray(points_mm, np.float64).reshape(-1, 1, 3))
    dist = np.zeros(5) if dist is None else np.asarray(dist, np.float64).ravel()
    projected, _ = cv2.projectPoints(pts, np.asarray(rvec, np.float64),
                                     np.asarray(tvec, np.float64), np.asarray(K, np.float64), dist)
    return projected.reshape(-1, 2)


MAX_PRINT_SCALE_ERROR = 0.01        # oltre l'1% si ristampa: non si corregge


def scale_from_ruler(measured_mm: float, nominal_mm: float = 100.0):
    """Fattore di scala della stampa dal segmento di verifica misurato dall'utente.

    ATTENZIONE — questo dato NON si può ricavare dalle immagini. Una stampa
    ridotta uniformemente (il classico "adatta alla pagina") produce immagini
    perfettamente coerenti: solvePnP assorbe tutto spostando la camera, l'errore
    di riproiezione resta nullo e ogni misura esce sbagliata della stessa
    percentuale, in silenzio. Serve per forza un riferimento fisico esterno:
    il righello dell'utente sul segmento da 100 mm stampato sul tappetino.
    """
    if not measured_mm or measured_mm <= 0:
        raise PoseError("invalid_ruler", "Misura del segmento non valida.",
                        f"Misura col righello il segmento del tappetino e inserisci "
                        f"quanto è lungo davvero (dovrebbe essere {nominal_mm:.0f} mm).")
    factor = float(measured_mm) / nominal_mm
    if abs(factor - 1.0) > MAX_PRINT_SCALE_ERROR:
        raise PoseError(
            "print_scale_wrong",
            f"Il tappetino è stampato al {factor*100:.1f}% invece che al 100%.",
            "Ristampa il PDF con «Dimensioni effettive» / «100%», senza «adatta alla "
            "pagina»: uno scarto di scala falsa tutte le misure della stessa percentuale.")
    return factor


def mat_geometry_error(ids, corners, spec, K, dist, rvec, tvec):
    """Errore di riproiezione dei marker: intercetta ciò che dalle immagini si
    vede davvero, cioè le deformazioni NON uniformi (foglio piegato o ondulato,
    formato carta sbagliato, marker rovinati). Non vede la scala uniforme."""
    known = mat_object_points(spec)
    if not ids:
        return None
    obj = np.vstack([known[i] for i in ids]).astype(np.float64)
    img = np.vstack(corners).astype(np.float64)
    dist = np.zeros(5) if dist is None else np.asarray(dist, np.float64).ravel()
    projected, _ = cv2.projectPoints(obj, np.asarray(rvec, np.float64),
                                     np.asarray(tvec, np.float64), np.asarray(K, np.float64), dist)
    return float(np.linalg.norm(projected.reshape(-1, 2) - img, axis=1).mean())
