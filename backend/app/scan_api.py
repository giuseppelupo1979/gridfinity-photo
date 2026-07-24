"""API della scansione 3D. Router separato per non gonfiare main.py.

Il token non passa mai in querystring: uvicorn logga path e query di ogni
richiesta. Viaggia nel fragment dell'URL del QR (che il browser non invia al
server) e poi nell'header X-Scan-Token.
"""
import json
from pathlib import Path
from fastapi import APIRouter, File, Form, Header, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from .camera_pose import PoseError, load_mat_spec, scale_from_ruler
from .scan_models import (FramePatch, MatScaleRequest, PairRequest, ScanReconstructOptions,
                          ScanSessionCreate)
from .scan_pipeline import analyse_frame, refine_calibration, update_coverage, usable_frames
from .scan_quality import confidence, height_uncertainty_mm, warnings_for
from .scan_sessions import ScanError, ScanStore

router = APIRouter(prefix="/api/scan", tags=["scan"])
STORE: ScanStore | None = None      # inizializzato da main.py


def store() -> ScanStore:
    if STORE is None:
        raise ScanError(500, "scan_unavailable", "Scansione non inizializzata.", "")
    return STORE


def _fail(exc: ScanError):
    return JSONResponse(status_code=exc.status,
                        content={"code": exc.code, "message": exc.message, "hint": exc.hint})


def _auth(sid: str, token: str | None):
    if not token:
        raise ScanError(401, "missing_token", "Codice di sessione mancante.",
                        "Riapri la pagina dal QR mostrato sul computer.")
    return store().authorize(sid, token)


@router.post("/sessions")
async def create_session(req: ScanSessionCreate, request: Request):
    try:
        session, token = store().create(req.mat_mode, req.note)
    except ScanError as exc:
        return _fail(exc)
    base, unreachable = lan_base_url(request)
    mobile_url = f"{base}/?scan={session.id}#t={token}"   # token nel fragment: fuori dai log
    return {"session": store().public(session).model_dump(),
            "token": token,
            "mobile_url": mobile_url,
            # il telefono deve poter raggiungere questo indirizzo: se il server è
            # in ascolto solo su localhost, nessun QR può funzionare
            "lan_unreachable": unreachable,
            # il QR viaggia qui dentro: un <img src> non può mandare l'header di
            # autenticazione, e un endpoint pubblico esporrebbe il token
            "qr_svg": _qr_data_url(mobile_url),
            "expires_at": session.expires_at}


def lan_base_url(request: Request) -> tuple[str, bool]:
    """Indirizzo che il telefono può davvero raggiungere.

    Se il computer apre l'app su localhost, `base_url` è localhost: nel QR sarebbe
    inutile, perché il telefono proverebbe a collegarsi a sé stesso. In quel caso si
    sostituisce l'indirizzo della macchina sulla rete locale. Su un dominio pubblico
    (il VPS) non serve: l'indirizzo è già raggiungibile.
    """
    base = str(request.base_url).rstrip("/")
    host = request.url.hostname or ""
    if host not in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return base, False
    address = local_network_address()
    if not address:
        return base, True                      # niente rete: si avvisa l'utente
    port = request.url.port or (443 if request.url.scheme == "https" else 80)
    if not accepts_connections(address, port):
        # l'indirizzo esiste ma il server non ci ascolta sopra: un QR lo manderebbe
        # su un indirizzo che rifiuta la connessione, ed è l'errore che vede l'utente
        return f"{request.url.scheme}://{address}:{port}", True
    return f"{request.url.scheme}://{address}:{port}", False


def accepts_connections(address: str, port: int, timeout=0.4) -> bool:
    """Il server accetta connessioni su quell'indirizzo? Uvicorn parte in ascolto solo
    su 127.0.0.1 se non gli si dice altro: senza questa prova mostreremmo un QR che
    porta a «impossibile connettersi al server»."""
    import socket
    try:
        with socket.create_connection((address, port), timeout=timeout):
            return True
    except OSError:
        return False


def local_network_address() -> str | None:
    """Indirizzo IPv4 della macchina sulla LAN.

    La socket UDP non invia nulla: serve solo a farsi dire dal sistema quale
    interfaccia userebbe per uscire, che è quella su cui il telefono ci trova.
    """
    import socket
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))        # rete documentativa: non esiste traffico
        address = probe.getsockname()[0]
        return address if not address.startswith("127.") else None
    except OSError:
        return None
    finally:
        probe.close()


@router.get("/mat.pdf")
async def scan_mat_pdf():
    """Tappetino da stampare. Servito dal backend così è a un clic dall'interfaccia."""
    path = Path(__file__).resolve().parents[2] / "assets" / "scan_mat_a4.pdf"
    if not path.exists():
        return _fail(ScanError(404, "mat_missing", "Tappetino non generato.",
                               "Esegui: .venv/bin/python -m backend.tools.make_scan_mat"))
    return FileResponse(path, media_type="application/pdf",
                        filename="tappetino_scansione_A4.pdf")


