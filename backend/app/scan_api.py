"""API della scansione 3D. Router separato per non gonfiare main.py.

Il token non passa mai in querystring: uvicorn logga path e query di ogni
richiesta. Viaggia nel fragment dell'URL del QR (che il browser non invia al
server) e poi nell'header X-Scan-Token.
"""
import copy, json, math
from pathlib import Path
from fastapi import APIRouter, File, Form, Header, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from .camera_pose import PoseError, load_mat_spec, scale_from_ruler
from .scan_models import (FramePatch, MatScaleRequest, PairRequest, ScanReconstructOptions,
                          ScanSessionCreate)
from .scan_pipeline import (ENOUGH_HIGH_REASON, analyse_frame, refine_calibration,
                            reprojection_limit, update_coverage, usable_frames)
from .scan_quality import confidence, height_uncertainty_mm, warnings_for
from .scan_sessions import ScanError, ScanStore

router = APIRouter(prefix="/api/scan", tags=["scan"])
STORE: ScanStore | None = None      # inizializzato da main.py

DUPLICATE_VIEW_REASON = "vista già acquisita: spostati di più"
# motivi che non scartano lo scatto ma dicono che non serve: la guida non scatta da sola
SOFT_REASONS = (DUPLICATE_VIEW_REASON, ENOUGH_HIGH_REASON)


def allowed_outlier_views(consensus: float, frame_count: int) -> int:
    """Traduce la frazione di consenso nel numero massimo di viste discordanti."""
    required_agreement = int(math.ceil(consensus * frame_count - 1e-9))
    return max(0, frame_count - required_agreement)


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
        store().authorize(sid, req.token)

        def mark_paired(session):
            if session.paired:
                raise ScanError(409, "already_paired",
                                "Un telefono è già collegato a questa sessione.",
                                "Chiudi la pagina sull'altro telefono, o avvia una nuova scansione.")
            session.paired = True
            session.state = "paired"

        session, _ = store().mutate(sid, mark_paired)
        return store().public(session).model_dump()
    except ScanError as exc:
        return _fail(exc)


@router.post("/sessions/{sid}/mat-scale")
async def set_mat_scale(sid: str, req: MatScaleRequest, x_scan_token: str | None = Header(None)):
    """La scala di stampa non è ricavabile dalle immagini: la misura l'utente."""
    try:
        _auth(sid, x_scan_token)
        try:
            factor = scale_from_ruler(req.measured_mm)
        except PoseError as exc:
            return JSONResponse(status_code=422,
                                content={"code": exc.code, "message": exc.message, "hint": exc.hint})

        def set_scale(session):
            session.mat_scale_factor = factor

        session, _ = store().mutate(sid, set_scale)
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
        limit = store().limits.max_file_bytes
        if image.size and image.size > limit:          # prima di caricarlo tutto in RAM
            raise ScanError(413, "frame_too_large", "Immagine troppo grande.",
                            f"Il limite è {limit // 1024 // 1024} MB per scatto.")
        data = await image.read()
        session, frame = store().add_frame(session, frame_id, data)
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
            frame.focal_35mm, frame_id)
        # Una vista simile non è corrotta: si conserva come gialla e potrà comunque
        # contribuire alla robustezza. Restano bloccanti sfocatura, esposizione e posa.
        blocking = [reason for reason in quality.reasons if reason not in SOFT_REASONS]

        def finish(current):
            current.intrinsics = session.intrinsics
            target = next((f for f in current.frames if f.frame_id == frame_id), None)
            if target is None:
                raise ScanError(404, "frame_not_found", "Fotogramma non trovato.", "")
            target.focal_35mm = frame.focal_35mm
            target.pose = pose
            target.quality = quality
            if target.state != "excluded":
                target.state = "accepted" if pose and not blocking else "rejected"
            if target.state == "rejected":
                # Uno scatto scartato non serve a nulla: si cancella subito, così non
                # occupa uno dei 20 posti né spazio su disco. Il motivo arriva comunque
                # al telefono nella risposta.
                current.frames.remove(target)
                (store().frames_dir(current.id) / target.filename).unlink(missing_ok=True)
            current.coverage = update_coverage(current)
            current.state = "capturing"
            return target

        session, frame = store().mutate(sid, finish)
        return {"frame": frame.model_dump(), "accepted": frame.state == "accepted",
                "reasons": blocking,
                "warnings": [r for r in quality.reasons if r in SOFT_REASONS],
                "next_hint": session.coverage.next_hint,
                "session": store().public(session).model_dump()}
    except ScanError as exc:
        return _fail(exc)


