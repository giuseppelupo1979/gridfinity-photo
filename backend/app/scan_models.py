"""Modelli dati della scansione 3D guidata da smartphone.

Separati da models.py per non gonfiare i modelli del flusso "foto singola",
che resta invariato.
"""
from typing import Literal
from pydantic import BaseModel, Field

MatMode = Literal["aruco"]
SessionState = Literal["created", "paired", "capturing", "reconstructing", "ready", "cancelled"]
FrameState = Literal["accepted", "rejected", "excluded"]


class ScanLimits(BaseModel):
    """Limiti configurabili, esposti al client così la pagina mobile può adeguarsi."""
    max_frames: int = 20
    # Un iPhone recente scatta a 48 megapixel: rifiutare a 12 significava rifiutare
    # ogni foto. Il server ora ridimensiona invece di respingere, e i limiti servono
    # solo a fermare invii assurdi.
    max_file_bytes: int = 30 * 1024 * 1024
    max_pixels: int = 60_000_000
    store_long_side_px: int = 2400     # oltre non migliora la posa, e costa RAM
    min_short_side_px: int = 700
    session_ttl_s: int = 1800          # 30 min di inattività
    data_ttl_s: int = 86400            # cancellazione dati dopo 24 h
    # la creazione di una sessione non richiede password (sul VPS /api/scan/* è
    # esente dalla Basic Auth): senza tetto chiunque potrebbe riempire il disco
    max_active_sessions: int = 30


class ScanSessionCreate(BaseModel):
    mat_mode: MatMode = "aruco"
    note: str = Field("", max_length=120)


class ScanFrameQuality(BaseModel):
    sharpness: float = 0.0             # varianza del laplaciano
    exposure_clipped: float = 0.0      # frazione di pixel bruciati
    width: int = 0
    height: int = 0
    reasons: list[str] = []            # motivi di rifiuto, in italiano, per l'utente


class CameraIntrinsics(BaseModel):
    fx: float
    fy: float
    cx: float
    cy: float
    # Dimensioni dell'immagine da cui questi valori sono stati ricavati: senza,
    # non si può sapere a quale scala e orientamento si riferiscono, e applicarli
    # a un fotogramma diverso sposta il centro ottico di centinaia di pixel.
    ref_width: int = 0
    ref_height: int = 0
    dist: list[float] = []
    source: Literal["exif", "exif_refined", "planar_refined", "fallback_fov"] = "fallback_fov"
    reduced_accuracy: bool = True


class CameraPose(BaseModel):
    rvec: list[float]
    tvec: list[float]
    reprojection_error_px: float
    azimuth_deg: float                 # 0 = +X del tappetino, antiorario
    elevation_deg: float               # 0 = a filo del piano, 90 = a picco
    distance_mm: float
    markers_used: int = 0


class ScanFrameMetadata(BaseModel):
    frame_id: str
    filename: str
    state: FrameState = "accepted"
    quality: ScanFrameQuality = ScanFrameQuality()
    pose: CameraPose | None = None
    mask_edits: list[dict] = []        # correzioni manuali in coordinate immagine
    focal_35mm: float | None = None    # dall'EXIF, quando la fotocamera la scrive
    created_at: float = 0.0


class MissingView(BaseModel):
    azimuth_deg: float
    elevation_deg: float
    reason: str
    priority: int = 1                  # 1 = più urgente


class ScanCoverage(BaseModel):
    azimuth_sectors: int = 12
    covered_sectors: list[int] = []
    elevation_bands: list[int] = []
    largest_gap_deg: float = 360.0
    coverage_score: float = 0.0
    missing_views: list[MissingView] = []
    next_hint: str = ""                # istruzione in italiano per il telefono


class ScanReconstructOptions(BaseModel):
    voxel_coarse_mm: float = Field(2.0, ge=0.5, le=6.0)
    voxel_fine_mm: float = Field(1.0, ge=0.4, le=3.0)
    consensus: float = Field(0.9, ge=0.5, le=1.0)
    max_height_mm: float = Field(200, ge=10, le=400)
    memory_budget_mb: int = Field(512, ge=64, le=4096)


class ScanReconstruction(BaseModel):
    status: Literal["idle", "running", "done", "failed", "cancelled"] = "idle"
    phase: str = ""
    progress: float = 0.0
    bbox_mm: list[float] | None = None
    height_mm: float | None = None
    volume_cm3: float | None = None
    surface_area_cm2: float | None = None
    watertight: bool | None = None
    voxel_size_mm: float | None = None
    coverage_score: float | None = None
    confidence_score: float | None = None
    height_tolerance_mm: float | None = None
    footprint_mm: list[list[float]] | None = None
    warnings: list[str] = []
    error: dict | None = None


class ScanSession(BaseModel):
    id: str
    state: SessionState = "created"
    mat_mode: MatMode = "aruco"
    created_at: float
    updated_at: float
    expires_at: float
    paired: bool = False
    mat_scale_factor: float = 1.0
    # cresce sempre: un nome di file riusato dopo un'eliminazione farebbe mostrare
    # al desktop la miniatura vecchia, rimasta in cache sotto quel nome
    frame_counter: int = 0
    intrinsics: CameraIntrinsics | None = None
    frames: list[ScanFrameMetadata] = []
    coverage: ScanCoverage = ScanCoverage()
    reconstruction: ScanReconstruction = ScanReconstruction()
    note: str = ""


class ScanSessionPublic(BaseModel):
    """Vista restituita ai client: il token non compare mai."""
    id: str
    state: SessionState
    mat_mode: MatMode
    paired: bool
    expires_at: float
    frames: list[ScanFrameMetadata]
    coverage: ScanCoverage
    reconstruction: ScanReconstruction
    limits: ScanLimits = ScanLimits()


class PairRequest(BaseModel):
    token: str = Field(min_length=16, max_length=128)


class MatScaleRequest(BaseModel):
    """Lunghezza reale del segmento di verifica, misurata col righello dall'utente:
    è l'unico modo di conoscere la scala di stampa (v. camera_pose.scale_from_ruler)."""
    measured_mm: float = Field(gt=0, le=300)


class FramePatch(BaseModel):
    state: Literal["accepted", "excluded"] | None = None
    mask_edits: list[dict] | None = None
