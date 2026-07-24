import cv2
import numpy as np
import pytest
from backend.app.camera_pose import (PoseError, calibrate_from_views, camera_position_mm,
                                     detect_markers, estimate_pose, guess_intrinsics,
                                     load_mat_spec, mat_geometry_error, project_points_mm,
                                     scale_from_ruler, spherical_from_position)
from tests.scan_scene import intrinsics, orbit_poses, render_mat, scene_frames


def test_mat_spec_is_consistent_with_the_printed_sheet():
    spec = load_mat_spec()
    assert spec["page_mm"] == [210.0, 297.0]
    assert len(spec["markers"]) >= 4
    for m in spec["markers"]:
        corners = np.array(m["corners_mm"])
        assert corners.shape == (4, 3) and (corners[:, 2] == 0).all(), "marker fuori dal piano Z=0"
        cx, cy = m["center_mm"]
        assert abs(cx) + m["size_mm"] / 2 <= 105 and abs(cy) + m["size_mm"] / 2 <= 148.5
    zone = spec["object_zone_mm"]
    for m in spec["markers"]:                     # l'oggetto non deve coprire i marker
        cx, cy = m["center_mm"]
        inside = abs(cx) < zone["width"] / 2 and abs(cy) < zone["height"] / 2
        assert not inside, f"marker {m['id']} dentro la zona dell'oggetto"


def test_mat_elements_do_not_overlap():
    """Il righello finiva sopra il marker centrale e i due testi si sovrapponevano a
    entrambi: sul foglio stampato era illeggibile e il marker irriconoscibile.
    Le fasce verticali degli elementi devono restare separate."""
    from backend.tools import make_scan_mat as mat
    spec = load_mat_spec()
    bands = []
    for m in spec["markers"]:
        cy, half = m["center_mm"][1], m["size_mm"] / 2
        bands.append((f"marker {m['id']}", cy - half, cy + half, m["center_mm"][0]))
    ruler_y = spec["ruler"]["from_mm"][1]
    bands.append(("righello", ruler_y - 5.5, ruler_y + 3.0, 0.0))
    for name, y, size in (("avviso", mat.WARNING_Y, 4.6), ("crediti", mat.CREDIT_Y, 3.2),
                          ("etichetta", mat.ZONE_LABEL_Y, 4.4)):
        bands.append((name, y - size, y + size * 0.4, 0.0))

    for i, (n1, lo1, hi1, x1) in enumerate(bands):
        for n2, lo2, hi2, x2 in bands[i + 1:]:
            if n1.startswith("marker") and n2.startswith("marker"):
                continue                       # marker diversi stanno su colonne diverse
            overlap = lo1 < hi2 and lo2 < hi1
            far_apart = abs(x1 - x2) > 60      # se sono lontani in X non si toccano
            assert not (overlap and not far_apart), f"{n1} si sovrappone a {n2}"

    zone = spec["object_zone_mm"]
    assert ruler_y + 3.0 < -zone["height"] / 2, "il righello invade la zona dell'oggetto"
    assert mat.ZONE_LABEL_Y - 4.4 > zone["height"] / 2, \
        "l'etichetta finirebbe sotto l'oggetto e potrebbe essere scambiata per esso"


def test_markers_detected_in_every_orbit_view():
    spec, K, frames = scene_frames(count=12)
    for f in frames:
        ids, _ = detect_markers(f["image"], spec)
        assert len(ids) >= 2, f"solo {len(ids)} marker a {f['azimuth_deg']:.0f}°"


@pytest.mark.parametrize("elevation", [25.0, 38.0, 60.0])
def test_pose_recovers_known_camera_position(elevation):
    spec, K, frames = scene_frames(count=8, elevation_deg=elevation)
    for f in frames:
        ids, corners = detect_markers(f["image"], spec)
        rvec, tvec, err, _ = estimate_pose(ids, corners, spec, K)
        assert err < 2.0, "errore di riproiezione oltre soglia"
        got = camera_position_mm(rvec, tvec)
        want = camera_position_mm(f["rvec"], f["tvec"])
        assert np.linalg.norm(got - want) < 3.0, f"posizione camera errata: {got} vs {want}"
        az, el, dist = spherical_from_position(got)
        assert abs(((az - f["azimuth_deg"] + 180) % 360) - 180) < 2.0
        assert abs(el - f["elevation_deg"]) < 2.0
        assert abs(dist - 340.0) < 4.0, "scala metrica sbagliata"


