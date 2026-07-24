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
# Durante la cattura gli intrinseci sono ancora una stima grezza: pretendere subito
# la soglia stretta scarterebbe tutto. Le pose vengono ricalcolate alla ricostruzione,
# dopo aver calibrato sulle viste raccolte.
PROVISIONAL_REPROJ_LIMIT_PX = 12.0


def measure_quality(image_bgr, limits):
    """Nitidezza ed esposizione su una copia ridotta: la piena risoluzione serve
    solo alla segmentazione finale."""
    h, w = image_bgr.shape[:2]
    scale = 640 / max(1, min(h, w))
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
    return CameraIntrinsics(fx=f, fy=f, cx=width / 2.0, cy=height / 2.0, dist=[],
                            source="exif", reduced_accuracy=False)


def intrinsics_for(session, image_shape, views, focal_35mm=None):
    """Intrinseci di sessione, in ordine di affidabilità: EXIF, poi calibrazione
    dalle viste planari, infine un campo visivo tipico dichiarando la minore
    precisione."""
    h, w = image_shape[:2]
    spec = load_mat_spec()
    from_exif = intrinsics_from_exif(w, h, focal_35mm)
    if from_exif is not None:
        return from_exif
    estimated = calibrate_from_views(views, (w, h), spec) if len(views) >= 3 else None
    if estimated is not None:
        K, dist = estimated
        return CameraIntrinsics(fx=float(K[0, 0]), fy=float(K[1, 1]), cx=float(K[0, 2]),
                                cy=float(K[1, 2]), dist=[float(x) for x in dist],
                                source="planar_refined", reduced_accuracy=False)
    K = guess_intrinsics(w, h)
    return CameraIntrinsics(fx=float(K[0, 0]), fy=float(K[1, 1]), cx=float(K[0, 2]),
                            cy=float(K[1, 2]), dist=[], source="fallback_fov",
                            reduced_accuracy=True)


def matrix_of(intrinsics: CameraIntrinsics):
    return np.array([[intrinsics.fx, 0, intrinsics.cx],
                     [0, intrinsics.fy, intrinsics.cy], [0, 0, 1]], np.float64)


def analyse_frame(image_bgr, session, limits, spec=None, focal_35mm=None):
    """Posa e qualità di un fotogramma. Restituisce (pose, quality)."""
    spec = spec or load_mat_spec()
    quality = measure_quality(image_bgr, limits)
    grey = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    ids, corners = detect_markers(grey, spec)
    if len(ids) == 0:
        quality.reasons.append("tappetino non inquadrato")
        return None, quality
    intrinsics = session.intrinsics
    if intrinsics is None or (intrinsics.source == "fallback_fov" and focal_35mm):
        intrinsics = intrinsics_for(session, image_bgr.shape, [(ids, corners)], focal_35mm)
    session.intrinsics = intrinsics
    K = matrix_of(intrinsics)
    dist = np.array(intrinsics.dist) if intrinsics.dist else None
    limit = DEFAULT_REPROJ_LIMIT_PX if not intrinsics.reduced_accuracy \
        else PROVISIONAL_REPROJ_LIMIT_PX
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
        if other.pose and other.state == "accepted":
            if angular_separation((azimuth, elevation),
                                  (other.pose.azimuth_deg, other.pose.elevation_deg)) \
                    < MIN_ANGULAR_SEPARATION:
                quality.reasons.append("vista già acquisita: spostati di più")
                break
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
    detections, metas, calibration_views, size = [], [], [], None
    for meta in sorted(session.frames, key=lambda f: f.filename):
        if meta.state == "excluded":
            continue
        path = store.frames_dir(session.id) / meta.filename
        image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            continue
        size = (image.shape[1], image.shape[0])
        ids, corners = detect_markers(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), spec)
        if len(ids) >= 1:
            detections.append((ids, corners))
            metas.append(meta)
            if len(ids) >= 2:
                calibration_views.append((ids, corners))
    if not metas or size is None:
        return session.intrinsics

    # Con la focale dall'EXIF non si ricalibra: quel dato è più affidabile di una
    # stima da bersaglio planare, dove la focale è mal condizionata.
    trust_exif = session.intrinsics is not None and session.intrinsics.source == "exif"
    calibrated = None if trust_exif else (
        calibrate_from_views(calibration_views, size, spec)
        if len(calibration_views) >= 3 else None)
    if calibrated is not None:
        K, dist = calibrated
        session.intrinsics = CameraIntrinsics(
            fx=float(K[0, 0]), fy=float(K[1, 1]), cx=float(K[0, 2]), cy=float(K[1, 2]),
            dist=[float(x) for x in dist], source="planar_refined", reduced_accuracy=False)
    K = matrix_of(session.intrinsics)
    dist = np.array(session.intrinsics.dist) if session.intrinsics.dist else None
    limit = DEFAULT_REPROJ_LIMIT_PX if not session.intrinsics.reduced_accuracy \
        else PROVISIONAL_REPROJ_LIMIT_PX
    for meta, (ids, corners) in zip(metas, detections):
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


def usable_frames(session, store, spec=None):
    """Fotogrammi accettati con posa valida, con la silhouette calcolata."""
    spec = spec or load_mat_spec()
    K = matrix_of(session.intrinsics) if session.intrinsics else None
    out, rejected = [], []
    for meta in sorted(session.frames, key=lambda f: f.filename):   # ordine stabile
        if meta.state != "accepted" or meta.pose is None or K is None:
            rejected.append(meta)
            continue
        data = (store.frames_dir(session.id) / meta.filename).read_bytes()
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            rejected.append(meta)
            continue
        dist = np.array(session.intrinsics.dist) if session.intrinsics.dist else None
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
                    "reprojection_error_px": meta.pose.reprojection_error_px})
    return out, rejected
