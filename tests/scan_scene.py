"""Scena sintetica riproducibile: tappetino ArUco visto da pose note.

Serve ai test di pose (M2) e al visual hull (M6): niente foto reali, così le
asserzioni sono esatte e la suite gira ovunque.
"""
import math
import cv2
import numpy as np
from backend.app.camera_pose import load_mat_spec, mat_object_points

IMAGE_W, IMAGE_H = 1600, 1200
MAT_PX_PER_MM = 6.0            # risoluzione del "foglio stampato" da riproiettare


def intrinsics(width=IMAGE_W, height=IMAGE_H, hfov_deg=62.0):
    f = (width / 2) / math.tan(math.radians(hfov_deg) / 2)
    return np.array([[f, 0, width / 2.0], [0, f, height / 2.0], [0, 0, 1]], np.float64)


def look_at(eye_mm, target=(0.0, 0.0, 0.0)):
    """rvec/tvec di una camera in eye_mm che guarda target. Convenzione OpenCV:
    X a destra, Y in basso, Z in avanti nel riferimento camera."""
    eye = np.asarray(eye_mm, np.float64)
    forward = np.asarray(target, np.float64) - eye
    forward /= np.linalg.norm(forward)
    world_up = np.array([0.0, 0.0, 1.0])
    if abs(float(forward @ world_up)) > 0.999:
        world_up = np.array([0.0, 1.0, 0.0])
    right = np.cross(forward, world_up); right /= np.linalg.norm(right)
    down = np.cross(forward, right)
    R = np.vstack([right, down, forward])          # righe = assi camera in coordinate mondo
    rvec, _ = cv2.Rodrigues(R)
    tvec = -R @ eye
    return rvec.ravel(), tvec.ravel()


def orbit_poses(count=12, radius_mm=340.0, elevation_deg=38.0, start_deg=0.0):
    """Orbita regolare attorno al centro del tappetino."""
    poses = []
    for i in range(count):
        a = math.radians(start_deg + 360.0 * i / count)
        e = math.radians(elevation_deg)
        eye = (radius_mm * math.cos(e) * math.cos(a),
               radius_mm * math.cos(e) * math.sin(a),
               radius_mm * math.sin(e))
        poses.append((look_at(eye), (math.degrees(a) % 360.0, elevation_deg)))
    return poses


def mat_texture(spec, px_per_mm=MAT_PX_PER_MM):
    """Il tappetino come immagine: bianco con i marker neri alle coordinate del JSON."""
    w_mm, h_mm = spec["page_mm"]
    w, h = int(w_mm * px_per_mm), int(h_mm * px_per_mm)
    img = np.full((h, w), 246, np.uint8)   # carta reale, non bianco puro a 255
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, spec["dictionary"]))
    for m in spec["markers"]:
        size_px = int(round(m["size_mm"] * px_per_mm))
        marker = cv2.aruco.generateImageMarker(dictionary, m["id"], size_px, borderBits=1)
        cx, cy = m["center_mm"]
        c0 = int(round((cx + w_mm / 2) * px_per_mm - size_px / 2))
        r0 = int(round((h_mm / 2 - cy) * px_per_mm - size_px / 2))
        img[r0:r0 + size_px, c0:c0 + size_px] = marker
    return img


def render_mat(spec, rvec, tvec, K, size=(IMAGE_W, IMAGE_H), px_per_mm=MAT_PX_PER_MM):
    """Vista prospettica del tappetino: omografia dal piano Z=0 al piano immagine."""
    w_mm, h_mm = spec["page_mm"]
    texture = mat_texture(spec, px_per_mm)
    src = np.array([[0, 0], [texture.shape[1] - 1, 0],
                    [texture.shape[1] - 1, texture.shape[0] - 1], [0, texture.shape[0] - 1]],
                   np.float32)
    corners_mm = np.array([[-w_mm / 2, h_mm / 2, 0], [w_mm / 2, h_mm / 2, 0],
                           [w_mm / 2, -h_mm / 2, 0], [-w_mm / 2, -h_mm / 2, 0]], np.float64)
    dst, _ = cv2.projectPoints(corners_mm, np.asarray(rvec, np.float64),
                               np.asarray(tvec, np.float64), K, np.zeros(5))
    H = cv2.getPerspectiveTransform(src, dst.reshape(4, 2).astype(np.float32))
    return cv2.warpPerspective(texture, H, size, borderValue=90)     # fondo grigio "stanza"