def _qr_data_url(text: str) -> str:
    """QR generato dal server, senza CDN né librerie nel bundle."""
    import base64 as _b64, io as _io
    import segno
    buf = _io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=6, border=2,
                                     dark="#172126", light="#ffffff")
    return "data:image/svg+xml;base64," + _b64.b64encode(buf.getvalue()).decode()


@router.get("/sessions/{sid}")
async def get_session(sid: str, x_scan_token: str | None = Header(None)):
    try:
        return store().public(_auth(sid, x_scan_token)).model_dump()
    except ScanError as exc:
        return _fail(exc)


@router.delete("/sessions/{sid}")
async def delete_session(sid: str, x_scan_token: str | None = Header(None)):
    try:
        _auth(sid, x_scan_token)
        store().delete(sid)
        return {"deleted": True}
    except ScanError as exc:
        return _fail(exc)


@router.post("/sessions/{sid}/pair")
async def pair(sid: str, req: PairRequest):
    try:
        session = store().authorize(sid, req.token)
        if session.paired:
            raise ScanError(409, "already_paired", "Un telefono è già collegato a questa sessione.",
                            "Chiudi la pagina sull'altro telefono, o avvia una nuova scansione.")
        session.paired = True
        session.state = "paired"
        store().save(session)
        return store().public(session).model_dump()
    except ScanError as exc:
        return _fail(exc)


@router.post("/sessions/{sid}/mat-scale")
async def set_mat_scale(sid: str, req: MatScaleRequest, x_scan_token: str | None = Header(None)):
    """La scala di stampa non è ricavabile dalle immagini: la misura l'utente."""
    try:
        session = _auth(sid, x_scan_token)
        try:
            session.mat_scale_factor = scale_from_ruler(req.measured_mm)
        except PoseError as exc:
            return JSONResponse(status_code=422,
                                content={"code": exc.code, "message": exc.message, "hint": exc.hint})
        store().save(session)
        return {"mat_scale_factor": session.mat_scale_factor,
                "session": store().public(session).model_dump()}
    except ScanError as exc:
        return _fail(exc)


@router.post("/sessions/{sid}/frames")
async def upload_frame(sid: str, image: UploadFile = File(...), meta: str = Form("{}"),
                       x_scan_token: str | None = Header(None)):
    try:
        session = _auth(sid, x_scan_token)
        try:
            parsed_meta = json.loads(meta)
            frame_id = str(parsed_meta.get("frame_id") or "")
        except json.JSONDecodeError:
            raise ScanError(422, "invalid_metadata", "Metadati dello scatto non validi.", "")
        if not frame_id:
            raise ScanError(422, "invalid_metadata", "Manca l'identificativo dello scatto.",
                            "Riprova a scattare.")
        data = await image.read()
        frame = store().add_frame(session, frame_id, data)
        # la focale può arrivare dal client, che legge l'EXIF prima di ridurre lo
        # scatto: dopo il ridimensionamento nel browser l'EXIF non esiste più
        if not frame.focal_35mm:
            try:
                declared = float(parsed_meta.get("focal_35mm") or 0)
                frame.focal_35mm = declared if 3 < declared < 200 else None
            except (TypeError, ValueError):
                frame.focal_35mm = None
        # posa e qualità fuori dall'event loop: sono decine di millisecondi di CPU
        pose, quality = await run_in_threadpool(
            _analyse, session, store().frames_dir(session.id) / frame.filename,
            frame.focal_35mm)
        frame.pose = pose
        frame.quality = quality
        frame.state = "accepted" if pose and not quality.reasons else "rejected"
        session.coverage = update_coverage(session)
        session.state = "capturing"
        store().save(session)
        return {"frame": frame.model_dump(), "accepted": frame.state == "accepted",
                "reasons": quality.reasons, "next_hint": session.coverage.next_hint,
                "session": store().public(session).model_dump()}
    except ScanError as exc:
        return _fail(exc)


def _analyse(session, path, focal_35mm=None):
    import cv2
    import numpy as np
    image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ScanError(415, "invalid_image", "Immagine illeggibile.", "Riprova a scattare.")
    return analyse_frame(image, session, store().limits, focal_35mm=focal_35mm)


@router.get("/sessions/{sid}/frames")
async def list_frames(sid: str, x_scan_token: str | None = Header(None)):
    try:
        session = _auth(sid, x_scan_token)
        return {"frames": [f.model_dump() for f in session.frames]}
    except ScanError as exc:
        return _fail(exc)


@router.get("/sessions/{sid}/frames/{filename}")
async def get_frame_image(sid: str, filename: str, x_scan_token: str | None = Header(None)):
    try:
        _auth(sid, x_scan_token)
        path = store().frame_file(sid, filename)      # nome validato: niente path traversal
        if not path.exists():
            raise ScanError(404, "frame_not_found", "Fotogramma non trovato.", "")
        return FileResponse(path, media_type="image/jpeg")
    except ScanError as exc:
        return _fail(exc)


