import io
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
    assert result["parallax_scale"] == pytest.approx((600-30)/600)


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