def render_silhouette(mesh_points, faces, rvec, tvec, K, size=(IMAGE_W, IMAGE_H)):
    """Silhouette binaria di un solido: proietta i triangoli e li riempie.
    Matematica pura, nessun renderer: il risultato è esatto e deterministico.

    Un triangolo per volta: `fillPoly` su più poligoni insieme applica la regola
    pari-dispari, e le facce davanti e dietro si cancellerebbero a vicenda.
    """
    pts = project_points(mesh_points, rvec, tvec, K)
    mask = np.zeros((size[1], size[0]), np.uint8)
    for tri in pts[faces].astype(np.int32):
        cv2.fillConvexPoly(mask, tri, 255)
    return mask


def project_points(points_mm, rvec, tvec, K):
    out, _ = cv2.projectPoints(np.asarray(points_mm, np.float64).reshape(-1, 1, 3),
                               np.asarray(rvec, np.float64), np.asarray(tvec, np.float64),
                               K, np.zeros(5))
    return out.reshape(-1, 2)


def box_mesh(w, d, h, centre=(0.0, 0.0)):
    """Parallelepipedo appoggiato sul piano (base a Z=0), come un oggetto reale."""
    cx, cy = centre
    x0, x1 = cx - w / 2, cx + w / 2
    y0, y1 = cy - d / 2, cy + d / 2
    v = np.array([[x0, y0, 0], [x1, y0, 0], [x1, y1, 0], [x0, y1, 0],
                  [x0, y0, h], [x1, y0, h], [x1, y1, h], [x0, y1, h]], np.float64)
    f = np.array([[0, 1, 2], [0, 2, 3], [4, 6, 5], [4, 7, 6], [0, 4, 5], [0, 5, 1],
                  [1, 5, 6], [1, 6, 2], [2, 6, 7], [2, 7, 3], [3, 7, 4], [3, 4, 0]], np.int32)
    return v, f


def l_shape_mesh(long_mm=80.0, short_mm=40.0, thick_mm=24.0, height_mm=26.0):
    """Forma a L asimmetrica: rivela qualunque specchiatura della ricostruzione."""
    poly = np.array([[0, 0], [long_mm, 0], [long_mm, thick_mm],
                     [thick_mm, thick_mm], [thick_mm, short_mm], [0, short_mm]], np.float64)
    poly -= poly.mean(axis=0)
    bottom = np.hstack([poly, np.zeros((len(poly), 1))])
    top = np.hstack([poly, np.full((len(poly), 1), height_mm)])
    v = np.vstack([bottom, top])
    n = len(poly)
    f = []
    for i in range(n):
        j = (i + 1) % n
        f += [[i, j, n + j], [i, n + j, n + i]]
    for i in range(1, n - 1):
        f += [[0, i + 1, i], [n, n + i, n + i + 1]]
    return v, np.array(f, np.int32)


def cylinder_mesh(radius=25.0, height=40.0, sections=48):
    a = np.linspace(0, 2 * math.pi, sections, endpoint=False)
    ring = np.stack([radius * np.cos(a), radius * np.sin(a)], axis=1)
    v = np.vstack([np.hstack([ring, np.zeros((sections, 1))]),
                   np.hstack([ring, np.full((sections, 1), height)])])
    f = []
    for i in range(sections):
        j = (i + 1) % sections
        f += [[i, j, sections + j], [i, sections + j, sections + i]]
    for i in range(1, sections - 1):
        f += [[0, i + 1, i], [sections, sections + i, sections + i + 1]]
    return v, np.array(f, np.int32)


def scene_frames(solid=None, count=12, elevation_deg=38.0, radius_mm=340.0, spec=None,
                 size=(IMAGE_W, IMAGE_H)):
    """Sequenza completa: per ogni posa, immagine del tappetino + silhouette del solido."""
    spec = spec or load_mat_spec()
    K = intrinsics(*size)
    frames = []
    for (rvec, tvec), (az, el) in orbit_poses(count, radius_mm, elevation_deg):
        image = render_mat(spec, rvec, tvec, K, size)
        silhouette = None
        if solid is not None:
            v, f = solid
            silhouette = render_silhouette(v, f, rvec, tvec, K, size)
            image = np.where(silhouette > 0, 40, image).astype(np.uint8)   # oggetto scuro
        frames.append({"image": image, "silhouette": silhouette, "rvec": rvec, "tvec": tvec,
                       "azimuth_deg": az, "elevation_deg": el, "K": K})
    return spec, K, frames
