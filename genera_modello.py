"""Gridfinity 3x2x4 bin for Ricoh GR III, camera lying on its back, lens up."""
import math, os, zipfile
import numpy as np
import trimesh
from trimesh.creation import extrude_polygon, cylinder
from shapely.geometry import Polygon

# ---------------- parameters ----------------
PITCH = 42.0
GX, GY, GZ = 3, 2, 4           # grid units
CLEAR = 0.25                   # per-side clearance vs grid
OUT_W = GX * PITCH - 2 * CLEAR  # 125.5
OUT_D = GY * PITCH - 2 * CLEAR  # 83.5
H = GZ * 7.0                   # 28.0 total height
R_OUT = 4.0

# camera (Ricoh GR III / GR IIIx body, excl. protrusions)
CAM_W, CAM_D, CAM_H = 109.4, 61.9, 33.2
FIT = 1.2                      # total clearance added on each axis (0.6 mm per side)
POCKET_W = CAM_W + FIT
POCKET_D = CAM_D + FIT
POCKET_R = 3.0

FLOOR_Z = 6.0                  # recessed floor of pocket
PAD_Z = 10.0                   # top of corner rest pads -> 4 mm recess under the back
PAD = 12.0                     # pad size
CHAMF = 1.2                    # rim chamfer for insertion

MAG_D, MAG_H, MAG_OFF = 6.5, 2.4, 13.0

SEG = 32


def rrect(w, h, r, n=SEG):
    a, b = w / 2 - r, h / 2 - r
    pts = []
    for cx, cy, a0 in ((a, -b, -90), (a, b, 0), (-a, b, 90), (-a, -b, 180)):
        for i in range(n + 1):
            t = math.radians(a0 + 90.0 * i / n)
            pts.append((cx + r * math.cos(t), cy + r * math.sin(t)))
    return pts


def loft(levels, off=(0.0, 0.0)):
    """levels: [(z, w, h, r), ...] bottom->top, convex profiles -> watertight mesh."""
    rings = [np.array([(x + off[0], y + off[1], z) for x, y in rrect(w, h, r)])
             for z, w, h, r in levels]
    n = len(rings[0])
    verts = np.vstack(rings)
    faces = []
    for k in range(len(rings) - 1):
        b, t = k * n, (k + 1) * n
        for i in range(n):
            j = (i + 1) % n
            faces += [[b + i, b + j, t + j], [b + i, t + j, t + i]]
    # caps (convex -> fan)
    top = (len(rings) - 1) * n
    for i in range(1, n - 1):
        faces.append([0, i + 1, i])            # bottom, normal -Z
        faces.append([top, top + i, top + i + 1])
    return trimesh.Trimesh(verts, np.array(faces), process=True)


def rrect_prism(w, h, r, z0, z1, off=(0.0, 0.0)):
    m = extrude_polygon(Polygon(rrect(w, h, r)), z1 - z0)
    m.apply_translation((off[0], off[1], z0))
    return m


def cyl(radius, z0, z1, x=0.0, y=0.0):
    """Vertical cylinder, axis at (x, y), from z0 to z1."""
    m = cylinder(radius=radius, height=z1 - z0, sections=96)
    m.apply_translation((x, y, (z0 + z1) / 2))
    return m


def cyl_axis(radius, axis, center, length=300.0):
    """Cylinder with axis along 'x' or 'y', through point center=(cx, cy, cz)."""
    m = cylinder(radius=radius, height=length, sections=192)
    rot = (0, 1, 0) if axis == 'x' else (1, 0, 0)
    m.apply_transform(trimesh.transformations.rotation_matrix(math.pi / 2, rot))
    m.apply_translation(center)
    return m


def U(a, b):
    return trimesh.boolean.union([a, b], engine='manifold')


def D(a, b):
    return trimesh.boolean.difference([a, b], engine='manifold')


# ---------------- gridfinity base (6 feet) ----------------
FOOT = PITCH - 2 * CLEAR       # 41.5
profile = [(0.0, FOOT - 5.9, FOOT - 5.9, R_OUT - 2.95),
           (0.8, FOOT - 4.3, FOOT - 4.3, R_OUT - 2.15),
           (2.6, FOOT - 4.3, FOOT - 4.3, R_OUT - 2.15),
           (4.75, FOOT, FOOT, R_OUT)]

