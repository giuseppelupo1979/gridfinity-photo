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
    # come gestore di contesto: senza, TestClient apre e chiude un portale a ogni
    # richiesta e i lavori in background verrebbero annullati appena avviati
    monkeypatch.setattr(scan_api, "STORE", ScanStore(tmp_path / "scans"))
    with TestClient(app, raise_server_exceptions=False) as ready_client:
        yield ready_client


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


def reconstruct_and_wait(client, sid, token, timeout_s=180):
    """La ricostruzione è un lavoro in background: si avvia e se ne segue lo stato."""
    import time
    start = client.post(f"/api/scan/sessions/{sid}/reconstruct", json={},
                        headers={"X-Scan-Token": token})
    if start.status_code != 200:
        return start, None
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        state = client.get(f"/api/scan/sessions/{sid}",
                           headers={"X-Scan-Token": token}).json()
        if state["reconstruction"]["status"] in ("done", "failed"):
            return start, state
        time.sleep(0.3)
    raise AssertionError("ricostruzione non conclusa entro il tempo previsto")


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

    start, final = reconstruct_and_wait(client, sid, token)
    assert start.status_code == 200, start.text
    reconstruction = final["reconstruction"]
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
    # la calibrazione affinata va salvata: prima restavano gli errori provvisori (6-12 px)
    assert max(f["pose"]["reprojection_error_px"] for f in final["frames"] if f["pose"]) < 4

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
    _, final = reconstruct_and_wait(client, sid, token)
    reconstruction = final["reconstruction"]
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
    _, final = reconstruct_and_wait(client, sid, token, timeout_s=60)
    error = final["reconstruction"]["error"]
    assert final["reconstruction"]["status"] == "failed"
    assert error["code"] == "not_enough_views" and error["hint"]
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


def test_reconstruction_runs_in_background_with_progress(client):
    """Su venti scatti a piena risoluzione l'elaborazione dura minuti: tenerla dentro
    la richiesta la rendeva ostaggio dei timeout di proxy e browser, e una risposta
    persa lasciava l'interfaccia bloccata su «ricostruzione in corso» a lavoro finito.
    L'avvio deve quindi rispondere subito e lo stato leggersi dalla sessione."""
    import time
    sid, token, _ = capture_session(client)
    started = time.time()
    kickoff = client.post(f"/api/scan/sessions/{sid}/reconstruct", json={},
                          headers={"X-Scan-Token": token})
    elapsed = time.time() - started
    assert kickoff.status_code == 200, kickoff.text
    assert elapsed < 3.0, f"l'avvio ha bloccato la richiesta per {elapsed:.1f}s"
    assert kickoff.json()["reconstruction"]["status"] == "running"

    seen = set()
    for _ in range(200):
        state = client.get(f"/api/scan/sessions/{sid}",
                           headers={"X-Scan-Token": token}).json()["reconstruction"]
        seen.add(state["phase"])
        if state["status"] in ("done", "failed"):
            break
        time.sleep(0.5)
    assert state["status"] == "done", f"non conclusa: {state}"
    assert state["progress"] == 1.0
    assert seen - {"", "avvio"}, f"nessuna fase riportata durante il lavoro: {seen}"
    assert state["bbox_mm"] and state["watertight"]


def test_second_reconstruction_is_refused_while_running(client):
    """Due click sul pulsante non devono avviare due elaborazioni sullo stesso
    volume: sono minuti di CPU su una macchina che ne ha poca."""
    sid, token, _ = capture_session(client)
    first = client.post(f"/api/scan/sessions/{sid}/reconstruct", json={},
                        headers={"X-Scan-Token": token})
    assert first.status_code == 200
    second = client.post(f"/api/scan/sessions/{sid}/reconstruct", json={},
                         headers={"X-Scan-Token": token})
    assert second.status_code == 409 and second.json()["code"] == "already_running"
