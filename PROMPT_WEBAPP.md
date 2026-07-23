# Prompt per LLM di sviluppo — webapp locale "foto A4 → bin Gridfinity"

Allega anche `genera_modello.py` di questa cartella: contiene il profilo Gridfinity già
verificato e la pipeline di booleane funzionante. Digli di partire da lì.

---

## PROMPT (copia da qui in giù)

```
Build a complete, working, LOCAL-ONLY web application that turns a top-down photo of an
object lying on an A4 sheet into a printable Gridfinity bin (STL + 3MF) for Bambu Studio.
No cloud services, no external API calls, no CDN assets. It must run offline on macOS
(Apple Silicon) with one command.

=== 1. STACK ===
Backend:  Python 3.11+, FastAPI, uvicorn.
          opencv-python-headless, numpy, shapely, trimesh, manifold3d, pillow,
          pydantic v2, pytest.
Frontend: Vite + React + TypeScript, three.js (npm, bundled locally — never a CDN),
          plain CSS. No component library needed.
Run:      `./run.sh` creates a venv, installs backend + frontend deps, builds the
          frontend, starts uvicorn on http://127.0.0.1:8000 serving both API and the
          built SPA. Also provide `docker compose up` as an alternative.

=== 2. USER FLOW ===
1. User drops a photo: A4 sheet fully visible, object lying on it, shot from above.
2. App rectifies the sheet, detects the object silhouette, shows an interactive preview
   with the detected outline overlaid, in millimetres.
3. User can correct the mask (brush add / brush erase, undo) and tweak every parameter.
4. Live 3D preview of the generated bin (three.js), updated on change (debounced).
5. Download STL and/or 3MF. Also a JSON "recipe" that can be re-imported to reproduce
   the exact same bin.

=== 3. IMAGE PIPELINE (this is the part that must be right) ===
3.1 Sheet detection
  - Downscale to max 2000 px for detection. Grayscale, bilateral filter, Canny +
    dilate, findContours, keep contours with area > 20% of the frame, approxPolyDP to
    4 points, pick the largest convex quadrilateral.
  - Fallback if none found: let the user click the 4 sheet corners manually in the UI.
    This fallback is mandatory, not optional.
  - Order corners (top-left, top-right, bottom-right, bottom-left) by angle around the
    centroid. Detect orientation: A4 = 210 x 297 mm; choose portrait/landscape by the
    measured aspect ratio of the quad.
3.2 Rectification
  - Homography onto a canvas at exactly 10 px/mm → 2100 x 2970 px (or swapped).
    Store `MM_PER_PX = 0.1` — every later measurement uses it.
  - Warn the user if the quad's aspect ratio deviates >4% from 210/297 (bad angle).
3.3 Object segmentation (inside the rectified sheet only)
  - Convert to LAB. The sheet is near-white: build a background model from the outer
    5% border ring, threshold on distance from that model (L and chroma), then
    morphological open/close, fill holes, keep the largest connected component that
    does NOT touch the sheet border.
  - Refine with GrabCut initialised from that mask.
  - Optional: shadow rejection — pixels darker but with the same hue/chroma as the
    sheet and adjacent to the object are classified as shadow and removed. Expose a
    "shadow sensitivity" slider.
  - Always allow manual brush correction on top of the automatic mask.
3.4 Parallax correction (do NOT skip this — it is the main source of error)
  - An object of height h photographed from distance D is magnified by D/(D-h).
  - Estimate D: read EXIF FocalLengthIn35mmFilm (or FocalLength + sensor size). Focal
    length in pixels f_px = f_35mm * (image_width_px / 36). Then
    D ≈ f_px * 210 / (measured sheet width in px in the ORIGINAL image).
  - If EXIF is missing, let the user enter the shooting distance in cm, default 60 cm.
  - The user enters the object height h (caliper). Apply the scale factor (D-h)/D about
    the silhouette centroid. Show the correction applied, in mm, in the UI.
  - Expose a toggle to disable it.
3.5 Contour → polygon
  - Extract the outer contour, convert to mm, simplify with Douglas-Peucker
    (tolerance slider, default 0.3 mm), optionally smooth with Chaikin (2 iterations).
  - Post-processing options, all toggleable in the UI:
      * raw outline
      * convex hull
      * minimum-area rectangle (for boxy objects)
      * rounded rectangle from the bounding box (radius slider)
      * mirror-symmetrise about the long axis
  - Offset outward by the clearance (shapely buffer, join_style=round).
  - Report width, depth, area and the resulting grid size in the UI.

=== 4. GRIDFINITY GEOMETRY (use these exact numbers, do not invent them) ===
  - Grid pitch: 42.0 mm. Bin outer footprint: 42*N - 0.5 mm (0.25 clearance per side).
  - Height unit: 7.0 mm. Total bin height = 7 * Z.
  - Base profile per grid cell, bottom to top, as a lofted rounded square
    (width, corner radius):
        z=0.00  → 35.6 mm, r=1.05
        z=0.80  → 37.2 mm, r=1.85
        z=2.60  → 37.2 mm, r=1.85   (vertical section)
        z=4.75  → 41.5 mm, r=4.00
    The body above z=4.75 is the full bin footprint, corner radius 4.0 mm.
  - Magnet holes: diameter 6.5 mm, depth 2.4 mm, 4 per grid cell, at ±13.0 mm from the
    cell centre in X and Y.
  - Screw holes (optional): M3, diameter 3.0 mm, depth 6.0 mm, same positions.
  - Stacking lip (optional): the same 3-segment profile mirrored on the top outer edge
    (0.8 / 1.8 / 2.15 mm, 4.75 mm total). When enabled, the pocket rim must sit below
    the lip and the usable depth shrinks accordingly.
  - Build all solids with trimesh + the `manifold` boolean engine. Lofts between
    rounded-rectangle profiles with matching vertex counts (convex → fan-triangulated
    caps). Verify `is_watertight` before every export and fail loudly if not.

=== 5. CUSTOMISATION PANEL (all of it, with sane defaults) ===
  Fit
    - clearance per side (mm), default 0.5, range 0…3
    - extra clearance for the top of the pocket (draft/taper angle 0…5°)
    - shape mode (raw / hull / min-rect / rounded-rect / symmetrised)
    - simplification tolerance, corner radius
  Size
    - grid X, grid Y: auto-computed minimum, user-overridable (and never smaller than
      what the outline needs — validate and explain)
    - height Z in units of 7 mm, auto-suggested from object height + desired protrusion
    - "how much should the object stick out" (mm) → drives Z
  Cavity
    - number of identical cavities (1…6) with automatic row/column layout and spacing
    - pocket depth, floor thickness (min 1.2 mm above the base, i.e. bottom of pocket
      at z ≥ 5.95)
    - rest pads: none / four corner pads / full perimeter ledge / central rib;
      pad size and pad height (recess depth under the object)
    - finger scallops: none / long sides / short sides / both;
      radius, depth (lowest z of the arc), width
    - rim chamfer size
    - optional through-hole in the floor (push the object out from below), with size
  Base
    - magnet holes on/off, screw holes on/off, magnet chamfer on/off
    - stacking lip on/off
    - solid bottom vs. printable "lite" base (thin-walled feet, 1.6 mm walls)
  Extras
    - label tab (none / left / right / full width), height and depth
    - text embossed on the front wall (font rendered to a polygon via a bundled TTF —
      no network fonts), depth 0.6 mm
    - filename prefix
  Every control must show its unit and its effect on the live preview.

=== 6. API ===
  POST /api/analyze        multipart: image, plus JSON options
                           → { sheet_quad, mm_per_px, outline_mm: [[x,y],…],
                               bbox_mm, area_mm2, exif: {...}, distance_mm,
                               parallax_scale, preview_png_b64, warnings: [] }
  POST /api/mask/refine    { mask_edits } → updated outline
  POST /api/generate       { outline_mm, params } → { mesh_glb_b64 (for the 3D preview),
                               stats: { bbox, volume_cm3, watertight, grid },
                               job_id }
  GET  /api/download/{job_id}.stl
  GET  /api/download/{job_id}.3mf
  POST /api/recipe/import  { recipe_json } → params
  All request/response bodies typed with pydantic. Every endpoint returns structured
  errors: { code, message, hint } — never a bare 500.

=== 7. 3MF OUTPUT ===
  Write a valid 3MF: zip with `[Content_Types].xml`, `_rels/.rels`,
  `3D/3dmodel.model`, unit="millimeter", one <object type="model">, one <build><item>.
  Triangles counter-clockwise seen from outside. Verify the file re-imports in trimesh
  with the same bounding box and volume as the STL, in a test.

=== 8. QUALITY BAR — the app is not done until all of this passes ===
  - pytest suite:
      * synthetic image test: render a known 80 x 40 mm rectangle onto a synthetic A4,
        run the full pipeline, assert the recovered size is within ±0.5 mm.
      * perspective test: apply a known homography (tilt up to 15°) to that synthetic
        image, assert recovery still within ±0.8 mm.
      * parallax test: assert the correction factor matches the analytic value.
      * geometry tests: for a set of parameter combinations, assert the mesh is
        watertight, the bounding box equals 42*N-0.5 and 7*Z exactly, the pocket floor
        is at the expected z, magnet holes count = 4 * N_cells.
      * 3MF round-trip test.
  - The UI must never lock up: long operations run in a worker thread with a progress
    state; a failed detection shows the manual-corner fallback, not an error page.
  - Deterministic: the same photo + same params always produce byte-identical STL.
  - README with: install, run, how to shoot the photo (top-down, whole sheet visible,
    shoot from far and zoom in, diffuse light, contrasting background), accuracy
    expectations (±0.5–1 mm on the footprint, height must be measured by hand), and a
    calibration procedure (print a 100 x 50 mm test rectangle, photograph it, verify).
  - Do not ship placeholder code, TODOs or mocked endpoints. Every button works.

=== 9. DELIVERABLES ===
  Repo tree, all source files, run.sh, docker-compose.yml, requirements.txt,
  package.json, tests, README.md, and a sample photo + expected output for smoke
  testing. Explain any design decision that deviates from this spec.
```

---

## Note pratiche
- Il collo di bottiglia è la **segmentazione**, non la geometria: pretendi dal modello il
  pennello di correzione manuale e il fallback sui 4 angoli cliccati a mano. Senza quelli
  la app funziona sull'80% delle foto e ti fa impazzire sul restante 20%.
- Fatti dare per prima cosa la **suite di test sintetici**: se non tornano ±0,5 mm su un
  rettangolo noto, il resto è inutile.
- L'altezza dell'oggetto va sempre inserita a mano col calibro. Nessuna foto singola te
  la dà.