centers = [((ix - (GX - 1) / 2) * PITCH, (iy - (GY - 1) / 2) * PITCH)
           for ix in range(GX) for iy in range(GY)]


def build(gz, sc_long, sc_short, pad_z=PAD_Z):
    """gz: height in 7 mm units. sc_*: (radius, axis_z) of the finger scallops."""
    h = gz * 7.0
    feet = [loft(profile, off=c) for c in centers]
    solid = trimesh.boolean.union(feet + [rrect_prism(OUT_W, OUT_D, R_OUT, 4.75, h)],
                                  engine='manifold')
    solid = D(solid, rrect_prism(POCKET_W, POCKET_D, POCKET_R, FLOOR_Z, h + 5))
    solid = D(solid, loft([(h - CHAMF, POCKET_W, POCKET_D, POCKET_R),
                           (h + 0.001, POCKET_W + 2 * CHAMF, POCKET_D + 2 * CHAMF,
                            POCKET_R + CHAMF)]))
    px, py = POCKET_W / 2 - PAD / 2, POCKET_D / 2 - PAD / 2
    for sx in (-1, 1):
        for sy in (-1, 1):
            solid = U(solid, rrect_prism(PAD, PAD, 3.0, FLOOR_Z - 0.5, pad_z,
                                         off=(sx * px, sy * py)))
    solid = D(solid, cyl_axis(sc_long[0], 'y', (0, 0, sc_long[1])))
    solid = D(solid, cyl_axis(sc_short[0], 'x', (0, 0, sc_short[1])))
    plain = solid.copy()
    mags = [cyl(MAG_D / 2, -0.5, MAG_H, x=cx + sx * MAG_OFF, y=cy + sy * MAG_OFF)
            for cx, cy in centers for sx in (-1, 1) for sy in (-1, 1)]
    solid = D(solid, trimesh.boolean.union(mags, engine='manifold'))
    plain.merge_vertices()
    solid.merge_vertices()
    return solid, plain


def write_3mf(mesh, path):
    v = mesh.vertices
    f = mesh.faces
    vs = ''.join(f'<vertex x="{a:.4f}" y="{b:.4f}" z="{c:.4f}"/>' for a, b, c in v)
    ts = ''.join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in f)
    model = ('<?xml version="1.0" encoding="UTF-8"?>'
             '<model unit="millimeter" xml:lang="en-US" '
             'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
             '<metadata name="Title">Gridfinity Ricoh GR III 3x2x4</metadata>'
             f'<resources><object id="1" type="model"><mesh><vertices>{vs}</vertices>'
             f'<triangles>{ts}</triangles></mesh></object></resources>'
             '<build><item objectid="1"/></build></model>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rel0" Target="/3D/3dmodel.model" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    ct = ('<?xml version="1.0" encoding="UTF-8"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
          '</Types>')
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', ct)
        z.writestr('_rels/.rels', rels)
        z.writestr('3D/3dmodel.model', model)



# Output folder: first CLI argument, otherwise generated/ricoh_gr3 next to this script.
import sys
out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), 'generated', 'ricoh_gr3')
os.makedirs(out, exist_ok=True)

VARIANTS = [
    # (gz, scallop_long (r, z_axis), scallop_short (r, z_axis), tag)
    (4, (25.0, 41.0), (18.0, 34.0), '3x2x4'),
    (3, (22.0, 36.0), (16.0, 30.0), '3x2x3_fast'),
]

for gz, sl, ss, tag in VARIANTS:
    mag, plain = build(gz, sl, ss)
    for mesh, suffix in ((mag, 'magneti'), (plain, 'senza_magneti')):
        base = os.path.join(out, f'gridfinity_ricoh_gr3_{tag}_{suffix}')
        mesh.export(base + '.stl')
        write_3mf(mesh, base + '.3mf')
        print(f'{tag:12s} {suffix:14s} watertight={mesh.is_watertight} '
              f'h={mesh.bounds[1][2]:.0f}mm vol={mesh.volume/1000:6.1f}cm3')
