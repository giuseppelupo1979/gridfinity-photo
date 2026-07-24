import hashlib
import numpy as np
import pytest
from backend.app.camera_pose import load_mat_spec
from backend.app.scan_quality import (confidence, coverage, height_uncertainty_mm,
                                      largest_azimuth_gap, missing_views, next_hint)
from backend.app.visual_hull import HullError, reconstruct
from tests.scan_scene import box_mesh, cylinder_mesh, l_shape_mesh, scene_frames

LOW, HIGH = 10.0, 40.0          # due anelli: quello basso serve per l'altezza


def frames_for(solid, elevations=(HIGH, LOW), count=12):
    out = []
    for elevation in elevations:
        _, _, rendered = scene_frames(solid=solid, count=count, elevation_deg=elevation)
        out += [{"silhouette": f["silhouette"], "rvec": f["rvec"], "tvec": f["tvec"],
                 "K": f["K"], "azimuth_deg": f["azimuth_deg"],
                 "elevation_deg": f["elevation_deg"]} for f in rendered]
    return out


@pytest.fixture(scope="module")
def spec():
    return load_mat_spec()


@pytest.mark.parametrize("name,solid,expected", [
    ("box", box_mesh(80, 40, 30), (80, 40, 30)),
    ("cilindro", cylinder_mesh(25, 40), (50, 50, 40)),
    ("L asimmetrica", l_shape_mesh(), (80, 40, 26)),
])
def test_known_solids_are_reconstructed_within_tolerance(spec, name, solid, expected):
    """Il visual hull è per costruzione un sovra-insieme dell'oggetto: si accetta
    un eccesso, mai un difetto (una tasca più larga si stampa, una più stretta no)."""
    result = reconstruct(frames_for(solid), spec)
    assert result.watertight, f"{name}: mesh non chiusa"
    assert abs(float(result.mesh.bounds[0][2])) < 1e-6, "base non allineata a Z=0"
    for axis, (got, want) in enumerate(zip(result.bbox_mm, expected)):
        assert got >= want - 1.5, f"{name}: asse {axis} sotto il vero ({got} < {want})"
        assert got <= want + 7.0, f"{name}: asse {axis} troppo abbondante ({got} > {want})"


def test_height_needs_low_views_and_the_bias_is_declared(spec):
    """L'altezza si stringe solo con viste basse. La sovrastima non è un difetto da
    nascondere: viene stimata e dichiarata all'utente."""
    high_only = reconstruct(frames_for(box_mesh(80, 40, 30), elevations=(40.0, 32.0)), spec)
    with_low = reconstruct(frames_for(box_mesh(80, 40, 30), elevations=(40.0, LOW)), spec)
    assert high_only.height_mm > with_low.height_mm + 2, \
        "senza viste basse l'altezza deve risultare visibilmente sovrastimata"
    assert with_low.height_mm <= 31.5

    tolerance_high = height_uncertainty_mm(high_only.footprint_mm, 32.0)
    tolerance_low = height_uncertainty_mm(with_low.footprint_mm, LOW)
    assert tolerance_high > tolerance_low, "l'incertezza deve crescere con l'elevazione minima"
    assert tolerance_high >= (high_only.height_mm - 30) * 0.5, \
        "l'incertezza dichiarata deve essere dello stesso ordine dell'errore reale"


def test_l_shape_is_not_mirrored(spec):
    """La L ha il braccio lungo su +X e quello corto su +Y: se la pipeline
    ribaltasse un asse, l'impronta risulterebbe riflessa."""
    solid = l_shape_mesh(long_mm=80, short_mm=40, thick_mm=24, height_mm=26)
    result = reconstruct(frames_for(solid), spec)
    footprint = np.asarray(result.footprint_mm)
    truth = solid[0][:6, :2]

    def arm_lengths(points):
        low_y = points[points[:, 1] < points[:, 1].mean()]
        low_x = points[points[:, 0] < points[:, 0].mean()]
        return np.ptp(low_y[:, 0]), np.ptp(low_x[:, 1])

    got_x, got_y = arm_lengths(footprint)
    want_x, want_y = arm_lengths(truth)
    assert got_x > got_y, "il braccio lungo deve restare su X"
    assert abs(got_x - want_x) < 8 and abs(got_y - want_y) < 8, "impronta specchiata o ruotata"


