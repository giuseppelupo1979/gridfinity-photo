"""API della scansione 3D. Router separato per non gonfiare main.py.

Il token non passa mai in querystring: uvicorn logga path e query di ogni
richiesta. Viaggia nel fragment dell'URL del QR (che il browser non invia al
server) e poi nell'header X-Scan-Token.
"""
import json
from pathlib import Path
from fastapi import APIRouter, File, Form, Header, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from .camera_pose import PoseError, scale_from_ruler
from .scan_models import FramePatch, MatScaleRequest, PairRequest, ScanSessionCreate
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
    base = str(request.base_url).rstrip("/")
    return {"session": store().public(session).model_dump(),
            "token": token,
            # token nel fragment: non finisce nei log del server né nel Referer
            "mobile_url": f"{base}/?scan={session.id}#t={token}",
            "expires_at": session.expires_at}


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
            frame_id = str(json.loads(meta).get("frame_id") or "")
        except json.JSONDecodeError:
            raise ScanError(422, "invalid_metadata", "Metadati dello scatto non validi.", "")
        if not frame_id:
            raise ScanError(422, "invalid_metadata", "Manca l'identificativo dello scatto.",
                            "Riprova a scattare.")
        data = await image.read()
        frame = store().add_frame(session, frame_id, data)
        session.state = "capturing"
        store().save(session)
        return {"frame": frame.model_dump(), "session": store().public(session).model_dump()}
    except ScanError as exc:
        return _fail(exc)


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


@router.get("/qr/{sid}.svg")
async def qr_svg(sid: str, request: Request, x_scan_token: str | None = Header(None)):
    """QR generato dal server: nessuna libreria QR nel bundle, nessuna CDN."""
    import io as _io
    import segno
    try:
        _auth(sid, x_scan_token)
    except ScanError as exc:
        return _fail(exc)
    base = str(request.base_url).rstrip("/")
    buf = _io.BytesIO()        # segno serializza l'SVG in byte, non in testo
    segno.make(f"{base}/?scan={sid}#t={x_scan_token}", error="m").save(
        buf, kind="svg", scale=6, border=2, dark="#172126", light="#ffffff")
    return Response(buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "no-store"})
