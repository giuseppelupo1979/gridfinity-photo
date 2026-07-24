"""Genera il tappetino A4 di scansione: SVG, PDF e coordinate metriche.

Grafica e coordinate nascono dallo stesso codice: disegnarle a mano le farebbe
divergere, e una coordinata sbagliata falsa tutte le pose.

    .venv/bin/python -m backend.tools.make_scan_mat

Sistema di riferimento del tappetino (lo stesso usato da camera_pose e dal
visual hull): origine al centro del foglio, X verso destra, Y verso l'alto,
Z verso l'alto. Il foglio è il piano Z=0.
"""
import json
from pathlib import Path
import cv2
import numpy as np

PAGE_W, PAGE_H = 210.0, 297.0          # A4 in mm
MARKER_MM = 26.0                       # lato del quadrato ArUco
MARGIN_MM = 9.0                        # distanza dal bordo foglio
ZONE_W, ZONE_H = 120.0, 150.0          # zona centrale libera per l'oggetto
RULER_MM = 100.0                       # segmento di verifica stampa
DICT_NAME = "DICT_4X4_50"
MAT_ID = "gfscan-a4-v1"

# Il foglio si divide in fasce orizzontali che non devono mai toccarsi. Prima erano
# implicite e il righello finiva sopra il marker centrale, con i testi sovrapposti
# a entrambi: qui sono esplicite e verificate da un test.
MARKER_HALF = MARKER_MM / 2
MARKER_BAND = PAGE_H / 2 - MARGIN_MM - MARKER_MM       # 113.5: bordo interno dei marker
RULER_Y = -88.0                                        # fascia libera fra zona e marker bassi
CREDIT_Y = -104.0
WARNING_Y = 104.0                                      # fascia libera sopra la zona
ZONE_LABEL_Y = 80.0

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "assets"


def marker_layout():
    """8 marker sul perimetro: 4 angoli, 2 a metà dei lati lunghi, 2 a metà dei corti.

    Vincolo non negoziabile: ArUco pretende una cornice bianca attorno a ogni
    marker, quindi due marker vicini non devono avvenire a meno di ~1 cella
    (4,3 mm) l'uno dall'altro. Qui la distanza minima è 83 mm.
    Tutti restano fuori dalla zona centrale, quindi l'oggetto non li copre.
    """
    x = PAGE_W / 2 - MARGIN_MM - MARKER_MM / 2          # 83
    y = PAGE_H / 2 - MARGIN_MM - MARKER_MM / 2          # 126.5
    spots = [(-x, y), (x, y), (x, -y), (-x, -y),        # angoli
             (0, y), (0, -y),                           # metà lati corti
             (-x, 0.0), (x, 0.0)]                       # metà lati lunghi
    assert min(MARKER_MM < abs(a[0] - b[0]) + abs(a[1] - b[1])
               for i, a in enumerate(spots) for b in spots[i + 1:]), "marker troppo vicini"
    return [{"id": i, "center_mm": [round(cx, 3), round(cy, 3)], "size_mm": MARKER_MM}
            for i, (cx, cy) in enumerate(spots)]


def corners_of(center, size=MARKER_MM):
    """Angoli nell'ordine di cv2.aruco: alto-sx, alto-dx, basso-dx, basso-sx.
    Con Y verso l'alto, "alto" è +Y."""
    cx, cy = center; h = size / 2
    return [[cx - h, cy + h, 0.0], [cx + h, cy + h, 0.0],
            [cx + h, cy - h, 0.0], [cx - h, cy - h, 0.0]]


def mat_spec():
    markers = marker_layout()
    return {
        "mat_id": MAT_ID,
        "page_mm": [PAGE_W, PAGE_H],
        "dictionary": DICT_NAME,
        "axes": "origine al centro del foglio, X a destra, Y in alto, Z in alto",
        "object_zone_mm": {"width": ZONE_W, "height": ZONE_H, "center_mm": [0.0, 0.0]},
        "ruler": {"length_mm": RULER_MM,
                  "from_mm": [-RULER_MM / 2, RULER_Y],
                  "to_mm": [RULER_MM / 2, RULER_Y]},
        "markers": [dict(m, corners_mm=corners_of(m["center_mm"])) for m in markers],
    }