def test_one_bad_silhouette_does_not_destroy_the_object(spec):
    """Una maschera sporca capita: con la tolleranza di una vista l'oggetto resta."""
    frames = frames_for(box_mesh(80, 40, 30))
    frames[3]["silhouette"] = np.zeros_like(frames[3]["silhouette"])   # tutta fondo
    with pytest.raises(HullError) as exc:                  # meglio un errore che una mesh vuota
        reconstruct(frames, spec, max_outlier_views=0)
    assert exc.value.code == "empty_hull" and exc.value.hint
    tolerant = reconstruct(frames, spec, max_outlier_views=1)
    assert tolerant.bbox_mm[0] >= 78 and tolerant.bbox_mm[2] >= 28, \
        "tollerando una vista outlier l'oggetto deve sopravvivere"


def test_uncertain_pixels_do_not_carve(spec):
    """I pixel incerti (oggetto contro la stanza nelle viste basse) non devono
    scavare: meglio un ingombro abbondante che un oggetto mangiato."""
    frames = frames_for(box_mesh(80, 40, 30))
    for f in frames[:4]:
        f["silhouette"] = np.where(f["silhouette"] > 0, 255, 128).astype(np.uint8)
    result = reconstruct(frames, spec)
    assert result.bbox_mm[0] >= 78 and result.bbox_mm[2] >= 28


def test_reconstruction_is_deterministic(spec):
    frames = frames_for(box_mesh(80, 40, 30))
    digests = []
    for _ in range(2):
        r = reconstruct(frames, spec)
        digests.append(hashlib.sha256(np.round(r.mesh.vertices, 4).tobytes()).hexdigest())
    assert digests[0] == digests[1], "stessa sessione deve dare la stessa geometria"


def test_too_few_views_fails_with_a_useful_message(spec):
    with pytest.raises(HullError) as exc:
        reconstruct(frames_for(box_mesh(80, 40, 30))[:1], spec)
    assert exc.value.code == "not_enough_views" and exc.value.hint


def test_mesh_exports_to_glb_and_stl(spec):
    result = reconstruct(frames_for(box_mesh(80, 40, 30)), spec)
    glb = result.mesh.export(file_type="glb")
    stl = result.mesh.export(file_type="stl")
    assert len(glb) > 500 and glb[:4] == b"glTF"
    assert len(stl) > 500


def test_footprint_feeds_the_bin_generator(spec):
    """L'impronta della scansione deve essere utilizzabile così com'è dal
    generatore esistente, senza conversioni."""
    from backend.app.geometry import build_mesh
    from backend.app.models import BinParams
    result = reconstruct(frames_for(box_mesh(80, 40, 30)), spec)
    mesh, stats = build_mesh(result.footprint_mm, BinParams(grid_x=3, grid_y=2, height_z=5))
    assert mesh.is_watertight and stats["watertight"]


def test_coverage_and_confidence_react_to_missing_views():
    full = [(a * 30.0, 35.0) for a in range(12)] + [(a * 60.0, 12.0) for a in range(6)]
    half = [(a * 30.0, 35.0) for a in range(6)]
    cov_full, cov_half = coverage(full), coverage(half)
    assert cov_full["coverage_score"] > cov_half["coverage_score"]
    assert cov_half["largest_gap_deg"] > 90
    errors = [0.5] * len(full)
    assert confidence(cov_full["coverage_score"], errors, 0.0) > \
           confidence(cov_half["coverage_score"], errors[:6], 0.0)
    assert confidence(cov_full["coverage_score"], errors, 0.0) > \
           confidence(cov_full["coverage_score"], errors, 0.5), "escludere frame deve pesare"
    assert confidence(cov_full["coverage_score"], [1.9] * len(full), 0.0) < \
           confidence(cov_full["coverage_score"], [0.2] * len(full), 0.0)


def test_missing_views_point_at_the_real_gap():
    poses = [(a, 35.0) for a in (0, 30, 60, 90, 120, 150)]      # manca tutta la metà 180-330
    todo = missing_views(poses)
    assert todo, "un buco di 180° deve produrre richieste"
    low_first = [m for m in todo if "bassa" in m.reason]
    assert low_first and low_first[0].priority == 1, "la vista bassa è la più urgente"
    gaps = [m.azimuth_deg for m in todo if m.reason == "Settore non inquadrato."]
    assert gaps and all(180 <= a <= 360 for a in gaps), f"settori indicati sbagliati: {gaps}"
    assert "Abbassa" in next_hint(poses)
    sweep_hint = next_hint(poses + [(0, 15.0)])
    assert "automaticamente" in sweep_hint and "°" not in sweep_hint, \
        "la scansione continua non deve far inseguire una coordinata precisa"


def test_largest_gap_handles_wraparound():
    assert largest_azimuth_gap([350, 10, 20]) == pytest.approx(330.0)
    assert largest_azimuth_gap([0, 90, 180, 270]) == pytest.approx(90.0)
    assert largest_azimuth_gap([]) == 360.0
