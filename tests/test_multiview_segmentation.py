import cv2
import numpy as np
import pytest
from backend.app.camera_pose import detect_markers, estimate_pose, load_mat_spec
from backend.app.multiview_segmentation import (apply_mask_edits, mat_plane_mask, segment_frame,
                                                silhouette_verdict)
from backend.app.visual_hull import BACKGROUND, OBJECT, UNCERTAIN, reconstruct
from tests.scan_scene import box_mesh, intrinsics, orbit_poses, render_mat, render_silhouette


def scene(object_grey=35, elevation=35.0, azimuth_index=0, count=8, solid=None,
          room_grey=95, shadow=False):
    """Foto sintetica realistica: tappetino, oggetto colorato appoggiato sopra e la
    "stanza" attorno al foglio (che è ciò che rende difficili le viste basse)."""
    spec = load_mat_spec()
    K = intrinsics()
    (rvec, tvec), _ = orbit_poses(count, elevation_deg=elevation)[azimuth_index]
    mat = render_mat(spec, rvec, tvec, K)
    image = np.where(mat == 90, room_grey, mat).astype(np.uint8)      # fondo = stanza
    image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    solid = solid or box_mesh(80, 40, 30)
    truth = render_silhouette(solid[0], solid[1], rvec, tvec, K)
    if shadow:                                                        # ombra proiettata
        shifted = np.roll(truth, 40, axis=1)
        image[(shifted > 0) & (truth == 0)] = (
            image[(shifted > 0) & (truth == 0)] * 0.72).astype(np.uint8)
    image[truth > 0] = (object_grey, object_grey, object_grey + 25)
    return spec, K, image, truth, rvec, tvec


def pose_from(image, spec, K):
    ids, corners = detect_markers(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), spec)
    return estimate_pose(ids, corners, spec, K)[:2]


def iou(a, b):
    a, b = a > 0, b > 0
    union = (a | b).sum()
    return float((a & b).sum() / union) if union else 0.0


@pytest.mark.parametrize("object_grey,label", [(35, "oggetto scuro"), (180, "oggetto chiaro")])
def test_object_is_isolated_whatever_its_tone(object_grey, label):
    spec, K, image, truth, _, _ = scene(object_grey=object_grey)
    rvec, tvec = pose_from(image, spec, K)
    silhouette, info = segment_frame(image, spec, rvec, tvec, K)
    assert iou(silhouette == OBJECT, truth) > 0.85, f"{label}: silhouette poco aderente"
    assert silhouette_verdict(info)[0] in ("verde", "giallo")


def test_object_almost_the_colour_of_the_paper_is_reported_not_guessed():
    """Un oggetto quasi bianco su carta bianca è il caso difficile per eccellenza.
    Alla soglia predefinita non si riesce a isolarlo: va detto, non inventato. Con la
    soglia abbassata il recupero è possibile, ed è ciò che l'utente può fare."""
    spec, K, image, truth, _, _ = scene(object_grey=224)
    rvec, tvec = pose_from(image, spec, K)
    silhouette, info = segment_frame(image, spec, rvec, tvec, K)
    verdict, reason = silhouette_verdict(info)
    assert verdict == "rosso" and reason, "il fallimento deve essere dichiarato"
    assert (silhouette == OBJECT).sum() == 0, "meglio nessuna maschera che una inventata"

    # Il rifiuto ombre ha un punto cieco dichiarato: un oggetto chiaro e poco colorato
    # è più scuro della carta con tinta quasi neutra, esattamente come un'ombra.
    # Disattivandolo, e abbassando la soglia, l'oggetto si recupera.
    recovered, _ = segment_frame(image, spec, rvec, tvec, K, sensitivity=0.0,
                                 shadow_rejection=False)
    assert iou(recovered == OBJECT, truth) > 0.8, "con soglia bassa deve essere recuperabile"


def test_mat_is_always_certain_background():
    spec, K, image, _, _, _ = scene(elevation=20.0)
    rvec, tvec = pose_from(image, spec, K)
    silhouette, _ = segment_frame(image, spec, rvec, tvec, K)
    mat = mat_plane_mask(image.shape, spec, rvec, tvec, K)
    assert (silhouette[mat > 0] != UNCERTAIN).any(), "sul tappetino qualcosa deve essere deciso"
    assert (silhouette[mat > 0] == BACKGROUND).mean() > 0.5