def test_axes_orientation_has_no_mirroring():
    """Un punto a +X e +Y del tappetino deve proiettarsi coerentemente: se gli assi
    fossero specchiati la ricostruzione uscirebbe riflessa, come già successo nella
    pipeline della foto singola."""
    spec = load_mat_spec()
    K = intrinsics()
    (rvec, tvec), _ = orbit_poses(1, elevation_deg=90.0)[0]   # a picco, azimut 0
    image = render_mat(spec, rvec, tvec, K)
    ids, corners = detect_markers(image, spec)
    rvec_e, tvec_e, _, _ = estimate_pose(ids, corners, spec, K)
    origin, px, py = project_points_mm(np.array([[0, 0, 0], [60, 0, 0], [0, 60, 0]]),
                                       rvec_e, tvec_e, K)
    # vista dall'alto con camera lungo +X: +Y del tappetino non deve finire dalla
    # stessa parte di +X, e il verso deve corrispondere alla proiezione vera
    truth = project_points_mm(np.array([[0, 0, 0], [60, 0, 0], [0, 60, 0]]),
                              rvec, tvec, K)
    assert np.linalg.norm(px - truth[1]) < 6 and np.linalg.norm(py - truth[2]) < 6

    def turn(o, a, b):          # segno del prodotto vettoriale 2D: np.cross non lo fa più
        return np.sign((a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]))

    assert turn(origin, px, py) == turn(truth[0], truth[1], truth[2]), "assi specchiati"


def test_exif_focal_gives_intrinsics_without_calibrating():
    """La focale equivalente 35 mm scritta dai telefoni vale più di qualunque stima:
    su un bersaglio planare la focale è mal condizionata, e con poche foto la
    calibrazione non parte nemmeno."""
    from backend.app.scan_pipeline import intrinsics_from_exif
    width, height = 1600, 1200
    true_f = intrinsics(width, height, hfov_deg=62.0)[0, 0]
    f35 = true_f * 36.0 / width                       # equivalente 35 mm corrispondente
    got = intrinsics_from_exif(width, height, f35)
    assert got is not None and got.source == "exif" and not got.reduced_accuracy
    assert abs(got.fx - true_f) / true_f < 0.01, "focale da EXIF fuori dall'1%"
    assert intrinsics_from_exif(width, height, None) is None


def test_pose_fails_clearly_when_mat_is_not_visible():
    spec = load_mat_spec()
    with pytest.raises(PoseError) as exc:
        estimate_pose([], [], spec, intrinsics())
    assert exc.value.code == "mat_not_visible" and exc.value.hint


def test_intrinsics_estimated_from_planar_views():
    spec, K_true, frames = scene_frames(count=10, elevation_deg=42.0)
    views = [detect_markers(f["image"], spec) for f in frames]
    result = calibrate_from_views(views, (frames[0]["image"].shape[1], frames[0]["image"].shape[0]),
                                  spec)
    assert result is not None, "10 viste planari devono bastare per gli intrinseci"
    K, dist = result
    assert abs(K[0, 0] - K_true[0, 0]) / K_true[0, 0] < 0.06, "focale stimata fuori dal 6%"


def test_calibration_refuses_too_few_views():
    spec, _, frames = scene_frames(count=2)
    views = [detect_markers(f["image"], spec) for f in frames]
    assert calibrate_from_views(views, (1600, 1200), spec) is None, \
        "con 2 viste planari la calibrazione è mal condizionata: meglio dichiararlo"


