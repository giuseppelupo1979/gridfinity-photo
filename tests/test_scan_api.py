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


def good_photo(index=0):
    """Scatto vero del tappetino: quelli senza tappetino vengono scartati e, da
    quando gli scarti si cancellano subito, non restano in sessione."""
    from tests.test_scan_end_to_end import photo as mat_photo
    return mat_photo(40.0, index % 10)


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
    shot = good_photo()
    first = upload(client, sid, token, "abc", shot)
    again = upload(client, sid, token, "abc", shot)    # rete caduta e reinvio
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
    # senza tappetino lo scatto è scartato e cancellato subito: non occupa posto
    assert r.json()["accepted"] is False
    assert not list(scan_api.STORE.frames_dir(sid).glob("*.jpg"))
    name = upload(client, sid, token, "buona", good_photo()).json()["frame"]["filename"]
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


def test_frame_limit_counts_only_usable_frames(client):
    """Il limite protegge gli scatti buoni: quelli rifiutati liberano il posto,
    altrimenti si esaurisce il budget con foto che non servono a nulla."""
    sid, token, _ = new_session(client)
    scan_api.STORE.limits.max_frames = 2
    # uno scarto viene cancellato subito: non deve togliere posto alle foto buone
    noise = upload(client, sid, token, "rumore")
    assert noise.status_code == 200 and noise.json()["accepted"] is False
    for i in range(2):
        assert upload(client, sid, token, f"f{i}", good_photo(i * 3)).status_code == 200
        client.patch(f"/api/scan/sessions/{sid}/frames/f{i}", json={"state": "accepted"},
                     headers={"X-Scan-Token": token})
    r = upload(client, sid, token, "f2", good_photo(6))
    assert r.status_code == 409 and r.json()["code"] == "too_many_frames"


def test_path_traversal_blocked(client):
    sid, token, _ = new_session(client)
    r = client.get(f"/api/scan/sessions/{sid}/frames/..%2F..%2Fsession.json",
                   headers={"X-Scan-Token": token})
    assert r.status_code == 404


def test_patch_excludes_frame(client):
    sid, token, _ = new_session(client)
    upload(client, sid, token, "f0", good_photo())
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


def test_qr_travels_in_the_create_response_not_as_a_public_url(client):
    """Un <img src> non può mandare l'header di autenticazione, e un endpoint QR
    pubblico esporrebbe il token a chiunque conosca l'id della sessione.

    Il contenuto si verifica ricodificando lo stesso indirizzo e confrontando le
    matrici: segno è deterministico, mentre decodificare l'immagine con OpenCV dava
    un test che passava o falliva a caso.
    """
    import base64
    import segno
    _, _, body = new_session(client)
    assert body["qr_svg"].startswith("data:image/svg+xml;base64,")
    svg = base64.b64decode(body["qr_svg"].split(",", 1)[1]).decode()
    assert svg.lstrip().startswith("<?xml") and "<svg" in svg

    expected = segno.make(body["mobile_url"], error="m")
    buf = io.BytesIO()
    expected.save(buf, kind="svg", scale=6, border=2, dark="#172126", light="#ffffff")
    assert svg == buf.getvalue().decode(), "il QR non codifica l'indirizzo della pagina mobile"
    assert body["token"] in body["mobile_url"].split("#", 1)[1], \
        "il token deve stare nel fragment"


def test_qr_points_at_an_address_the_phone_can_reach(client, monkeypatch):
    """Col server aperto su localhost il QR conterrebbe «localhost», e il telefono
    proverebbe a collegarsi a sé stesso: va sostituito l'indirizzo sulla LAN."""
    monkeypatch.setattr(scan_api, "local_network_address", lambda: "192.168.1.50")
    monkeypatch.setattr(scan_api, "accepts_connections", lambda *a, **k: True)
    body = client.post("/api/scan/sessions", json={},
                       headers={"host": "localhost:8000"}).json()
    assert body["mobile_url"].startswith("http://192.168.1.50")
    assert "localhost" not in body["mobile_url"] and "127.0.0.1" not in body["mobile_url"]
    assert body["lan_unreachable"] is False


