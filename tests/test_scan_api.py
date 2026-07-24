import io, json, time
import numpy as np
import pytest
from PIL import Image
from fastapi.testclient import TestClient
from backend.app import scan_api
from backend.app.main import app
from backend.app.scan_sessions import ScanStore


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Storage isolato: i test non devono toccare jobs/ del progetto."""
    monkeypatch.setattr(scan_api, "STORE", ScanStore(tmp_path / "scans"))
    return TestClient(app, raise_server_exceptions=False)


def photo(w=1920, h=1080, fmt="JPEG"):
    rng = np.random.default_rng(0)
    arr = rng.integers(0, 255, (h, w, 3), dtype=np.uint8)
    buf = io.BytesIO(); Image.fromarray(arr).save(buf, fmt, **({"quality": 92} if fmt == "JPEG" else {}))
    return buf.getvalue()


def new_session(client, **kw):
    r = client.post("/api/scan/sessions", json={"mat_mode": "aruco", **kw})
    assert r.status_code == 200, r.text
    body = r.json()
    return body["session"]["id"], body["token"], body


def upload(client, sid, token, frame_id="f0", data=None):
    return client.post(f"/api/scan/sessions/{sid}/frames",
                       headers={"X-Scan-Token": token},
                       files={"image": ("x.jpg", data or photo(), "image/jpeg")},
                       data={"meta": json.dumps({"frame_id": frame_id})})


def test_create_returns_token_in_fragment_never_in_query(client):
    sid, token, body = new_session(client)
    url = body["mobile_url"]
    assert f"?scan={sid}" in url
    assert url.split("#", 1)[1] == f"t={token}", "il token deve stare nel fragment"
    assert token not in url.split("#", 1)[0], "il token in query finirebbe nei log di uvicorn"
    assert "token" not in body["session"], "la vista pubblica non deve contenere il token"


def test_auth_required_and_enforced(client):
    sid, token, _ = new_session(client)
    assert client.get(f"/api/scan/sessions/{sid}").json()["code"] == "missing_token"
    assert client.get(f"/api/scan/sessions/{sid}",
                      headers={"X-Scan-Token": "sbagliato"}).status_code == 403
    assert client.get(f"/api/scan/sessions/{sid}", headers={"X-Scan-Token": token}).status_code == 200


def test_pairing_rejects_a_second_phone(client):
    sid, token, _ = new_session(client)
    assert client.post(f"/api/scan/sessions/{sid}/pair", json={"token": token}).json()["paired"] is True
    second = client.post(f"/api/scan/sessions/{sid}/pair", json={"token": token})
    assert second.status_code == 409 and second.json()["code"] == "already_paired"


def test_upload_is_idempotent_per_frame_id(client):
    sid, token, _ = new_session(client)
    first = upload(client, sid, token, "abc")
    again = upload(client, sid, token, "abc")          # rete caduta e reinvio
    assert first.status_code == again.status_code == 200
    assert first.json()["frame"]["filename"] == again.json()["frame"]["filename"]
    assert len(client.get(f"/api/scan/sessions/{sid}/frames",
                          headers={"X-Scan-Token": token}).json()["frames"]) == 1


def test_uploaded_frame_is_readable_and_exif_normalised(client):
    sid, token, _ = new_session(client)
    # JPEG con EXIF orientation 6 (ruotato di 90°): cv2.imdecode lo ignorerebbe
    img = Image.fromarray(np.zeros((1080, 1920, 3), np.uint8))
    exif = img.getexif(); exif[274] = 6
    buf = io.BytesIO(); img.save(buf, "JPEG", exif=exif)
    r = upload(client, sid, token, "rot", buf.getvalue())
    q = r.json()["frame"]["quality"]
    assert (q["width"], q["height"]) == (1080, 1920), "orientamento EXIF non applicato"
    name = r.json()["frame"]["filename"]
    got = client.get(f"/api/scan/sessions/{sid}/frames/{name}", headers={"X-Scan-Token": token})
    assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg"


def test_fake_mime_is_rejected(client):
    sid, token, _ = new_session(client)
    r = upload(client, sid, token, "bad", b"non sono una immagine")
    assert r.status_code == 415 and r.json()["code"] == "invalid_image"


def test_oversized_frame_is_rejected(client):
    sid, token, _ = new_session(client)
    scan_api.STORE.limits.max_file_bytes = 5000
    r = upload(client, sid, token, "big")
    assert r.status_code == 413 and r.json()["code"] == "frame_too_large"


def test_frame_limit_enforced(client):
    sid, token, _ = new_session(client)
    scan_api.STORE.limits.max_frames = 2
    for i in range(2):
        assert upload(client, sid, token, f"f{i}").status_code == 200
    r = upload(client, sid, token, "f2")
    assert r.status_code == 409 and r.json()["code"] == "too_many_frames"


def test_path_traversal_blocked(client):
    sid, token, _ = new_session(client)
    r = client.get(f"/api/scan/sessions/{sid}/frames/..%2F..%2Fsession.json",
                   headers={"X-Scan-Token": token})
    assert r.status_code == 404


def test_patch_excludes_frame(client):
    sid, token, _ = new_session(client)
    upload(client, sid, token, "f0")
    r = client.patch(f"/api/scan/sessions/{sid}/frames/f0", json={"state": "excluded"},
                     headers={"X-Scan-Token": token})
    assert r.status_code == 200 and r.json()["state"] == "excluded"


def test_expired_session_reports_410(client):
    sid, token, _ = new_session(client)
    path = scan_api.STORE._dir(sid) / "session.json"
    raw = json.loads(path.read_text()); raw["expires_at"] = time.time() - 1
    path.write_text(json.dumps(raw))
    r = client.get(f"/api/scan/sessions/{sid}", headers={"X-Scan-Token": token})
    assert r.status_code == 410 and r.json()["code"] == "session_expired"


def test_delete_removes_data_from_disk(client):
    sid, token, _ = new_session(client)
    upload(client, sid, token, "f0")
    folder = scan_api.STORE._dir(sid)
    assert folder.exists()
    assert client.delete(f"/api/scan/sessions/{sid}", headers={"X-Scan-Token": token}).status_code == 200
    assert not folder.exists()
    assert client.get(f"/api/scan/sessions/{sid}", headers={"X-Scan-Token": token}).status_code == 404


def test_cleanup_removes_old_sessions(client, tmp_path):
    sid, _, _ = new_session(client)
    path = scan_api.STORE._dir(sid) / "session.json"
    raw = json.loads(path.read_text())
    raw["created_at"] = raw["updated_at"] = time.time() - 90000      # oltre 24 h
    path.write_text(json.dumps(raw))
    scan_api.STORE.cleanup()
    assert not scan_api.STORE._dir(sid).exists()


def test_mat_scale_from_ruler(client):
    sid, token, _ = new_session(client)
    ok = client.post(f"/api/scan/sessions/{sid}/mat-scale", json={"measured_mm": 100.4},
                     headers={"X-Scan-Token": token})
    assert ok.status_code == 200 and abs(ok.json()["mat_scale_factor"] - 1.004) < 1e-6
    bad = client.post(f"/api/scan/sessions/{sid}/mat-scale", json={"measured_mm": 94},
                      headers={"X-Scan-Token": token})
    assert bad.status_code == 422 and bad.json()["code"] == "print_scale_wrong"


def test_qr_is_generated_locally_as_svg(client):
    sid, token, _ = new_session(client)
    r = client.get(f"/api/scan/qr/{sid}.svg", headers={"X-Scan-Token": token})
    assert r.status_code == 200 and r.headers["content-type"] == "image/svg+xml"
    assert r.text.lstrip().startswith("<?xml") and "<svg" in r.text


def test_unknown_session_is_404_not_500(client):
    r = client.get("/api/scan/sessions/" + "0" * 32, headers={"X-Scan-Token": "x"})
    assert r.status_code == 404 and r.json()["code"] == "session_not_found"
    bad = client.get("/api/scan/sessions/non-un-id", headers={"X-Scan-Token": "x"})
    assert bad.status_code == 404
