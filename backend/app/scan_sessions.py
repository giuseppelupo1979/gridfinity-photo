"""Storage su disco delle sessioni di scansione.

Le analisi del flusso "foto singola" vivono in un FIFO da 8 voci in RAM: qui
non basterebbe, perché una sessione tiene fino a 20 JPEG ad alta risoluzione e
deve sopravvivere a un riavvio del server. Ogni sessione è una directory sotto
jobs/scans/ con session.json scritto atomicamente.
"""
import hashlib, io, json, os, re, secrets, shutil, threading, time, uuid
from pathlib import Path
from typing import Callable, TypeVar
from PIL import Image, ImageOps
from .scan_models import (ScanFrameMetadata, ScanFrameQuality, ScanLimits,
                          ScanSession, ScanSessionPublic)

ID_RE = re.compile(r"^[0-9a-f]{32}$")
T = TypeVar("T")


class ScanError(Exception):
    """Errore con la forma {code, message, hint} usata da tutta l'API."""
    def __init__(self, status, code, message, hint=""):
        self.status, self.code, self.message, self.hint = status, code, message, hint
        super().__init__(message)


def _atomic_write(path: Path, text: str):
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)          # rename atomico: nessun session.json a metà


def normalise_image(data: bytes, limits: ScanLimits):
    """Valida davvero l'immagine decodificandola (l'estensione non è una prova) e
    applica l'orientamento EXIF: cv2.imdecode lo ignora e i JPEG dei telefoni
    arrivano ruotati."""
    if len(data) > limits.max_file_bytes:
        raise ScanError(413, "frame_too_large",
                        f"Immagine troppo grande ({len(data)//1024} kB).",
                        f"Il limite è {limits.max_file_bytes//1024//1024} MB per scatto.")
    try:
        img = Image.open(io.BytesIO(data))
        img.verify()                                  # verify() invalida l'oggetto
        img = Image.open(io.BytesIO(data))
        if img.format not in ("JPEG", "PNG"):
            raise ValueError(f"formato {img.format}")
        img = ImageOps.exif_transpose(img).convert("RGB")
    except ScanError:
        raise
    except Exception as exc:
        raise ScanError(415, "invalid_image", "Il file inviato non è un'immagine valida.",
                        "Usa una foto JPEG o PNG scattata dalla fotocamera.") from exc
    w, h = img.size
    if w * h > limits.max_pixels:
        raise ScanError(413, "frame_too_large", f"Immagine da {w}×{h} pixel: troppo grande.",
                        f"Il limite è {limits.max_pixels//1_000_000} megapixel.")
    focal_35mm = read_focal_35mm(data)      # va letta prima: la ricodifica perde l'EXIF

    # Ridimensiona invece di rifiutare: oltre ~2400 px di lato lungo la posa non
    # migliora, mentre la memoria e il tempo di elaborazione crescono col quadrato.
    # Il client di norma riduce già, ma un invio diretto non deve fallire per questo.
    longest = max(w, h)
    if longest > limits.store_long_side_px:
        scale = limits.store_long_side_px / longest
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                         Image.LANCZOS)
        w, h = img.size
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue(), w, h, focal_35mm


def read_focal_35mm(data: bytes):
    """Focale equivalente 35 mm dall'EXIF. Vale molto: dà la lunghezza focale della
    fotocamera senza doverla stimare dalle sole viste planari, dove è mal
    condizionata. Sta nella sub-IFD Exif, non in IFD0."""
    try:
        exif = Image.open(io.BytesIO(data)).getexif()
        value = exif.get(41989) or exif.get_ifd(0x8769).get(41989)
        return float(value) if value else None
    except Exception:
        return None