def _analyse(session, path, focal_35mm=None, frame_id=None):
    import cv2
    import numpy as np
    image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ScanError(415, "invalid_image", "Immagine illeggibile.", "Riprova a scattare.")
    return analyse_frame(image, session, store().limits, focal_35mm=focal_35mm,
                         exclude_frame_id=frame_id)


@router.post("/sessions/{sid}/guide")
async def guide_frame(sid: str, image: UploadFile = File(...),
                      x_scan_token: str | None = Header(None)):
    """Valuta un'anteprima leggera senza salvarla.

    La pagina mobile la chiama durante il video live: soltanto quando posa,
    nitidezza, luce e novità della vista sono verdi viene acquisita la foto vera.
    """
    try:
        session = _auth(sid, x_scan_token)
        if image.size and image.size > 3 * 1024 * 1024:
            raise ScanError(413, "guide_frame_too_large", "Anteprima troppo grande.",
                            "Riduci l'anteprima prima di inviarla.")
        data = await image.read()
        if len(data) > 3 * 1024 * 1024:
            raise ScanError(413, "guide_frame_too_large", "Anteprima troppo grande.",
                            "Riduci l'anteprima prima di inviarla.")
        result = await run_in_threadpool(_guide, session, data)
        return result
    except ScanError as exc:
        return _fail(exc)


def _guide(session, data):
    import cv2
    import numpy as np
    from .camera_pose import detect_markers, load_mat_spec

    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ScanError(415, "invalid_image", "Anteprima illeggibile.", "")
    # L'anteprima è volutamente ridotta: la risoluzione minima si applica soltanto
    # allo scatto definitivo, non alla guida.
    limits = store().limits.model_copy(update={"min_short_side_px": 0})
    preview_session = copy.deepcopy(session)
    pose, quality = analyse_frame(image, preview_session, limits)
    ids, _ = detect_markers(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), load_mat_spec())
    soft = [r for r in quality.reasons if r in SOFT_REASONS]
    duplicate = bool(soft)
    blocking = [r for r in quality.reasons if r not in SOFT_REASONS]
    checks = {
        "markers": {"ok": len(ids) >= 2, "value": len(ids),
                    "label": f"{len(ids)} marker visibili"},
        "sharpness": {"ok": not any("sfocata" in r for r in blocking),
                      "value": quality.sharpness, "label": "telefono fermo"},
        "exposure": {"ok": not any("bruciata" in r for r in blocking),
                     "value": quality.exposure_clipped, "label": "luce corretta"},
        "novel_view": {"ok": pose is not None and not duplicate,
                       "value": None, "label": "posizione nuova"},
    }
    ready = bool(pose is not None and not blocking and not duplicate)
    if ready:
        hint = "Perfetto: resta fermo, scatto automatico in arrivo."
    elif ENOUGH_HIGH_REASON in soft:
        hint = "Abbastanza foto dall'alto: abbassa il telefono quasi a filo del tavolo e continua il giro."
    elif duplicate:
        hint = session.coverage.next_hint or "Spostati ancora attorno all'oggetto."
    elif len(ids) < 2:
        hint = "Inquadra almeno due marker per intero."
    elif blocking:
        hint = blocking[0].capitalize() + "."
    else:
        hint = "Tieni fermo il telefono e inquadra tutto il tappetino."
    return {
        "ready": ready,
        "checks": checks,
        "hint": hint,
        "pose": pose.model_dump() if pose else None,
        "reasons": blocking,
    }


@router.get("/sessions/{sid}/frames")
async def list_frames(sid: str, x_scan_token: str | None = Header(None)):
    try:
        session = _auth(sid, x_scan_token)
        return {"frames": [f.model_dump() for f in session.frames]}
    except ScanError as exc:
        return _fail(exc)


@router.get("/sessions/{sid}/frames/{filename}")
async def get_frame_image(sid: str, filename: str, x_scan_token: str | None = Header(None),
                          thumb: int = Query(0, ge=0, le=800)):
    try:
        _auth(sid, x_scan_token)
        path = store().frame_file(sid, filename)      # nome validato: niente path traversal
        if not path.exists():
            raise ScanError(404, "frame_not_found", "Fotogramma non trovato.", "")
        if thumb:
            # le miniature della galleria: 20 foto intere da ~1 MB l'una erano inutili
            return Response(await run_in_threadpool(_thumbnail, path, thumb),
                            media_type="image/jpeg")
        return FileResponse(path, media_type="image/jpeg")
    except ScanError as exc:
        return _fail(exc)


def _thumbnail(path: Path, size: int) -> bytes:
    import io
    from PIL import Image
    with Image.open(path) as image:
        image.thumbnail((size, size))
        out = io.BytesIO()
        image.convert("RGB").save(out, "JPEG", quality=80)
        return out.getvalue()