def marker_svg_paths(marker_id, center, size=MARKER_MM):
    """Il bitmap ArUco diventa rettangoli SVG: nessuna immagine incorporata,
    il PDF resta vettoriale e stampa nitido a qualsiasi risoluzione."""
    d = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, DICT_NAME))
    bits = d.bytesList[marker_id]
    n = d.markerSize + 2                                   # + bordo nero
    img = cv2.aruco.generateImageMarker(d, marker_id, n, borderBits=1)
    cell = size / n
    cx, cy = center
    x0, y0 = cx - size / 2, cy + size / 2                  # angolo alto-sinistro in mm
    out = []
    for r in range(n):
        for c in range(n):
            if img[r, c] == 0:                             # modulo nero
                out.append(f'<rect x="{x0 + c*cell:.4f}" y="{-(y0 - r*cell):.4f}" '
                           f'width="{cell:.4f}" height="{cell:.4f}" fill="#000"/>')
    return "".join(out)


def build_svg(spec):
    """SVG in millimetri con Y verso il basso (come vuole SVG): le coordinate del
    tappetino, che hanno Y verso l'alto, si convertono con -y."""
    p = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{PAGE_W}mm" height="{PAGE_H}mm" '
         f'viewBox="{-PAGE_W/2} {-PAGE_H/2} {PAGE_W} {PAGE_H}">',
         '<rect x="%g" y="%g" width="%g" height="%g" fill="#fff"/>'
         % (-PAGE_W/2, -PAGE_H/2, PAGE_W, PAGE_H)]
    for m in spec["markers"]:
        p.append(marker_svg_paths(m["id"], m["center_mm"]))
        p.append(f'<text x="{m["center_mm"][0]:.2f}" y="{-(m["center_mm"][1]-MARKER_MM/2-2):.2f}" '
                 'font-family="Helvetica,Arial" font-size="3" text-anchor="middle" '
                 f'fill="#888">{m["id"]}</text>')
    z = spec["object_zone_mm"]
    p.append(f'<rect x="{-z["width"]/2}" y="{-z["height"]/2}" width="{z["width"]}" '
             f'height="{z["height"]}" fill="none" stroke="#c8c8c8" stroke-width="0.4" '
             'stroke-dasharray="3 2"/>')
    # etichetta della zona: appena SOPRA il rettangolo, non dentro, o finirebbe
    # sotto l'oggetto e potrebbe essere scambiata per parte di esso
    p.append(f'<text x="0" y="{-ZONE_LABEL_Y:.2f}" font-family="Helvetica,Arial" font-size="4.4" '
             'text-anchor="middle" fill="#c0c0c0">appoggia qui l\'oggetto</text>')

    r = spec["ruler"]; ry = -r["from_mm"][1]                 # mm del tappetino -> y SVG
    p.append(f'<line x1="{r["from_mm"][0]}" y1="{ry}" x2="{r["to_mm"][0]}" y2="{ry}" '
             'stroke="#000" stroke-width="0.5"/>')
    for i in range(11):                                     # tacche ogni 10 mm, verso l'alto
        x = r["from_mm"][0] + i * RULER_MM / 10
        h = 2.6 if i % 5 == 0 else 1.4
        p.append(f'<line x1="{x}" y1="{ry}" x2="{x}" y2="{ry-h}" stroke="#000" stroke-width="0.4"/>')
    for x, label, anchor in ((r["from_mm"][0], "0", "middle"),
                             (r["to_mm"][0], "100 mm", "middle")):
        p.append(f'<text x="{x}" y="{ry+4.6}" font-family="Helvetica,Arial" font-size="3.4" '
                 f'text-anchor="{anchor}" fill="#000">{label}</text>')

    p.append(f'<text x="0" y="{-WARNING_Y:.2f}" font-family="Helvetica,Arial" '
             'font-size="4.6" text-anchor="middle" font-weight="bold" fill="#000">'
             'STAMPA AL 100% - NON ADATTARE ALLA PAGINA</text>')
    p.append(f'<text x="0" y="{-CREDIT_Y:.2f}" font-family="Helvetica,Arial" '
             'font-size="3.2" text-anchor="middle" fill="#8a8a8a">'
             f'Gridfinity Photo · {MAT_ID} · il segmento deve misurare 100 mm</text>')
    p.append("</svg>")
    return "\n".join(p)


