import io, json
import cv2, numpy as np, pytest
from PIL import Image
from shapely.geometry import Polygon
from backend.app.image_pipeline import analyze_bytes, exif_distance
from backend.app.models import AnalyzeOptions


def synthetic(perspective=False):
    # A4 at 5 px/mm with an 80 x 40 mm centered dark rectangle.
    sheet=np.full((1485,1050,3),245,np.uint8)
    cv2.rectangle(sheet,(325,642),(725,842),(30,70,130),-1)
    canvas=np.full((1800,1400,3),45,np.uint8)
    if perspective:
        src=np.float32([[0,0],[1049,0],[1049,1484],[0,1484]])
        dst=np.float32([[170,170],[1220,100],[1280,1670],[100,1600]])
        h=cv2.getPerspectiveTransform(src,dst); canvas=cv2.warpPerspective(sheet,h,(1400,1800),borderValue=(45,45,45))
        corners=dst.tolist()
    else:
        canvas[150:1635,175:1225]=sheet; corners=[[175,150],[1224,150],[1224,1634],[175,1634]]
    ok,data=cv2.imencode(".png",canvas); assert ok
    return data.tobytes(),corners


def synthetic_jpeg_with_exif(focal_35mm=28):
    """Come synthetic(), ma JPEG con FocalLengthIn35mmFilm nella sub-IFD Exif:
    è dove lo scrivono le fotocamere dei telefoni, e attiva il calcolo EXIF della distanza."""
    data,corners=synthetic(False)
    im=Image.open(io.BytesIO(data)).convert("RGB")
    exif=Image.Exif(); exif.get_ifd(0x8769)[41989]=focal_35mm
    buf=io.BytesIO(); im.save(buf,"JPEG",quality=95,exif=exif)
    return buf.getvalue(),corners


@pytest.mark.parametrize("perspective,tolerance",[(False,.5),(True,.8)])
def test_known_rectangle(perspective,tolerance):
    data,corners=synthetic(perspective)
    result=analyze_bytes(data,AnalyzeOptions(corners=corners,parallax_enabled=False,shadow_sensitivity=0))
    dims=sorted(result["bbox_mm"])
    assert abs(dims[0]-40)<=tolerance
    assert abs(dims[1]-80)<=tolerance


def test_parallax_factor():
    data,corners=synthetic(False)
    result=analyze_bytes(data,AnalyzeOptions(corners=corners,distance_mm=600,object_height_mm=30))
    # la prospettiva si corregge a metà altezza: lì di solito l'oggetto è più largo
    assert result["parallax_scale"] == pytest.approx((600-15)/600)


def test_outline_not_mirrored():
    # rettangolo con sporgenza 20x20 mm sul lato alto della foto, spostata a sinistra
    sheet=np.full((1485,1050,3),245,np.uint8)
    cv2.rectangle(sheet,(325,642),(725,842),(30,70,130),-1)
    cv2.rectangle(sheet,(375,542),(475,642),(30,70,130),-1)
    canvas=np.full((1800,1400,3),45,np.uint8)
    canvas[150:1635,175:1225]=sheet
    ok,data=cv2.imencode(".png",canvas); assert ok
    corners=[[175,150],[1224,150],[1224,1634],[175,1634]]
    r=analyze_bytes(data,AnalyzeOptions(corners=corners,parallax_enabled=False,shadow_sensitivity=0))
    poly=Polygon(r["outline_mm"])
    maxy=poly.bounds[3]
    xs=[x for x,y in r["outline_mm"] if y>maxy-5]
    # con y del modello verso l'alto, il bordo più alto è la sporgenza (stretta, a sinistra);
    # con la specchiatura sarebbe il lato lungo pieno del rettangolo (centrato)
    assert max(xs)-min(xs)<30
    assert np.mean(xs)<poly.centroid.x-5