class ScanStore:
    def __init__(self, root: Path, limits: ScanLimits | None = None):
        self.root = root
        self.limits = limits or ScanLimits()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    # ---------------- percorsi (costruiti dal server: mai dai dati del client)

    def _dir(self, sid: str) -> Path:
        if not ID_RE.match(sid or ""):
            raise ScanError(404, "session_not_found", "Sessione non trovata.",
                            "Ricarica la pagina e avvia una nuova scansione.")
        return self.root / sid

    def frames_dir(self, sid: str) -> Path:
        return self._dir(sid) / "frames"

    def frame_file(self, sid: str, filename: str) -> Path:
        if not re.match(r"^frame_\d{3}\.jpg$", filename or ""):
            raise ScanError(404, "frame_not_found", "Fotogramma non trovato.", "")
        return self.frames_dir(sid) / filename

    # ---------------- ciclo di vita

    def create(self, mat_mode="aruco", note="") -> tuple[ScanSession, str]:
        self.cleanup()
        if self.active_count() >= self.limits.max_active_sessions:
            raise ScanError(429, "too_many_sessions", "Troppe scansioni aperte su questo server.",
                            "Chiudi quelle inutilizzate con «Annulla» o riprova fra mezz'ora.")
        token = secrets.token_urlsafe(32)                   # 256 bit
        now = time.time()
        sid = uuid.uuid4().hex
        session = ScanSession(id=sid, mat_mode=mat_mode, note=note, created_at=now,
                              updated_at=now, expires_at=now + self.limits.session_ttl_s)
        with self._lock:
            self.frames_dir(sid).mkdir(parents=True, exist_ok=True)
            self._persist(session, token_hash=hashlib.sha256(token.encode()).hexdigest())
        return session, token

    def _persist(self, session: ScanSession, token_hash: str | None = None):
        path = self._dir(session.id) / "session.json"
        payload = session.model_dump()
        if token_hash is None:
            token_hash = json.loads(path.read_text(encoding="utf-8"))["token_hash"]
        payload["token_hash"] = token_hash                  # in chiaro non serve a nessuno
        _atomic_write(path, json.dumps(payload, indent=1, sort_keys=True))

    def _load(self, sid: str) -> tuple[ScanSession, str]:
        path = self._dir(sid) / "session.json"
        if not path.exists():
            raise ScanError(404, "session_not_found", "Sessione non trovata o già cancellata.",
                            "Avvia una nuova scansione dal computer.")
        raw = json.loads(path.read_text(encoding="utf-8"))
        return ScanSession.model_validate(raw), raw["token_hash"]

    def authorize(self, sid: str, token: str) -> ScanSession:
        with self._lock:
            session, token_hash = self._load(sid)
            given = hashlib.sha256((token or "").encode()).hexdigest()
            if not secrets.compare_digest(given, token_hash):
                raise ScanError(403, "invalid_token", "Codice di sessione non valido.",
                                "Inquadra di nuovo il QR mostrato sul computer.")
            if time.time() > session.expires_at:
                raise ScanError(410, "session_expired", "Sessione scaduta per inattività.",
                                "Avvia una nuova scansione dal computer.")
            return session

    def save(self, session: ScanSession):
        with self._lock:
            session.updated_at = time.time()
            session.expires_at = session.updated_at + self.limits.session_ttl_s
            self._persist(session)

    def mutate(self, sid: str, change: Callable[[ScanSession], T]) -> tuple[ScanSession, T]:
        """Aggiornamento read-modify-write atomico.

        Le richieste del telefono e del desktop possono arrivare insieme. Salvare
        una copia caricata prima del lock farebbe vincere l'ultima scrittura,
        perdendo fotogrammi o modifiche. Qui la sessione viene riletta *dentro* il
        lock e il chiamante modifica sempre la versione più recente.
        """
        with self._lock:
            current, _ = self._load(sid)
            result = change(current)
            current.updated_at = time.time()
            current.expires_at = current.updated_at + self.limits.session_ttl_s
            self._persist(current)
            return current, result

    def delete(self, sid: str):
        with self._lock:
            shutil.rmtree(self._dir(sid), ignore_errors=True)

    def _session_dirs(self):
        return [d for d in (self.root.iterdir() if self.root.exists() else [])
                if d.is_dir() and ID_RE.match(d.name)]

    def active_count(self) -> int:
        now = time.time()
        count = 0
        for d in self._session_dirs():
            try:
                raw = json.loads((d / "session.json").read_text(encoding="utf-8"))
                count += raw.get("expires_at", 0) > now
            except Exception:
                continue
        return count

    def recover_interrupted(self):
        """All'avvio nessuna ricostruzione può essere davvero in corso. Se il server
        si era fermato a metà, la sessione restava «in corso» per sempre e ogni nuovo
        tentativo riceveva 409 fino alla scadenza."""
        def interrupted(current: ScanSession):
            if current.reconstruction.status == "running":
                current.state = "capturing"
                current.reconstruction = current.reconstruction.model_copy(update={
                    "status": "failed", "phase": "", "progress": 0.0,
                    "error": {"code": "interrupted", "message": "Ricostruzione interrotta dal riavvio del server.",
                              "hint": "Premi di nuovo «Ricostruisci»."}})
        for d in self._session_dirs():
            try:
                raw = json.loads((d / "session.json").read_text(encoding="utf-8"))
                if raw.get("reconstruction", {}).get("status") == "running":
                    self.mutate(d.name, interrupted)
            except Exception:
                continue

    def cleanup(self):
        """Elimina sessioni oltre la vita dei dati o scadute da un pezzo. Gira
        all'avvio e a ogni creazione, così il disco si libera anche dopo un crash."""
        now = time.time()
        with self._lock:
            for d in self.root.iterdir() if self.root.exists() else []:
                if not d.is_dir() or not ID_RE.match(d.name):
                    continue
                try:
                    raw = json.loads((d / "session.json").read_text(encoding="utf-8"))
                    stale = (now - raw.get("created_at", 0) > self.limits.data_ttl_s
                             or now - raw.get("updated_at", 0) > self.limits.data_ttl_s)
                except Exception:
                    stale = now - d.stat().st_mtime > self.limits.data_ttl_s
                if stale:
                    shutil.rmtree(d, ignore_errors=True)

    # ---------------- fotogrammi

    def add_frame(self, session: ScanSession, frame_id: str,
                  data: bytes) -> tuple[ScanSession, ScanFrameMetadata]:
        """Idempotente su frame_id: un reinvio dopo una rete caduta non duplica."""
        with self._lock:
            current, _ = self._load(session.id)
            for existing in current.frames:
                if existing.frame_id == frame_id:
                    return current, existing
        jpeg, w, h, focal_35mm = normalise_image(data, self.limits)

        def append(current: ScanSession):
            for existing in current.frames:
                if existing.frame_id == frame_id:
                    return existing
            if len(current.frames) >= self.limits.max_frames:
                # Uno scatto rifiutato non serve a nulla e non deve occupare un posto:
                # altrimenti si arriva al limite con metà budget sprecato e non si può
                # più fotografare proprio quando mancano le viste utili.
                self._evict_unusable(current)
            if len(current.frames) >= self.limits.max_frames:
                raise ScanError(409, "too_many_frames",
                                f"Raggiunto il limite di {self.limits.max_frames} scatti validi.",
                                "Avvia la ricostruzione, oppure escludi qualche scatto "
                                "dal computer per liberare spazio.")
            filename = self._free_filename(current)
            self.frames_dir(current.id).mkdir(parents=True, exist_ok=True)
            (self.frames_dir(current.id) / filename).write_bytes(jpeg)
            meta = ScanFrameMetadata(frame_id=frame_id, filename=filename,
                                     created_at=time.time(), focal_35mm=focal_35mm,
                                     quality=ScanFrameQuality(width=w, height=h))
            current.frames.append(meta)
            return meta

        return self.mutate(session.id, append)

    def _evict_unusable(self, session: ScanSession):
        """Elimina gli scatti inutilizzabili, dal più vecchio, per fare spazio.

        Vengono rimossi solo quelli che la pipeline ha giudicato inservibili
        (rifiutati o esclusi a mano): gli accettati non si toccano mai.
        """
        discardable = [f for f in session.frames if f.state in ("rejected", "excluded")]
        for frame in sorted(discardable, key=lambda f: f.created_at):
            if len(session.frames) < self.limits.max_frames:
                break
            (self.frames_dir(session.id) / frame.filename).unlink(missing_ok=True)
            session.frames.remove(frame)

    def _free_filename(self, session: ScanSession) -> str:
        """Nome mai usato prima in questa sessione.

        Un contatore che cresce sempre, non la posizione nell'elenco: dopo
        un'eliminazione quel numero verrebbe riassegnato, e il desktop mostrerebbe
        per il nuovo scatto la miniatura del vecchio, rimasta in cache sotto lo
        stesso nome.
        """
        used = {f.filename for f in session.frames}
        while True:
            candidate = f"frame_{session.frame_counter:03d}.jpg"
            session.frame_counter += 1
            if candidate not in used:
                return candidate

    def public(self, session: ScanSession) -> ScanSessionPublic:
        return ScanSessionPublic(id=session.id, state=session.state, mat_mode=session.mat_mode,
                                 paired=session.paired, expires_at=session.expires_at,
                                 frames=session.frames, coverage=session.coverage,
                                 reconstruction=session.reconstruction, limits=self.limits)