def test_uniform_print_scale_is_invisible_to_the_images():
    """Documenta il motivo per cui la scala di stampa la deve misurare l'utente:
    una riduzione uniforme non lascia alcuna traccia nelle immagini. Se un giorno
    questo test fallisse, vorrebbe dire che esiste un segnale sfruttabile."""
    spec = load_mat_spec()
    K = intrinsics()
    (rvec, tvec), _ = orbit_poses(1, elevation_deg=55.0)[0]

    def scaled(s):
        return {**spec, "page_mm": [p * s for p in spec["page_mm"]],
                "markers": [{**m, "center_mm": [c * s for c in m["center_mm"]],
                             "size_mm": m["size_mm"] * s,
                             "corners_mm": [[x * s, y * s, 0] for x, y, _ in m["corners_mm"]]}
                            for m in spec["markers"]]}

    measured = {}
    for s in (1.0, 0.94):
        ids, corners = detect_markers(render_mat(scaled(s), rvec, tvec, K), spec)
        rv, tv, err, _ = estimate_pose(ids, corners, spec, K)
        measured[s] = (err, float(np.linalg.norm(camera_position_mm(rv, tv))))
    assert measured[0.94][0] < 2.0, "la stampa ridotta resta coerente: nessun errore da rilevare"
    # l'errore di scala finisce tutto nella posa, cioè in tutte le misure
    assert abs(measured[0.94][1] - 340 / 0.94) < 8


def test_ruler_scale_accepts_small_error_and_blocks_a_bad_printout():
    assert abs(scale_from_ruler(100.0) - 1.0) < 1e-9
    assert abs(scale_from_ruler(100.5) - 1.005) < 1e-9      # entro l'1%: si corregge
    for bad in (94.0, 108.0):
        with pytest.raises(PoseError) as exc:
            scale_from_ruler(bad)
        assert exc.value.code == "print_scale_wrong" and "100%" in exc.value.hint
    with pytest.raises(PoseError):
        scale_from_ruler(0)


def test_mat_geometry_error_flags_a_deformed_sheet():
    """Ciò che invece dalle immagini si vede: una deformazione NON uniforme, come
    un foglio ondulato o stampato su un formato carta diverso."""
    spec = load_mat_spec()
    K = intrinsics()
    (rvec, tvec), _ = orbit_poses(1, elevation_deg=50.0)[0]
    ids, corners = detect_markers(render_mat(spec, rvec, tvec, K), spec)
    rv, tv, _, _ = estimate_pose(ids, corners, spec, K)
    assert mat_geometry_error(ids, corners, spec, K, None, rv, tv) < 2.0

    stretched = {**spec, "markers": [{**m, "center_mm": [m["center_mm"][0] * 1.06, m["center_mm"][1]],
                                      "corners_mm": [[x * 1.06, y, 0] for x, y, _ in m["corners_mm"]]}
                                     for m in spec["markers"]]}
    ids2, corners2 = detect_markers(render_mat(stretched, rvec, tvec, K), spec)
    rv2, tv2, err2, _ = estimate_pose(ids2, corners2, spec, K, reproj_limit=99)
    assert mat_geometry_error(ids2, corners2, spec, K, None, rv2, tv2) > 3.0, \
        "una deformazione anisotropa deve emergere dall'errore di riproiezione"


