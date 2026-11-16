"""Regressioni dei difetti trovati nella verifica completa del 16/11/2026."""
import io, json
import cv2, numpy as np, pytest
from PIL import Image
from fastapi.testclient import TestClient
from backend.app import main, scan_api
from backend.app.main import app
from backend.app.geometry import GridTooSmall, build_mesh
from backend.app.image_pipeline import analyze_bytes
from backend.app.models import AnalyzeOptions, BinParams
from backend.app.scan_models import ScanLimits
from backend.app.scan_sessions import ScanError, ScanStore
from tests.test_geometry import OUTLINE, material_at
from tests.test_pipeline import synthetic
from tests.test_scan_end_to_end import photo as scan_photo, send

SQUARE = [[-18, -18], [18, -18], [18, 18], [-18, 18]]


def test_top_opening_counts_in_the_minimum_grid():
    with pytest.raises(GridTooSmall):
        build_mesh(SQUARE, BinParams(grid_x=1, grid_y=1, top_extra_mm=5, magnets=False))
    m, _ = build_mesh(SQUARE, BinParams(grid_x=2, grid_y=2, height_z=4, top_extra_mm=5, magnets=False))
    assert round(m.extents[2], 2) == 28.0, "le pareti devono arrivare in cima"


def test_rim_chamfer_never_opens_the_wall():
    m, stats = build_mesh(SQUARE, BinParams(grid_x=1, grid_y=1, height_z=4, rim_chamfer_mm=4, magnets=False))
    assert round(m.extents[2], 2) == 28.0
    assert material_at(m, 20.4, 0, 27.5), "parete esterna in cima"
    assert stats["warnings"], "la riduzione dello smusso va dichiarata"


def test_screw_holes_leave_the_pocket_floor_closed():
    m, _ = build_mesh(OUTLINE, BinParams(grid_x=3, grid_y=2, height_z=4, magnets=False, screws=True))
    assert not material_at(m, 13, 8, 3)       # foro vite presente
    assert material_at(m, 13, 8, 5.5)         # ma non sbuca nella tasca


def test_through_hole_under_each_cavity():
    m, _ = build_mesh([[-15, -15], [15, -15], [15, 15], [-15, 15]],
                      BinParams(grid_x=2, grid_y=1, height_z=4, cavity_count=2, cavity_layout="row",
                                through_hole_mm=10, magnets=False))
    assert not material_at(m, -17.5, 0, 5.5) and not material_at(m, 17.5, 0, 5.5)
    assert material_at(m, 0, 0, 5.5), "niente foro sotto il divisorio"


def test_lite_base_hollows_the_feet_from_below():
    m, stats = build_mesh(OUTLINE, BinParams(grid_x=3, grid_y=2, height_z=4, lite_base=True))
    full, _ = build_mesh(OUTLINE, BinParams(grid_x=3, grid_y=2, height_z=4, magnets=False))
    assert m.is_watertight and stats["magnet_holes"] == 0 and stats["warnings"]
    assert not material_at(m, 42, 21, .5) and material_at(m, 42, 21, 5.4)
    assert m.volume < full.volume - 20000, "col pavimento minimo deve comunque togliere materiale"


def test_degenerate_outlines_are_422_not_500():
    c = TestClient(app, raise_server_exceptions=False)
    for outline in ([], [[0, 0], [10, 0], [20, 0]]):
        r = c.post("/api/generate", json={"outline_mm": outline, "params": {}})
        assert r.status_code == 422, r.text


def test_brush_erasing_everything_is_refused_and_state_kept():
    c = TestClient(app, raise_server_exceptions=False)
    data, corners = synthetic(False)
    aid = c.post("/api/analyze", files={"image": ("a.png", data, "image/png")},
                 data={"options": json.dumps({"corners": corners})}).json()["analysis_id"]
    erase = [{"x_mm": x, "y_mm": y, "radius_mm": 30, "mode": "erase"}
             for x in range(0, 211, 20) for y in range(0, 298, 20)]
    r = c.post("/api/mask/refine", json={"analysis_id": aid, "edits": erase})
    assert r.status_code == 422 and r.json()["code"] == "mask_empty"
    ok = c.post("/api/mask/refine", json={"analysis_id": aid, "edits": [], "shape_mode": "min-rect"})
    assert ok.status_code == 200 and ok.json()["area_mm2"] > 3000


def test_brush_edits_survive_reanalysis():
    data, corners = synthetic(False)
    plain = analyze_bytes(data, AnalyzeOptions(corners=corners, parallax_enabled=False))
    edited = analyze_bytes(data, AnalyzeOptions(corners=corners, parallax_enabled=False, mask_edits=[
        {"x_mm": 105, "y_mm": 148, "radius_mm": 30, "mode": "erase"}]))
    assert edited["area_mm2"] < plain["area_mm2"] - 1000


def test_exif_distance_does_not_depend_on_orientation():
    png, corners = synthetic(False)
    img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)

    def jpeg(a):
        ex = Image.Exif(); ex.get_ifd(0x8769)[41989] = 26
        buf = io.BytesIO(); Image.fromarray(a[:, :, ::-1]).save(buf, "JPEG", quality=92, exif=ex)
        return buf.getvalue()
    h = img.shape[0]
    a = analyze_bytes(jpeg(img), AnalyzeOptions(corners=corners, object_height_mm=30))
    b = analyze_bytes(jpeg(cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)),
                      AnalyzeOptions(corners=[[h - 1 - y, x] for x, y in corners], object_height_mm=30))
    assert abs(a["distance_mm"] - b["distance_mm"]) < 3, (a["distance_mm"], b["distance_mm"])


