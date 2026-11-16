from typing import Literal
from pydantic import BaseModel, Field, model_validator

Point = tuple[float, float]


class MaskEdit(BaseModel):
    x_mm: float
    y_mm: float
    radius_mm: float = Field(3, gt=0, le=30)
    mode: Literal["add", "erase"]


ShapeMode = Literal["raw", "hull", "min-rect", "rounded-rect", "symmetrised"]


class AnalyzeOptions(BaseModel):
    corners: list[Point] | None = Field(None, min_length=4, max_length=4)
    distance_mm: float = Field(600, ge=100, le=5000)
    focal_35mm: float | None = Field(None, gt=3, lt=200)
    object_height_mm: float = Field(0, ge=0, le=500)
    parallax_enabled: bool = True
    shadow_sensitivity: float = Field(0.5, ge=0, le=1)
    simplify_mm: float = Field(0.3, ge=0, le=3)
    smooth: bool = False
    shape_mode: ShapeMode = "raw"
    corner_radius_mm: float = Field(3, ge=0, le=30)
    # correzioni del pennello già fatte: rianalizzando la stessa foto (per esempio
    # cambiando la sensibilità) andavano perse senza avviso
    mask_edits: list[MaskEdit] = Field(default_factory=list, max_length=5000)


class BinParams(BaseModel):
    grid_x: int = Field(1, ge=1, le=12)
    grid_y: int = Field(1, ge=1, le=12)
    height_z: int = Field(3, ge=1, le=20)
    clearance_mm: float = Field(0.5, ge=0, le=3)
    top_extra_mm: float = Field(0, ge=0, le=10)
    cavity_count: int = Field(1, ge=1, le=6)
    cavity_layout: Literal["auto", "row", "column"] = "auto"
    pocket_depth_mm: float | None = Field(None, ge=1, le=130)
    floor_z_mm: float = Field(5.95, ge=5.95)
    rim_chamfer_mm: float = Field(1.2, ge=0, le=4)
    magnets: bool = True
    screws: bool = False
    magnet_chamfer: bool = False
    stacking_lip: bool = False
    lite_base: bool = False
    rest_pads: Literal["none", "corners", "perimeter", "rib"] = "none"
    pad_size_mm: float = Field(12, ge=2, le=50)
    pad_height_mm: float = Field(4, ge=0, le=30)
    finger_scallops: Literal["none", "long", "short", "both"] = "none"
    # misure da dito: indice ~19 mm di larghezza
    scallop_radius_mm: float = Field(11, ge=2, le=40)
    scallop_depth_mm: float = Field(9, ge=0, le=40)
    scallop_width_mm: float = Field(24, ge=8, le=150)
    through_hole_mm: float = Field(0, ge=0, le=50)
    label_tab: Literal["none", "left", "right", "full"] = "none"
    label_height_mm: float = Field(8, ge=2, le=30)
    label_depth_mm: float = Field(2, ge=0.5, le=8)
    embossed_text: str = Field("", max_length=40)
    text_depth_mm: float = Field(0.6, ge=0.2, le=2)
    filename_prefix: str = Field("gridfinity_photo", pattern=r"^[A-Za-z0-9_.-]+$")
    # rialzo del fondo sotto le parti sollevate dell'oggetto (dalla foto di profilo)
    raised_floor_mm: float = Field(0, ge=0, le=60)

    @model_validator(mode="after")
    def dimensions(self):
        if self.floor_z_mm >= self.height_z * 7:
            raise ValueError("Il pavimento della tasca deve essere sotto la sommità.")
        return self


class GenerateRequest(BaseModel):
    outline_mm: list[Point] = Field(min_length=3, max_length=20000)
    params: BinParams
    raised_zones_mm: list[list[Point]] = Field(default_factory=list, max_length=20)


class ProfileOptions(BaseModel):
    outline_mm: list[Point] = Field(min_length=3, max_length=20000)
    flip: bool = False


class ZonesRequest(BaseModel):
    outline_mm: list[Point] = Field(min_length=3, max_length=20000)
    ranges_mm: list[tuple[float, float]] = Field(default_factory=list, max_length=20)
    flip: bool = False


class RefineRequest(BaseModel):
    analysis_id: str
    edits: list[MaskEdit] = Field(default_factory=list, max_length=5000)
    simplify_mm: float = Field(0.3, ge=0, le=3)
    # Forma e levigatura agiscono sul contorno, non sulla maschera: si ricalcolano
    # dalla maschera già in memoria, senza ricaricare e rianalizzare la foto (~3 s).
    shape_mode: ShapeMode | None = None
    smooth: bool | None = None
    corner_radius_mm: float | None = Field(None, ge=0, le=30)


class RecipeImport(BaseModel):
    recipe_json: dict