@router.patch("/sessions/{sid}/frames/{frame_id}")
async def patch_frame(sid: str, frame_id: str, patch: FramePatch,
                      x_scan_token: str | None = Header(None)):
    try:
        _auth(sid, x_scan_token)

        def apply_patch(session):
            for frame in session.frames:
                if frame.frame_id == frame_id:
                    if patch.state is not None:
                        frame.state = patch.state
                    if patch.mask_edits is not None:
                        frame.mask_edits = patch.mask_edits
                    session.coverage = update_coverage(session)
                    return frame
            raise ScanError(404, "frame_not_found", "Fotogramma non trovato.", "")

        _, frame = store().mutate(sid, apply_patch)
        return frame.model_dump()
    except ScanError as exc:
        return _fail(exc)


PHASE_LABELS = {"calibrazione": (0.00, 0.10), "segmentazione": (0.10, 0.55),
                "hull_coarse": (0.55, 0.75), "hull_fine": (0.75, 0.92),
                "mesh": (0.92, 1.00)}


def _reconstruct(session, options: ScanReconstructOptions, report=None):
    """Girata in threadpool: è la parte pesante di tutta la funzionalità."""
    from .visual_hull import HullError, reconstruct as run_hull
    spec = load_mat_spec()

    def phase(name, value=0.0):
        if report:
            start, end = PHASE_LABELS.get(name, (0.0, 1.0))
            report(name, start + (end - start) * max(0.0, min(1.0, value)))

    phase("calibrazione")
    refine_calibration(session, store(), spec)      # focale vera dalle viste raccolte
    phase("segmentazione")
    frames, rejected = usable_frames(session, store(), spec,
                                     progress=lambda p: phase("segmentazione", p))
    if len(frames) < 2:
        raise ScanError(422, "not_enough_views",
                        f"Solo {len(frames)} foto utilizzabili: ne servono almeno due.",
                        session.coverage.next_hint or "Scatta altre foto girando attorno all'oggetto.")
    scale = session.mat_scale_factor or 1.0
    allowed_outliers = allowed_outlier_views(options.consensus, len(frames))
    try:
        hull = run_hull(frames, spec, voxel_coarse_mm=options.voxel_coarse_mm,
                        voxel_fine_mm=options.voxel_fine_mm,
                        max_outlier_views=allowed_outliers,
                        max_height_mm=options.max_height_mm,
                        memory_budget_mb=options.memory_budget_mb,
                        progress=phase)
    except HullError as exc:
        raise ScanError(422, exc.code, exc.message, exc.hint) from exc

    sizes = [(f.get("width") or 0, f.get("height") or 0) for f in frames]
    frame_size = max(sizes, key=lambda wh: max(wh)) if any(max(s) for s in sizes) else (0, 0)
    elevations = [f["elevation_deg"] for f in frames]
    poses = [(f["azimuth_deg"], f["elevation_deg"]) for f in frames]
    from .scan_quality import coverage as coverage_of
    info = coverage_of(poses)
    dropped = len(hull.dropped_views)
    excluded = (len(rejected) + dropped) / max(1, len(rejected) + len(frames))
    tolerance_raw = height_uncertainty_mm(
        hull.footprint_mm, min(elevations) if elevations else 0.0)
    tolerance = round(tolerance_raw * scale, 1) if tolerance_raw is not None else None
    # la scala di stampa moltiplica tutte le misure: va applicata ai millimetri finali
    footprint = [[round(x * scale, 3), round(y * scale, 3)] for x, y in hull.footprint_mm]
    if abs(scale - 1.0) > 1e-12:
        # Anche i file scaricati devono avere le stesse dimensioni mostrate nel
        # riepilogo e usate dal generatore del bin.
        hull.mesh.apply_scale(scale)
    return hull, {
        "status": "done", "phase": "completata", "progress": 1.0,
        "bbox_mm": [round(v * scale, 2) for v in hull.bbox_mm],
        "height_mm": round(hull.height_mm * scale, 2),
        "volume_cm3": round(hull.volume_cm3 * scale ** 3, 2),
        "surface_area_cm2": round(hull.surface_area_cm2 * scale ** 2, 2),
        "watertight": hull.watertight,
        "voxel_size_mm": round(hull.voxel_mm * scale, 4),
        "coverage_score": info["coverage_score"],
        # la soglia di riferimento è quella davvero applicata agli scatti, che
        # dipende dalla loro risoluzione
        "confidence_score": confidence(
            info["coverage_score"], [f["reprojection_error_px"] for f in frames], excluded,
            reproj_limit=reprojection_limit(*frame_size)),
        "height_tolerance_mm": tolerance,
        "footprint_mm": footprint,
        "warnings": ([f"{dropped} foto escluse perché incoerenti con le altre: la posizione "
                      "della fotocamera era stimata male. Se succede spesso, inquadra più "
                      "marker nelle viste basse."] if dropped else [])
                    + warnings_for(info, min(elevations) if elevations else None,
                                   tolerance, len(frames) - dropped),
    }