def svg_to_pdf(svg: str) -> bytes:
    """PDF minimale con la grafica convertita in operatori vettoriali. Evita una
    dipendenza esterna di conversione: i soli elementi usati sono rettangoli,
    linee e testo."""
    import re
    ops = ["q", "1 1 1 rg", f"0 0 {PAGE_W*72/25.4:.3f} {PAGE_H*72/25.4:.3f} re f"]
    k = 72 / 25.4                                            # mm -> punti PDF
    def X(v): return (float(v) + PAGE_W / 2) * k
    def Y(v): return (PAGE_H / 2 - float(v)) * k             # SVG y-giù -> PDF y-su
    for m in re.finditer(r'<rect x="([-\d.]+)" y="([-\d.]+)" width="([\d.]+)" height="([\d.]+)"'
                         r' fill="#000"/>', svg):
        x, y, w, h = map(float, m.groups())
        ops.append(f"0 0 0 rg {X(x):.3f} {Y(y+h):.3f} {w*k:.3f} {h*k:.3f} re f")
    for m in re.finditer(r'<line x1="([-\d.]+)" y1="([-\d.]+)" x2="([-\d.]+)" y2="([-\d.]+)"'
                         r' stroke="#000" stroke-width="([\d.]+)"', svg):
        x1, y1, x2, y2, w = map(float, m.groups())
        ops.append(f"0 0 0 RG {w*k:.3f} w {X(x1):.3f} {Y(y1):.3f} m {X(x2):.3f} {Y(y2):.3f} l S")
    for m in re.finditer(r'<rect x="([-\d.]+)" y="([-\d.]+)" width="([\d.]+)" height="([\d.]+)"'
                         r' fill="none" stroke="#c8c8c8" stroke-width="([\d.]+)"[^/]*/>', svg):
        x, y, w, h, lw = map(float, m.groups())
        ops.append(f"0.78 0.78 0.78 RG {lw*k:.3f} w [3 2] 0 d "
                   f"{X(x):.3f} {Y(y+h):.3f} {w*k:.3f} {h*k:.3f} re S [] 0 d")
    for m in re.finditer(r'<text x="([-\d.]+)" y="([-\d.]+)"[^>]*font-size="([\d.]+)"[^>]*'
                         r'fill="#([0-9a-fA-F]{3,6})">([^<]*)</text>', svg):
        x, y, size, colour, txt = m.groups()
        g = int(colour[0] * 2 if len(colour) == 3 else colour[:2], 16) / 255
        width = len(txt) * float(size) * 0.5                 # centratura approssimata
        # il font standard del PDF è latin-1: fuori tabella uscirebbe un "?"
        esc = (txt.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
                  .replace("\u2014", "-").replace("\u2013", "-")
                  .replace("\u2019", "'").replace("\u00b7", "\xb7"))
        ops.append(f"BT /F1 {float(size)*k:.2f} Tf {g:.2f} {g:.2f} {g:.2f} rg "
                   f"{X(float(x)-width/2):.3f} {Y(y):.3f} Td ({esc}) Tj ET")
    ops.append("Q")
    content = "\n".join(ops).encode("latin-1", "replace")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W*k:.3f} {PAGE_H*k:.3f}] "
        f"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>".encode(),
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


def main():
    ASSETS.mkdir(exist_ok=True)
    spec = mat_spec()
    svg = build_svg(spec)
    (ASSETS / "scan_mat_a4.svg").write_text(svg, encoding="utf-8")
    (ASSETS / "scan_mat_a4.pdf").write_bytes(svg_to_pdf(svg))
    (ASSETS / "scan_mat_a4.json").write_text(json.dumps(spec, indent=1), encoding="utf-8")
    print(f"tappetino generato in {ASSETS}: {len(spec['markers'])} marker {DICT_NAME}")


if __name__ == "__main__":
    main()