def test_room_becomes_background_only_when_the_object_stands_out():
    """Fuori dal tappetino si scava solo se l'oggetto si distingue nettamente dalla
    stanza: è ciò che rende utili le viste basse senza rischiare di mangiare
    l'oggetto quando il contrasto è scarso."""
    spec, K, image, _, _, _ = scene(elevation=15.0, object_grey=30, room_grey=190)
    rvec, tvec = pose_from(image, spec, K)
    _, good = segment_frame(image, spec, rvec, tvec, K)
    assert good["room_is_certain"], "oggetto scuro su stanza chiara: contrasto netto"

    spec, K, dim, _, _, _ = scene(elevation=15.0, object_grey=96, room_grey=95)
    rvec, tvec = pose_from(dim, spec, K)
    _, poor = segment_frame(dim, spec, rvec, tvec, K)
    assert not poor["room_is_certain"], "oggetto e stanza quasi identici: meglio astenersi"
    assert poor["room_contrast"] is None or poor["room_contrast"] < good["room_contrast"]


def test_markers_are_not_taken_for_the_object():
    spec, K, image, _, _, _ = scene()
    rvec, tvec = pose_from(image, spec, K)
    silhouette, _ = segment_frame(image, spec, rvec, tvec, K)
    from backend.app.multiview_segmentation import marker_mask
    markers = marker_mask(image.shape, spec, rvec, tvec, K)
    assert (silhouette[markers > 0] != OBJECT).all(), "i marker stampati non sono oggetto"


def test_shadow_is_rejected():
    spec, K, image, truth, _, _ = scene(shadow=True)
    rvec, tvec = pose_from(image, spec, K)
    silhouette, info = segment_frame(image, spec, rvec, tvec, K, shadow_rejection=True)
    area_ratio = (silhouette == OBJECT).sum() / max(1, (truth > 0).sum())
    assert area_ratio < 1.35, f"l'ombra è finita nella silhouette (area {area_ratio:.2f}×)"


def test_verdict_flags_empty_and_full_masks():
    assert silhouette_verdict({"object_ratio": 0.0})[0] == "rosso"
    assert silhouette_verdict({"object_ratio": 0.9})[0] == "rosso"
    assert silhouette_verdict({"object_ratio": 0.05, "touches_border": True})[0] == "giallo"
    colour, reason = silhouette_verdict({"object_ratio": 0.0, "reason": "tappetino non inquadrato"})
    assert colour == "rosso" and reason


def test_manual_edits_change_the_mask():
    silhouette = np.full((200, 200), BACKGROUND, np.uint8)
    edited = apply_mask_edits(silhouette, [{"x": 100, "y": 100, "radius": 20, "mode": "add"}])
    assert edited[100, 100] == OBJECT and edited[10, 10] == BACKGROUND
    cleared = apply_mask_edits(edited, [{"x": 100, "y": 100, "radius": 30, "mode": "erase"}])
    assert cleared[100, 100] == BACKGROUND
    assert apply_mask_edits(silhouette, [{"bad": "data"}]) is not None   # nessun crash


def test_segmentation_feeds_the_hull_end_to_end():
    """Catena completa senza dati sintetici già pronti: foto -> posa -> silhouette
    -> volume, con le misure che tornano."""
    spec = load_mat_spec()
    frames = []
    for elevation in (40.0, 12.0):
        for index in range(10):
            _, K, image, _, _, _ = scene(elevation=elevation, azimuth_index=index, count=10)
            rvec, tvec = pose_from(image, spec, K)
            silhouette, info = segment_frame(image, spec, rvec, tvec, K)
            if silhouette_verdict(info)[0] != "rosso":
                frames.append({"silhouette": silhouette, "rvec": rvec, "tvec": tvec, "K": K})
    assert len(frames) >= 16, f"troppi fotogrammi scartati: {len(frames)}"
    result = reconstruct(frames, spec, max_outlier_views=1)
    assert result.watertight
    assert 78 <= result.bbox_mm[0] <= 92, f"larghezza {result.bbox_mm[0]} fuori scala"
    assert 38 <= result.bbox_mm[1] <= 50, f"profondità {result.bbox_mm[1]} fuori scala"
    assert 28 <= result.height_mm <= 38, f"altezza {result.height_mm} fuori scala"