@router.post("/sessions/{sid}/reconstruct")
async def reconstruct_session(sid: str, options: ScanReconstructOptions | None = None,
                              x_scan_token: str | None = Header(None)):
    """Avvia la ricostruzione e risponde subito.

    Prima l'elaborazione avveniva dentro la richiesta: su venti scatti a piena
    risoluzione dura minuti, e restare appesi a una singola risposta HTTP così a
    lungo significa dipendere dai timeout del proxy e del browser. Se quella
    risposta si perde, l'interfaccia resta bloccata su «ricostruzione in corso»
    anche a lavoro concluso — che è esattamente quello che succedeva. Ora lo stato
    e l'avanzamento si leggono dalla sessione, che il desktop già interroga.
    """
    import asyncio
    try:
        _auth(sid, x_scan_token)

        def start(current):
            if current.reconstruction.status == "running":
                raise ScanError(409, "already_running", "Ricostruzione già in corso.",
                                "Attendi che finisca: l'avanzamento si aggiorna da solo.")
            current.state = "reconstructing"
            current.reconstruction = current.reconstruction.model_copy(update={
                "status": "running", "phase": "avvio", "progress": 0.0, "error": None})

        session, _ = store().mutate(sid, start)
        chosen = options or ScanReconstructOptions()
        asyncio.get_running_loop().create_task(_run_reconstruction(sid, session, chosen))
        return store().public(session).model_dump()
    except ScanError as exc:
        return _fail(exc)


async def _run_reconstruction(sid: str, session, options: ScanReconstructOptions):
    """Elaborazione in background; l'esito finisce nella sessione su disco."""
    import time
    last = [0.0]

    def report(phase_name, value):
        # scrivere a ogni chiamata martellerebbe il disco: basta un aggiornamento
        # ogni paio di secondi perché l'avanzamento sembri continuo
        now = time.monotonic()
        if now - last[0] < 2.0 and value < 1.0:
            return
        last[0] = now

        def touch(current):
            current.reconstruction = current.reconstruction.model_copy(update={
                "phase": phase_name, "progress": round(float(value), 3)})

        try:
            store().mutate(sid, touch)
        except ScanError:
            pass

    try:
        hull, summary = await run_in_threadpool(_reconstruct, session, options, report)
        # dentro il try: se la scrittura dei file fallisce, la sessione non deve
        # restare «in corso» per sempre
        await run_in_threadpool(_write_scan_files, sid, hull)
    except ScanError as exc:
        def fail(current):
            current.state = "capturing"
            current.reconstruction = current.reconstruction.model_copy(update={
                "status": "failed", "phase": "", "progress": 0.0,
                "error": {"code": exc.code, "message": exc.message, "hint": exc.hint}})

        try:
            store().mutate(sid, fail)
        except ScanError:
            pass
        return
    except Exception:
        log = __import__("logging").getLogger("uvicorn.error")
        log.exception("ricostruzione non riuscita")

        def crash(current):
            current.state = "capturing"
            current.reconstruction = current.reconstruction.model_copy(update={
                "status": "failed", "phase": "", "progress": 0.0,
                "error": {"code": "internal_error", "message": "Ricostruzione non riuscita.",
                          "hint": "Riprova; i dettagli sono nel log del server."}})

        try:
            store().mutate(sid, crash)
        except ScanError:
            pass
        return

    def finish(current):
        # La calibrazione affinata e le pose ricalcolate valevano solo per questa
        # elaborazione: senza riportarle, la sessione su disco teneva la focale
        # stimata e gli errori provvisori, e gli scatti successivi ripartivano da lì.
        current.intrinsics = session.intrinsics
        refined = {f.frame_id: f for f in session.frames}
        for frame in current.frames:
            source = refined.get(frame.frame_id)
            if source is None:
                continue
            frame.pose = source.pose
            frame.quality.reasons = source.quality.reasons
            if frame.state != "excluded":          # scelta dell'utente: non si tocca
                frame.state = source.state
        current.reconstruction = current.reconstruction.model_copy(update=summary)
        current.reconstruction.error = None
        current.state = "ready"
        current.coverage = update_coverage(current)

    try:
        store().mutate(sid, finish)
    except ScanError:
        pass


def _write_scan_files(sid: str, hull):
    for name, kind in (("scan.glb", "glb"), ("scan.stl", "stl")):
        (store()._dir(sid) / name).write_bytes(hull.mesh.export(file_type=kind))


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