def test_missing_lan_address_is_reported_not_hidden(client, monkeypatch):
    monkeypatch.setattr(scan_api, "local_network_address", lambda: None)
    body = client.post("/api/scan/sessions", json={},
                       headers={"host": "localhost:8000"}).json()
    assert body["lan_unreachable"] is True, \
        "senza rete il QR non può funzionare: va detto invece di mostrarne uno inutile"


def test_server_bound_only_to_localhost_is_reported(client, monkeypatch):
    """Il caso che manda il telefono su «impossibile connettersi»: l'indirizzo di
    rete esiste, ma uvicorn ascolta solo su 127.0.0.1."""
    monkeypatch.setattr(scan_api, "local_network_address", lambda: "192.168.1.50")
    monkeypatch.setattr(scan_api, "accepts_connections", lambda *a, **k: False)
    body = client.post("/api/scan/sessions", json={},
                       headers={"host": "localhost:8000"}).json()
    assert body["lan_unreachable"] is True


def test_public_hostname_is_left_alone(client, monkeypatch):
    """Sul VPS l'indirizzo è già raggiungibile: non va toccato."""
    monkeypatch.setattr(scan_api, "local_network_address", lambda: "192.168.1.50")
    r = client.post("/api/scan/sessions", json={},
                    headers={"host": "gridfinity.example.net"})
    assert "gridfinity.example.net" in r.json()["mobile_url"]


def test_scan_mat_pdf_is_served(client):
    r = client.get("/api/scan/mat.pdf")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:5] == b"%PDF-", "il tappetino servito non è un PDF valido"


def test_unknown_session_is_404_not_500(client):
    r = client.get("/api/scan/sessions/" + "0" * 32, headers={"X-Scan-Token": "x"})
    assert r.status_code == 404 and r.json()["code"] == "session_not_found"
    bad = client.get("/api/scan/sessions/non-un-id", headers={"X-Scan-Token": "x"})
    assert bad.status_code == 404


def test_huge_phone_photo_is_resized_not_rejected(client):
    """Un iPhone recente scatta a 48 megapixel: rifiutare significava rifiutare ogni
    foto. Il server ridimensiona e conserva la focale letta prima della ricodifica."""
    sid, token, _ = new_session(client)
    # sfumatura con un po' di grana: comprime come una foto vera (~5 MB a 48 Mpx),
    # non come rumore puro che è il caso peggiore irrealistico
    rng = np.random.default_rng(3)
    gradient = np.linspace(0, 255, 8000, dtype=np.float32)[None, :, None]
    arr = np.repeat(np.repeat(gradient, 6000, axis=0), 3, axis=2)
    arr = np.clip(arr + rng.normal(0, 6, arr.shape), 0, 255).astype(np.uint8)
    big = Image.fromarray(arr)
    exif = Image.Exif(); exif.get_ifd(0x8769)[41989] = 26
    buf = io.BytesIO(); big.save(buf, "JPEG", quality=80, exif=exif)
    assert big.size[0] * big.size[1] > 45_000_000

    r = upload(client, sid, token, "enorme", buf.getvalue())
    assert r.status_code == 200, r.text
    frame = r.json()["frame"]
    limit = scan_api.STORE.limits.store_long_side_px
    assert max(frame["quality"]["width"], frame["quality"]["height"]) == limit
    assert frame["focal_35mm"] == 26.0, "la focale EXIF va letta prima di ridurre"
    from backend.app.scan_sessions import normalise_image
    stored, _, _, _ = normalise_image(buf.getvalue(), scan_api.STORE.limits)
    assert len(stored) < 2 * 1024 * 1024, "lo scatto salvato è ancora enorme"