@router.patch("/sessions/{sid}/frames/{frame_id}")
async def patch_frame(sid: str, frame_id: str, patch: FramePatch,
                      x_scan_token: str | None = Header(None)):
    try:
        session = _auth(sid, x_scan_token)
        for frame in session.frames:
            if frame.frame_id == frame_id:
                if patch.state is not None:
                    frame.state = patch.state
                if patch.mask_edits is not None:
                    frame.mask_edits = patch.mask_edits
                store().save(session)
                return frame.model_dump()
        raise ScanError(404, "frame_not_found", "Fotogramma non trovato.", "")
    except ScanError as exc:
        return _fail(exc)


def _reconstruct(session, options: ScanReconstructOptions):
    """Girata in threadpool: è la parte pesante di tutta la funzionalità."""
    from .visual_hull import HullError, reconstruct as run_hull
    spec = load_mat_spec()
    refine_calibration(session, store(), spec)      # focale vera dalle viste raccolte
    frames, rejected = usable_frames(session, store(), spec)
    if len(frames) < 2:
        raise ScanError(422, "not_enough_views",
                        f"Solo {len(frames)} foto utilizzabili: ne servono almeno due.",
                        session.coverage.next_hint or "Scatta altre foto girando attorno all'oggetto.")
    scale = session.mat_scale_factor or 1.0
    try:
        hull = run_hull(frames, spec, voxel_coarse_mm=options.voxel_coarse_mm,
                        voxel_fine_mm=options.voxel_fine_mm,
                        max_outlier_views=1 if len(frames) >= 8 else 0,
                        max_height_mm=options.max_height_mm,
                        memory_budget_mb=options.memory_budget_mb)
    except HullError as exc:
        raise ScanError(422, exc.code, exc.message, exc.hint) from exc

    elevations = [f["elevation_deg"] for f in frames]
    poses = [(f["azimuth_deg"], f["elevation_deg"]) for f in frames]
    from .scan_quality import coverage as coverage_of
    info = coverage_of(poses)
    excluded = len(rejected) / max(1, len(rejected) + len(frames))
    tolerance = height_uncertainty_mm(hull.footprint_mm, min(elevations) if elevations else 0.0)
    # la scala di stampa moltiplica tutte le misure: va applicata ai millimetri finali
    footprint = [[round(x * scale, 3), round(y * scale, 3)] for x, y in hull.footprint_mm]
    return hull, {
        "status": "done", "phase": "completata", "progress": 1.0,
        "bbox_mm": [round(v * scale, 2) for v in hull.bbox_mm],
        "height_mm": round(hull.height_mm * scale, 2),
        "volume_cm3": round(hull.volume_cm3 * scale ** 3, 2),
        "surface_area_cm2": round(hull.surface_area_cm2 * scale ** 2, 2),
        "watertight": hull.watertight, "voxel_size_mm": hull.voxel_mm,
        "coverage_score": info["coverage_score"],
        "confidence_score": confidence(info["coverage_score"],
                                       [f["reprojection_error_px"] for f in frames], excluded),
        "height_tolerance_mm": tolerance,
        "footprint_mm": footprint,
        "warnings": warnings_for(info, min(elevations) if elevations else None,
                                 tolerance, len(frames)),
    }


@router.post("/sessions/{sid}/reconstruct")
async def reconstruct_session(sid: str, options: ScanReconstructOptions | None = None,
                              x_scan_token: str | None = Header(None)):
    try:
        session = _auth(sid, x_scan_token)
        session.state = "reconstructing"
        session.reconstruction.status = "running"
        store().save(session)
        try:
            hull, summary = await run_in_threadpool(_reconstruct, session,
                                                    options or ScanReconstructOptions())
        except ScanError as exc:
            session.state = "capturing"
            session.reconstruction.status = "failed"
            session.reconstruction.error = {"code": exc.code, "message": exc.message,
                                            "hint": exc.hint}
            store().save(session)
            return _fail(exc)
        for name, data in (("scan.glb", hull.mesh.export(file_type="glb")),
                           ("scan.stl", hull.mesh.export(file_type="stl"))):
            (store()._dir(sid) / name).write_bytes(data)
        session.reconstruction = session.reconstruction.model_copy(update=summary)
        session.reconstruction.error = None
        session.state = "ready"
        session.coverage = update_coverage(session)
        store().save(session)
        return store().public(session).model_dump()
    except ScanError as exc:
        return _fail(exc)


@router.get("/sessions/{sid}/reconstruction")
async def get_reconstruction(sid: str, x_scan_token: str | None = Header(None)):
    try:
        return _auth(sid, x_scan_token).reconstruction.model_dump()
    except ScanError as exc:
        return _fail(exc)


@router.get("/sessions/{sid}/scan.{extension}")
async def download_scan(sid: str, extension: str, x_scan_token: str | None = Header(None)):
    try:
        _auth(sid, x_scan_token)
        if extension not in ("glb", "stl"):
            raise ScanError(404, "not_found", "Formato non disponibile.", "Usa glb o stl.")
        path = store()._dir(sid) / f"scan.{extension}"
        if not path.exists():
            raise ScanError(404, "not_found", "Scansione non ancora ricostruita.",
                            "Avvia prima la ricostruzione.")
        return FileResponse(path, media_type="model/gltf-binary" if extension == "glb"
                            else "model/stl", filename=f"scansione.{extension}")
    except ScanError as exc:
        return _fail(exc)