def test_analyze_response_is_json_serialisable_with_exif():
    # Regressione: con l'EXIF la distanza usciva da np.linalg.norm come numpy.float32,
    # che FastAPI non sa serializzare -> 500 su ogni foto scattata col telefono.
    data,corners=synthetic_jpeg_with_exif()
    result=analyze_bytes(data,AnalyzeOptions(corners=corners,object_height_mm=30,shadow_sensitivity=0))
    assert result["exif"]=={"focal_35mm":28.0}, "EXIF non letto: il test non copre il ramo che regredisce"
    assert result["parallax_scale"]<1, "parallasse non applicata: distanza EXIF non usata"
    json.dumps(result)  # solleva TypeError su qualsiasi scalare numpy rimasto
    for key in ("distance_mm","parallax_scale","area_mm2","mm_per_px"):
        assert type(result[key]) is float, f"{key} non è un float Python: {type(result[key])}"


def test_declared_focal_survives_client_side_resize():
    data, corners = synthetic()
    result = analyze_bytes(
        data,
        AnalyzeOptions(corners=corners, focal_35mm=26, object_height_mm=30,
                       shadow_sensitivity=0),
    )
    assert result["exif"] == {"focal_35mm": 26.0}
    assert result["parallax_scale"]<1, "parallasse non applicata: distanza EXIF non usata"


def test_corners_require_four():
    with pytest.raises(ValueError):
        AnalyzeOptions(corners=[[0,0],[1,0],[1,1]])


def test_exif_distance_scales_with_sheet_width():
    im=Image.new("RGB",(400,300),(200,200,200))
    ex=Image.Exif(); ex[41989]=28
    buf=io.BytesIO(); im.save(buf,"JPEG",exif=ex)
    d_port,info=exif_distance(buf.getvalue(),4000,1000,210,600)
    d_land,_=exif_distance(buf.getvalue(),4000,1000,297,600)
    assert info=={"focal_35mm":28.0}
    assert d_land==pytest.approx(d_port*297/210)
    d_fallback,info2=exif_distance(b"not an image",4000,1000,210,600)
    assert d_fallback==600 and info2=={}


def test_preview_draws_the_real_outline():
    """L'anteprima mostrava solo il bordo della maschera, che non cambia con
    levigatura, modalità forma o semplificazione: attivare «levigatura contorno»
    non produceva alcuna differenza visibile e sembrava un comando inerte."""
    import base64
    from PIL import Image
    from backend.app.image_pipeline import outline_from_mask, preview

    mask = np.zeros((600, 900), np.uint8)
    cv2.rectangle(mask, (200, 150), (700, 450), 255, -1)
    rng = np.random.default_rng(0)
    for _ in range(120):                       # bordo frastagliato, come una sagoma vera
        x, y = rng.integers(200, 700), rng.choice([150, 450])
        cv2.circle(mask, (int(x), int(y)), int(rng.integers(4, 12)),
                   255 if rng.random() < .5 else 0, -1)
    rectified = np.full((600, 900, 3), 240, np.uint8)
    rectified[mask > 0] = (40, 40, 60)

    def rendered(**kwargs):
        outline = outline_from_mask(mask, simplify=0.3, **kwargs)
        png = preview(rectified, mask, outline)
        return np.asarray(Image.open(io.BytesIO(base64.b64decode(png))).convert("RGB")), outline

    plain, outline = rendered(smooth=False)
    smoothed, _ = rendered(smooth=True)
    changed = int((np.abs(plain.astype(int) - smoothed.astype(int)).sum(axis=2) > 10).sum())
    assert changed > 200, "la levigatura non si vede nell'anteprima"

    # il contorno va disegnato dove sta l'oggetto: se la conversione da mm a pixel
    # sbagliasse segno o origine, la linea finirebbe fuori dall'immagine
    height, width = plain.shape[:2]
    scale = width / rectified.shape[1]
    drawn = np.array([[x / 0.1 * scale, -y / 0.1 * scale] for x, y in outline])
    assert (drawn[:, 0] >= 0).all() and (drawn[:, 0] < width).all()
    assert (drawn[:, 1] >= 0).all() and (drawn[:, 1] < height).all()
    marked = (np.abs(plain.astype(int) - np.asarray(
        Image.fromarray(rectified).resize((width, height))).astype(int)).sum(axis=2) > 30)
    ys, xs = np.nonzero(marked)
    assert xs.min() < width * 0.35 and xs.max() > width * 0.65, \
        "il contorno disegnato non copre l'oggetto"
