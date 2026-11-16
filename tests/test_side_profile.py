"""Foto di profilo e fondo a due livelli."""
import cv2, numpy as np, pytest
from fastapi.testclient import TestClient
from backend.app.geometry import build_mesh
from backend.app.main import app
from backend.app.models import BinParams
from backend.app.side_profile import analyse_side, raised_zones
from tests.test_geometry import material_at

PX = 6.0                                   # pixel per mm nella foto sintetica
RECT = [[-60, -15], [60, -15], [60, 15], [-60, 15]]     # sagoma dall'alto 120 × 30


def pliers_side(tilt_deg=0.0):
    """Di lato: testa spessa 20 mm sui primi 40 mm, poi manici spessi 8 mm e
    sollevati di 6 dal tavolo, come una pinza appoggiata."""
    h, w = 420, 900
    img = np.full((h, w, 3), 236, np.uint8)
    img = (img * np.linspace(.9, 1.0, w)[None, :, None]).astype(np.uint8)   # luce non uniforme
    base, x0 = 330, 90
    head = np.array([[x0, base], [x0 + 40 * PX, base], [x0 + 40 * PX, base - 20 * PX], [x0, base - 20 * PX]])
    bar = np.array([[x0 + 40 * PX, base - 6 * PX], [x0 + 120 * PX, base - 6 * PX],
                    [x0 + 120 * PX, base - 14 * PX], [x0 + 40 * PX, base - 14 * PX]])
    for shape in (head, bar):
        cv2.fillConvexPoly(img, shape.astype(np.int32), (40, 45, 70))
    if tilt_deg:
        M = cv2.getRotationMatrix2D((w / 2, h / 2), tilt_deg, 1.0)
        img = cv2.warpAffine(img, M, (w, h), borderValue=(236, 236, 236))
    return img


@pytest.mark.parametrize("tilt", [0.0, 3.0])
def test_side_photo_gives_thickness_and_lifted_part(tilt):
    r = analyse_side(pliers_side(tilt), 120.0)
    assert abs(r["max_thickness_mm"] - 20) <= 1.0, r["max_thickness_mm"]
    # sollevati di 6: il rialzo resta mezzo millimetro sotto, non 12 (= 20 - 8)
    assert 5.0 <= r["raised_floor_mm"] <= 6.0, r["raised_floor_mm"]
    (a, b), = r["raised_ranges_mm"]
    assert 40 <= a <= 45 and b >= 117, r["raised_ranges_mm"]


def test_flat_bottom_object_gets_no_raise():
    """Un mouse: fondo piatto, cupola sopra. Spessore variabile, ma il fondo della
    tasca deve restare piatto."""
    img = np.full((420, 900, 3), 236, np.uint8)
    pts = [(90 + i, 330 - int(20 * PX * np.sin(np.pi * i / 720) ** .5)) for i in range(0, 721, 8)]
    cv2.fillPoly(img, [np.array([(90, 330)] + pts + [(810, 330)], np.int32)], (40, 45, 70))
    r = analyse_side(img, 120.0)
    assert r["raised_floor_mm"] == 0 and r["raised_ranges_mm"] == []


def test_zones_follow_the_length_and_can_be_flipped():
    from shapely.geometry import Polygon
    area = lambda zs: sum(Polygon(z).area for z in zs)
    xs = lambda zs: (min(p[0] for z in zs for p in z), max(p[0] for z in zs for p in z))
    zones = raised_zones(RECT, [[42, 120]])
    assert xs(zones) == pytest.approx((-18, 60), abs=.1) and area(zones) == pytest.approx(78 * 30, rel=.01)
    assert xs(raised_zones(RECT, [[42, 120]], flip=True)) == pytest.approx((-60, 18), abs=.1)


def test_generator_raises_the_floor_only_under_the_lifted_part():
    zones = raised_zones(RECT, [[42, 120]])
    mesh, stats = build_mesh(RECT, BinParams(grid_x=4, grid_y=2, height_z=5, magnets=False,
                                             raised_floor_mm=5.5), zones)
    assert mesh.is_watertight and stats["raised_floor_mm"] == 5.5
    assert material_at(mesh, 30, 0, 5.95 + 3)          # sotto i manici: rialzo
    assert not material_at(mesh, -45, 0, 5.95 + 3)     # sotto la testa: tasca piena


def test_profile_endpoint_end_to_end():
    ok, buf = cv2.imencode(".png", pliers_side())
    import json
    c = TestClient(app)
    r = c.post("/api/profile", files={"image": ("lato.png", buf.tobytes(), "image/png")},
               data={"options": json.dumps({"outline_mm": RECT})})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["raised_zones_mm"] and body["preview_png_b64"]
    g = c.post("/api/generate", json={"outline_mm": RECT, "raised_zones_mm": body["raised_zones_mm"],
                                      "params": {"grid_x": 4, "grid_y": 2, "height_z": 5,
                                                 "raised_floor_mm": body["raised_floor_mm"]}})
    assert g.status_code == 200, g.text
    blank = np.full((420, 900, 3), 236, np.uint8)
    ok, buf = cv2.imencode(".png", blank)
    miss = c.post("/api/profile", files={"image": ("vuota.png", buf.tobytes(), "image/png")},
                  data={"options": json.dumps({"outline_mm": RECT})})
    assert miss.status_code == 422 and miss.json()["code"] == "object_not_found"


def test_raised_floor_from_the_interface_closes():
    """Dati reali dell'interfaccia: zona e tasca con bordi curvi quasi coincidenti
    davano un modello non chiuso (422)."""
    outline = [[163.382, -163.201], [163.48, -133.995], [46.434, -134.094], [46.336, -163.299]]
    zones = [[[88.046, -163.264], [88.022, -134.059], [163.48, -133.995], [163.382, -163.201]]]
    mesh, _ = build_mesh(outline, BinParams(grid_x=3, grid_y=2, height_z=4, raised_floor_mm=5), zones)
    assert mesh.is_watertight