def test_focal_can_arrive_in_the_metadata(client):
    """Il client riduce la foto nel browser, e il canvas cancella l'EXIF: la focale
    viene quindi dichiarata a parte nei metadati."""
    sid, token, _ = new_session(client)
    r = client.post(f"/api/scan/sessions/{sid}/frames", headers={"X-Scan-Token": token},
                    files={"image": ("x.jpg", photo(), "image/jpeg")},
                    data={"meta": json.dumps({"frame_id": "m", "focal_35mm": 28})})
    assert r.json()["frame"]["focal_35mm"] == 28.0
    r2 = client.post(f"/api/scan/sessions/{sid}/frames", headers={"X-Scan-Token": token},
                     files={"image": ("y.jpg", photo(), "image/jpeg")},
                     data={"meta": json.dumps({"frame_id": "assurda", "focal_35mm": 9999})})
    assert r2.json()["frame"]["focal_35mm"] is None, "valori assurdi vanno ignorati"


def test_stale_session_cannot_overwrite_a_concurrent_change(client):
    sid, token, _ = new_session(client)
    stale = scan_api.STORE.authorize(sid, token)
    scan_api.STORE.mutate(sid, lambda current: setattr(current, "note", "dal desktop"))
    latest, _ = scan_api.STORE.add_frame(stale, "telefono", photo())
    assert latest.note == "dal desktop"
    persisted = scan_api.STORE.authorize(sid, token)
    assert persisted.note == "dal desktop" and len(persisted.frames) == 1


def test_consensus_controls_allowed_outlier_views():
    assert scan_api.allowed_outlier_views(1.0, 10) == 0
    assert scan_api.allowed_outlier_views(0.9, 10) == 1
    assert scan_api.allowed_outlier_views(0.9, 8) == 0
    assert scan_api.allowed_outlier_views(0.9, 2) == 0
    assert scan_api.allowed_outlier_views(0.5, 10) == 5


def test_unusable_frames_free_their_slot(client):
    """Uno scatto rifiutato non serve alla ricostruzione e non deve consumare il
    budget: altrimenti si arriva al limite con metà posti sprecati e non si può più
    fotografare proprio quando mancano le viste utili."""
    sid, token, _ = new_session(client)
    scan_api.STORE.limits.max_frames = 3
    for i in range(3):
        assert upload(client, sid, token, f"f{i}", good_photo(i * 3)).status_code == 200
        client.patch(f"/api/scan/sessions/{sid}/frames/f{i}", json={"state": "accepted"},
                     headers={"X-Scan-Token": token})

    # con tutti gli scatti validi il limite vale davvero
    full = upload(client, sid, token, "uno-di-troppo", good_photo(9))
    assert full.status_code == 409 and full.json()["code"] == "too_many_frames"

    # marcandone uno come inservibile, il posto si libera al prossimo scatto
    client.patch(f"/api/scan/sessions/{sid}/frames/f1", json={"state": "excluded"},
                 headers={"X-Scan-Token": token})
    again = upload(client, sid, token, "nuovo", good_photo(9))
    assert again.status_code == 200, again.text

    frames = client.get(f"/api/scan/sessions/{sid}/frames",
                        headers={"X-Scan-Token": token}).json()["frames"]
    assert len(frames) == 3
    assert {f["frame_id"] for f in frames} == {"f0", "f2", "nuovo"}, \
        "doveva sparire solo lo scatto marcato inservibile"
    names = [f["filename"] for f in frames]
    assert len(set(names)) == 3, f"nomi file riusati e quindi sovrascritti: {names}"
    for name in names:
        assert (scan_api.STORE.frames_dir(sid) / name).exists()
    assert "frame_001.jpg" not in names, "nome riusato: la miniatura in cache sarebbe sbagliata"
    on_disk = {p.name for p in scan_api.STORE.frames_dir(sid).glob("*.jpg")}
    assert on_disk == set(names), f"file orfani rimasti su disco: {on_disk - set(names)}"