def test_tests_never_touch_the_project_jobs_folder():
    assert main.JOBS != main.ROOT / "jobs"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(scan_api, "STORE", ScanStore(tmp_path / "scans"))
    with TestClient(app, raise_server_exceptions=False) as ready:
        yield ready


def new_session(c):
    body = c.post("/api/scan/sessions", json={}).json()
    return body["session"]["id"], body["token"]


def test_resending_a_frame_is_not_a_duplicate_of_itself(client):
    sid, token = new_session(client)
    shot = scan_photo(40.0, 0)
    first = send(client, sid, token, "a", shot).json()
    again = send(client, sid, token, "a", shot).json()
    assert first["accepted"] and again["accepted"] and again["warnings"] == []


def test_interrupted_reconstruction_is_released_at_startup(client):
    sid, token = new_session(client)

    def running(current):
        current.reconstruction = current.reconstruction.model_copy(update={"status": "running"})
    scan_api.STORE.mutate(sid, running)
    scan_api.STORE.recover_interrupted()
    state = client.get(f"/api/scan/sessions/{sid}", headers={"X-Scan-Token": token}).json()
    assert state["reconstruction"]["status"] == "failed"
    assert state["reconstruction"]["error"]["code"] == "interrupted"


def test_thumbnails_are_small(client):
    sid, token = new_session(client)
    frame = send(client, sid, token, "a", scan_photo(40.0, 0)).json()["frame"]
    r = client.get(f"/api/scan/sessions/{sid}/frames/{frame['filename']}?thumb=200",
                   headers={"X-Scan-Token": token})
    assert r.status_code == 200 and max(Image.open(io.BytesIO(r.content)).size) <= 200


def test_open_sessions_are_capped(tmp_path):
    store = ScanStore(tmp_path / "s", ScanLimits(max_active_sessions=2))
    store.create(); store.create()
    with pytest.raises(ScanError) as exc:
        store.create()
    assert exc.value.status == 429


def test_uneven_light_and_soft_shadow_do_not_swallow_the_object():
    """Riproduce la prima foto reale (oggetto scuro 106 × 68 su A4): luce che cala
    verso un lato e ombra morbida attorno. Prima ne usciva un puntino da 2 mm,
    poi, tolta la luce irregolare, un 132 × 81 che comprendeva l'ombra."""
    sheet_h, sheet_w = 1050, 1485                          # A4 orizzontale a 5 px/mm
    paper = 165 + 50 * np.linspace(0, 1, sheet_w)[None, :] * np.ones((sheet_h, 1))
    obj = np.zeros((sheet_h, sheet_w), np.uint8)
    cv2.rectangle(obj, (300, 250), (829, 589), 255, -1)    # 106 × 68 mm
    halo = cv2.GaussianBlur(obj.astype(np.float32), (0, 0), 25) / 255
    lightness = paper * (1 - .35 * halo)
    lightness[obj > 0] = 25
    sheet = np.repeat(lightness[:, :, None], 3, axis=2).clip(0, 255).astype(np.uint8)
    canvas = np.full((sheet_h + 300, sheet_w + 300, 3), 120, np.uint8)
    canvas[150:150 + sheet_h, 150:150 + sheet_w] = sheet
    corners = [[150, 150], [149 + sheet_w, 150], [149 + sheet_w, 149 + sheet_h], [150, 149 + sheet_h]]
    ok, buf = cv2.imencode(".png", canvas)
    r = analyze_bytes(buf.tobytes(), AnalyzeOptions(corners=corners, parallax_enabled=False))
    w, d = sorted(r["bbox_mm"], reverse=True)
    assert abs(w - 106) < 1.5 and abs(d - 68) < 1.5, r["bbox_mm"]


def test_parallax_is_corrected_around_the_camera_not_the_object():
    """La faccia superiore si ingrandisce attorno al punto sotto l'obiettivo: il
    lato rivolto verso quel punto è già vero e non va stretto. Rimpicciolire
    attorno al baricentro dava una tasca più piccola dell'oggetto."""
    from shapely import affinity
    from shapely.geometry import box
    from backend.app.image_pipeline import correct_parallax
    footprint = box(10, 10, 110, 70)                       # 100 × 60 mm
    nadir, k = (110, 40), 450 / (450 - 20)                 # fotocamera sopra il lato destro
    seen = footprint.union(affinity.scale(footprint, k, k, origin=nadir))
    recovered = correct_parallax(seen, (1 / k, nadir))
    x0, y0, x1, y1 = recovered.bounds
    assert abs((x1 - x0) - 100) < .2 and abs((y1 - y0) - 60) < .2, recovered.bounds


def test_same_photo_same_measures():
    data, corners = synthetic(True)
    runs = {tuple(analyze_bytes(data, AnalyzeOptions(corners=corners))["bbox_mm"]) for _ in range(3)}
    assert len(runs) == 1, runs
