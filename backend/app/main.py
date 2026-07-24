import json, logging, os, time, uuid
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from shapely.geometry import Polygon
from starlette.concurrency import run_in_threadpool
from .models import AnalyzeOptions, GenerateRequest, RefineRequest, RecipeImport
from .image_pipeline import ANALYSES, DetectionError, analyze_bytes, outline_from_mask, preview
from .geometry import GridTooSmall, build_mesh, export_3mf, glb_b64
from . import scan_api
from .scan_sessions import ScanStore
import cv2

ROOT = Path(__file__).resolve().parents[2]
JOBS = ROOT / "jobs"
JOBS.mkdir(exist_ok=True)
log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(_app):
    import asyncio
    task = asyncio.get_running_loop().create_task(_periodic_cleanup())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="Gridfinity Photo Generator", version="1.3.0", lifespan=lifespan)


def clean_jobs(max_age_s=86400):
    now = time.time()
    for f in JOBS.iterdir():
        if f.is_file() and now - f.stat().st_mtime > max_age_s:
            f.unlink(missing_ok=True)


clean_jobs()

# le sessioni di scansione stanno su disco sotto jobs/, che sul VPS è un volume
# persistente: sopravvivono a un riavvio e vengono ripulite dopo 24 h
scan_api.STORE = ScanStore(JOBS / "scans")
scan_api.STORE.cleanup()
app.include_router(scan_api.router)

CLEANUP_EVERY_S = 3600


async def _periodic_cleanup():
    """Legare la pulizia solo all'avvio e alla creazione di una sessione non basta:
    se nessuno usa l'app per giorni, le foto caricate resterebbero su disco ben oltre
    le 24 h dichiarate. Questo ciclo gira comunque, a server acceso."""
    import asyncio
    while True:
        await asyncio.sleep(CLEANUP_EVERY_S)
        try:
            await run_in_threadpool(clean_jobs)
            await run_in_threadpool(scan_api.STORE.cleanup)
        except Exception:
            log.exception("pulizia periodica non riuscita")


def error(status, code, message, hint):
    return JSONResponse(status_code=status, content={"code": code, "message": message, "hint": hint})


@app.exception_handler(RequestValidationError)
async def validation_error(_, exc):
    return error(422, "invalid_parameters", "Uno o più parametri non sono validi.",
                 "; ".join(e["msg"] for e in exc.errors()))


@app.exception_handler(Exception)
async def unexpected(_, exc):
    log.exception("errore non gestito", exc_info=exc)
    return error(500, "internal_error", "Errore interno inatteso.", "Riprova; i dettagli sono nel log del server.")


@app.post("/api/analyze")
async def analyze(image: UploadFile = File(...), options: str = Form("{}")):
    try:
        opts = AnalyzeOptions.model_validate_json(options)
        data = await image.read()
        return await run_in_threadpool(analyze_bytes, data, opts)
    except DetectionError as exc:
        if str(exc) == "sheet_not_found":
            return error(422, "sheet_not_found", "Non riesco a trovare automaticamente il foglio A4.",
                         "Clicca i quattro angoli del foglio, in qualsiasi ordine.")
        return error(422, "object_not_found", "Non riesco a isolare l'oggetto.",
                     "Aumenta il contrasto o usa il pennello di correzione.")
    except ValidationError as exc:
        return error(422, "invalid_parameters", "Opzioni non valide.",
                     "; ".join(e["msg"] for e in exc.errors()))
    except ValueError as exc:
        return error(422, "invalid_image", str(exc), "Usa una foto JPEG o PNG.")


@app.post("/api/mask/refine")
async def refine(req: RefineRequest):
    state = ANALYSES.get(req.analysis_id)
    if not state:
        return error(404, "analysis_expired", "Analisi non trovata.", "Ricarica la foto.")
    for edit in req.edits:
        # coordinate del pennello in spazio immagine rettificata (y verso il basso), non in spazio modello
        center = (round(edit.x_mm / .1), round(edit.y_mm / .1))
        cv2.circle(state.mask, center, round(edit.radius_mm / .1), 255 if edit.mode == "add" else 0, -1)
    o = state.options
    outline = outline_from_mask(state.mask, req.simplify_mm, o.shape_mode, o.smooth, state.parallax, o.corner_radius_mm)
    poly = Polygon(outline); minx, miny, maxx, maxy = poly.bounds
    return {"outline_mm": outline,
            "preview_png_b64": preview(state.rectified, state.mask, outline),
            "bbox_mm": [round(maxx - minx, 2), round(maxy - miny, 2)], "area_mm2": round(poly.area, 2)}


@app.post("/api/generate")
async def generate(req: GenerateRequest):
    try:
        mesh, stats = await run_in_threadpool(build_mesh, req.outline_mm, req.params)
    except GridTooSmall as exc:
        response = error(422, "grid_too_small", str(exc),
                         "Allarga la griglia, riduci il numero di cavità o il gioco per lato.")
        body = json.loads(response.body)
        body["minimum_grid"] = [exc.needx, exc.needy]
        return JSONResponse(status_code=422, content=body)
    except ValueError as exc:
        return error(422, "geometry_invalid", str(exc), "Aumenta la griglia o riduci la tasca.")
    clean_jobs()
    job = uuid.uuid4().hex
    stl = JOBS / f"{job}.stl"; mf = JOBS / f"{job}.3mf"; recipe = JOBS / f"{job}.json"
    await run_in_threadpool(mesh.export, stl)
    await run_in_threadpool(export_3mf, mesh, mf)
    recipe.write_text(json.dumps(req.model_dump(), sort_keys=True, indent=2), encoding="utf-8")
    glb = await run_in_threadpool(glb_b64, mesh)
    return {"mesh_glb_b64": glb, "stats": stats, "job_id": job}


@app.get("/api/download/{job_id}.{extension}")
async def download(job_id: str, extension: str):
    if extension not in ("stl", "3mf", "json") or not job_id.isalnum():
        return error(404, "not_found", "File non trovato.", "Genera prima il modello.")
    path = JOBS / f"{job_id}.{extension}"
    if not path.exists(): return error(404, "not_found", "File non trovato.", "Il job potrebbe essere scaduto.")
    media = {"stl":"model/stl","3mf":"model/3mf","json":"application/json"}[extension]
    prefix = "gridfinity"
    recipe = JOBS / f"{job_id}.json"
    if recipe.exists():
        try:
            prefix = json.loads(recipe.read_text(encoding="utf-8"))["params"].get("filename_prefix") or prefix
        except Exception:
            pass
    return FileResponse(path, media_type=media, filename=f"{prefix}.{extension}")


@app.post("/api/recipe/import")
async def import_recipe(req: RecipeImport):
    try:
        parsed = GenerateRequest.model_validate(req.recipe_json)
        return parsed.model_dump()
    except Exception as exc:
        return error(422, "invalid_recipe", "La ricetta non è valida.", str(exc))


@app.get("/api/health")
def health(): return {"status": "ok"}


DIST = ROOT / "frontend" / "dist"
if DIST.exists():
    app.mount("/", StaticFiles(directory=DIST, html=True), name="spa")

