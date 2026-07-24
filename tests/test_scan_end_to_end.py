"""Giro completo attraverso l'API, con foto sintetiche realistiche."""
import cv2
import io
import json
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient
from backend.app import scan_api
from backend.app.main import app
from backend.app.scan_sessions import ScanStore
from tests.test_multiview_segmentation import scene


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(scan_api, "STORE", ScanStore(tmp_path / "scans"))
    return TestClient(app, raise_server_exceptions=False)


def jpeg_of(image_bgr, quality=92):
    ok, buf = cv2.imencode(".jpg", image_bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    assert ok
    return buf.tobytes()


def photo(elevation, index, count=10):
    _, _, image, _, _, _ = scene(elevation=elevation, azimuth_index=index, count=count)
    return jpeg_of(image)


def send(client, sid, token, frame_id, data):
    return client.post(f"/api/scan/sessions/{sid}/frames", headers={"X-Scan-Token": token},
                       files={"image": ("s.jpg", data, "image/jpeg")},
                       data={"meta": json.dumps({"frame_id": frame_id})})


def capture_session(client, elevations=(40.0, 12.0), count=10):
    r = client.post("/api/scan/sessions", json={"mat_mode": "aruco"}).json()
    sid, token = r["session"]["id"], r["token"]
    client.post(f"/api/scan/sessions/{sid}/pair", json={"token": token})
    client.post(f"/api/scan/sessions/{sid}/mat-scale", json={"measured_mm": 100.0},
                headers={"X-Scan-Token": token})
    accepted = 0
    for elevation in elevations:
        for index in range(count):
            body = send(client, sid, token, f"e{elevation}i{index}", photo(elevation, index, count)).json()
            accepted += bool(body.get("accepted"))
    return sid, token, accepted


def test_full_capture_and_reconstruction(client):
    sid, token, accepted = capture_session(client)
    assert accepted >= 12, f"troppe foto rifiutate: {accepted} accettate"
    client.post(f"/api/scan/sessions/{sid}/mat-scale", json={"measured_mm": 100.4},
                headers={"X-Scan-Token": token})

    state = client.get(f"/api/scan/sessions/{sid}", headers={"X-Scan-Token": token}).json()
    coverage = state["coverage"]
    assert len(coverage["covered_sectors"]) >= 8, "copertura orbitale insufficiente"
    assert coverage["largest_gap_deg"] <= 90
    assert all(f["pose"] for f in state["frames"] if f["state"] == "accepted")

    result = client.post(f"/api/scan/sessions/{sid}/reconstruct", json={},
                         headers={"X-Scan-Token": token})
    assert result.status_code == 200, result.text
    reconstruction = result.json()["reconstruction"]
    assert reconstruction["status"] == "done" and reconstruction["watertight"]
    # Oggetto vero 80 × 40 × 30. Il visual hull è per costruzione un sovra-insieme e
    # gli intrinseci sono stimati dalle sole viste planari: l'eccesso misurato arriva
    # a ~15% ed è nella direzione sicura. Mai sotto il vero.
    assert 78 <= reconstruction["bbox_mm"][0] <= 98, reconstruction["bbox_mm"]
    assert 38 <= reconstruction["bbox_mm"][1] <= 55, reconstruction["bbox_mm"]
    assert 28 <= reconstruction["height_mm"] <= 40
    assert 0.0 < reconstruction["confidence_score"] <= 1.0
    assert reconstruction["height_tolerance_mm"] is not None
    assert any("rientranze" in w for w in reconstruction["warnings"]), \
        "va detto che le cavità nascoste non si vedono"
    assert len(reconstruction["footprint_mm"]) >= 4

    for extension, magic in (("glb", b"glTF"), ("stl", None)):
        download = client.get(f"/api/scan/sessions/{sid}/scan.{extension}",
                              headers={"X-Scan-Token": token})
        assert download.status_code == 200 and len(download.content) > 500
        if magic:
            assert download.content[:4] == magic
        else:
            mesh = trimesh.load(io.BytesIO(download.content), file_type="stl")
            assert np.allclose(mesh.extents, reconstruction["bbox_mm"], atol=.2), \
                "STL e misure corrette per la scala di stampa non coincidono"


def test_scan_footprint_generates_a_bin(client):
    """Il pezzo che dà senso a tutto: l'impronta scansionata deve alimentare il
    generatore esistente senza passaggi manuali."""
    sid, token, _ = capture_session(client)
    reconstruction = client.post(f"/api/scan/sessions/{sid}/reconstruct", json={},
                                 headers={"X-Scan-Token": token}).json()["reconstruction"]
    height = reconstruction["height_mm"]
    suggested_z = max(1, int(np.ceil((height + 6.0) / 7)))     # tasca + pavimento
    generated = client.post("/api/generate", json={
        "outline_mm": reconstruction["footprint_mm"],
        "params": {"grid_x": 4, "grid_y": 3, "height_z": suggested_z}})
    assert generated.status_code == 200, generated.text
    stats = generated.json()["stats"]
    assert stats["watertight"] and stats["bbox"][2] == suggested_z * 7


def test_blurred_frame_is_rejected_with_a_reason(client):
    r = client.post("/api/scan/sessions", json={}).json()
    sid, token = r["session"]["id"], r["token"]
    _, _, image, _, _, _ = scene(elevation=35.0)
    blurred = cv2.GaussianBlur(image, (41, 41), 0)
    body = send(client, sid, token, "mossa", jpeg_of(blurred)).json()
    assert body["accepted"] is False
    assert any("sfocata" in reason or "mossa" in reason for reason in body["reasons"]), body["reasons"]


def test_frame_without_the_mat_is_rejected(client):
    r = client.post("/api/scan/sessions", json={}).json()
    sid, token = r["session"]["id"], r["token"]
    noise = np.random.default_rng(1).integers(0, 255, (1200, 1600, 3), dtype=np.uint8)
    body = send(client, sid, token, "niente-mat", jpeg_of(noise)).json()
    assert body["accepted"] is False
    assert any("tappetino" in reason for reason in body["reasons"]), body["reasons"]


def test_duplicate_viewpoint_is_flagged(client):
    r = client.post("/api/scan/sessions", json={}).json()
    sid, token = r["session"]["id"], r["token"]
    first = send(client, sid, token, "a", photo(35.0, 0)).json()
    assert first["accepted"]
    again = send(client, sid, token, "b", photo(35.0, 0)).json()
    assert again["accepted"], "una vista simile è gialla, non inutilizzabile"
    assert any("già acquisita" in reason for reason in again["warnings"]), again["warnings"]


def test_live_guide_checks_a_frame_without_storing_it(client):
    r = client.post("/api/scan/sessions", json={}).json()
    sid, token = r["session"]["id"], r["token"]
    guided = client.post(
        f"/api/scan/sessions/{sid}/guide",
        headers={"X-Scan-Token": token},
        files={"image": ("preview.jpg", photo(35.0, 0), "image/jpeg")})
    assert guided.status_code == 200, guided.text
    body = guided.json()
    assert body["ready"] and body["checks"]["markers"]["ok"]
    state = client.get(f"/api/scan/sessions/{sid}",
                       headers={"X-Scan-Token": token}).json()
    assert state["frames"] == [], "le anteprime della guida non vanno conservate"


def test_reconstruction_without_enough_views_explains_what_to_do(client):
    r = client.post("/api/scan/sessions", json={}).json()
    sid, token = r["session"]["id"], r["token"]
    send(client, sid, token, "solo-una", photo(35.0, 0))
    failed = client.post(f"/api/scan/sessions/{sid}/reconstruct", json={},
                         headers={"X-Scan-Token": token})
    assert failed.status_code == 422
    body = failed.json()
    assert body["code"] == "not_enough_views" and body["hint"]
    state = client.get(f"/api/scan/sessions/{sid}", headers={"X-Scan-Token": token}).json()
    assert state["reconstruction"]["status"] == "failed"
    assert state["reconstruction"]["error"]["code"] == "not_enough_views"


def test_coverage_hint_asks_for_a_low_view(client):
    r = client.post("/api/scan/sessions", json={}).json()
    sid, token = r["session"]["id"], r["token"]
    for index in range(4):
        send(client, sid, token, f"alta{index}", photo(45.0, index, count=4))
    state = client.get(f"/api/scan/sessions/{sid}", headers={"X-Scan-Token": token}).json()
    hint = state["coverage"]["next_hint"]
    reasons = [m["reason"] for m in state["coverage"]["missing_views"]]
    assert any("bassa" in reason for reason in reasons), reasons
    assert "Abbassa" in hint, hint


def test_download_before_reconstruction_is_a_clear_404(client):
    r = client.post("/api/scan/sessions", json={}).json()
    sid, token = r["session"]["id"], r["token"]
    missing = client.get(f"/api/scan/sessions/{sid}/scan.glb", headers={"X-Scan-Token": token})
    assert missing.status_code == 404 and missing.json()["hint"]