def test_refined_intrinsics_recompute_even_single_marker_poses(tmp_path, monkeypatch):
    """Una posa provvisoria con un marker non può restare associata alla vecchia K."""
    import io
    from PIL import Image
    from backend.app import scan_pipeline
    from backend.app.scan_models import CameraIntrinsics, CameraPose
    from backend.app.scan_sessions import ScanStore

    store = ScanStore(tmp_path / "scans")
    session, _ = store.create()
    buf = io.BytesIO()
    Image.fromarray(np.zeros((800, 1000, 3), np.uint8)).save(buf, "JPEG")
    for index in range(4):
        session, meta = store.add_frame(session, f"f{index}", buf.getvalue())
        meta.pose = CameraPose(rvec=[0, 0, 0], tvec=[0, 0, 500],
                               reprojection_error_px=0, azimuth_deg=0,
                               elevation_deg=45, distance_mm=500, markers_used=1)
        meta.state = "accepted"
        store.save(session)
    session.intrinsics = CameraIntrinsics(
        fx=700, fy=700, cx=500, cy=400, source="fallback_fov", reduced_accuracy=True)

    marker_counts = iter((2, 2, 2, 1))

    def fake_detect(_gray, _spec):
        count = next(marker_counts)
        return list(range(count)), [np.zeros((4, 2), np.float32) for _ in range(count)]

    calls = []
    monkeypatch.setattr(scan_pipeline, "detect_markers", fake_detect)
    monkeypatch.setattr(scan_pipeline, "calibrate_from_views",
                        lambda *_: (np.array([[900., 0, 500], [0, 900., 400], [0, 0, 1]]),
                                    np.zeros(5)))

    def fake_pose(ids, corners, spec, K, dist, reproj_limit):
        calls.append(len(ids))
        return np.zeros(3), np.array([0., 0., 500.]), .2, len(ids)

    monkeypatch.setattr(scan_pipeline, "estimate_pose", fake_pose)
    scan_pipeline.refine_calibration(session, store, spec={})
    assert calls == [2, 2, 2, 1], "anche la posa con un marker va ricalcolata con la nuova K"


def test_fallback_focal_uses_the_long_side():
    """Il campo visivo riguarda il lato lungo del sensore, non la larghezza
    dell'immagine: col telefono in verticale i due non coincidono. Legare la stima
    alla larghezza sottostimava la focale del 23% su ogni scatto verticale, e con
    una focale così sbagliata nessuna posa risultava precisa."""
    from backend.app.camera_pose import TYPICAL_PHONE_EQUIV_MM
    expected = TYPICAL_PHONE_EQUIV_MM * 2400 / 36.0
    portrait = guess_intrinsics(1800, 2400)
    landscape = guess_intrinsics(2400, 1800)
    assert abs(portrait[0, 0] - expected) < 1.0
    assert abs(landscape[0, 0] - expected) < 1.0, "verticale e orizzontale devono concordare"
    assert portrait[0, 2] == 900 and portrait[1, 2] == 1200, "centro al centro dell'immagine"


def test_intrinsics_follow_frame_geometry():
    """Gli intrinseci valgono per l'immagine da cui vengono: applicarli tali e
    quali a un fotogramma ruotato o di altra risoluzione sposta il centro ottico
    di centinaia di pixel. Era la causa del rifiuto di ogni scatto orizzontale."""
    from backend.app.scan_models import CameraIntrinsics
    from backend.app.scan_pipeline import matrix_of
    intr = CameraIntrinsics(fx=1733, fy=1733, cx=900, cy=1200,
                            ref_width=1800, ref_height=2400, source="exif",
                            reduced_accuracy=False)

    same = matrix_of(intr, 1800, 2400)
    assert (same[0, 2], same[1, 2]) == (900, 1200)

    rotated = matrix_of(intr, 2400, 1800)          # stesso telefono, girato
    assert (rotated[0, 2], rotated[1, 2]) == (1200, 900), "centro non rimappato"
    assert abs(rotated[0, 0] - 1733) < 1e-6

    preview = matrix_of(intr, 540, 720)            # anteprima della guida live
    assert abs(preview[0, 0] - 1733 * 0.3) < 1e-6, "focale non riscalata"
    assert (preview[0, 2], preview[1, 2]) == (270, 360)

    assert matrix_of(intr)[0, 2] == 900, "senza dimensioni resta il riferimento"


def test_reprojection_limit_scales_with_resolution():
    """Lo stesso scatto a 2400 e a 720 px produce errori in rapporto 3:1: una
    soglia fissa in pixel sarebbe severa sulle anteprime e lasca sugli scatti."""
    from backend.app.scan_pipeline import reprojection_limit
    full = reprojection_limit(1800, 2400)
    preview = reprojection_limit(540, 720)
    assert abs(preview / full - 0.3) < 1e-6
    assert reprojection_limit(1800, 2400, provisional=True) > full
    assert reprojection_limit(0, 0) == full, "senza dimensioni vale il riferimento"
