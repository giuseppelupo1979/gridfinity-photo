import tempfile, trimesh
from backend.app.geometry import build_mesh, export_3mf
from backend.app.models import BinParams

OUTLINE=[[-40,-20],[40,-20],[40,20],[-40,20]]


def material_at(mesh,x,y,z,s=.4):
    probe=trimesh.creation.box((s,s,s)); probe.apply_translation((x,y,z))
    return trimesh.boolean.intersection([mesh,probe],engine="manifold").volume>1e-6


def test_watertight_dimensions_and_magnets():
    p=BinParams(grid_x=3,grid_y=2,height_z=4,magnets=True,rim_chamfer_mm=0)
    mesh,stats=build_mesh(OUTLINE,p)
    assert mesh.is_watertight
    assert tuple(round(x,2) for x in mesh.extents)==(125.5,83.5,28.0)
    assert stats["magnet_holes"]==24


def test_pocket_depth_limits_cut():
    deep,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,magnets=False))
    shallow,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,magnets=False,pocket_depth_mm=8))
    assert shallow.volume>deep.volume
    assert material_at(shallow,0,0,19)      # sotto il fondo della tasca da 8 mm: pieno
    assert not material_at(deep,0,0,19)     # tasca fino a floor_z: vuoto


def test_lite_base_keeps_pocket_floor():
    m,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,magnets=False,lite_base=True,floor_z_mm=10))
    assert m.is_watertight
    assert material_at(m,0,0,9.5)           # pavimento tasca conservato
    assert not material_at(m,0,0,6.0)       # svuotamento lite sotto il pavimento


def test_label_tab_stays_in_footprint():
    m,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,magnets=False,label_tab="full"))
    assert m.extents[1]<=83.5+1e-6


def test_stacking_lip_watertight_and_above_top():
    m,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,magnets=False,stacking_lip=True))
    assert m.is_watertight
    assert m.bounds[1][2]>28+4


def test_ghost_params_now_alive():
    base,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,magnets=False))
    mag,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,magnets=True))
    cham,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,magnets=True,magnet_chamfer=True))
    assert cham.volume<mag.volume<base.volume
    narrow,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,magnets=False,finger_scallops="long",scallop_width_mm=20))
    wide,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,magnets=False,finger_scallops="long",scallop_width_mm=60))
    assert wide.volume<narrow.volume<base.volume
    txt,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,magnets=False,embossed_text="AB"))
    assert txt.is_watertight and txt.volume<base.volume
    assert tuple(round(x,2) for x in txt.extents)==tuple(round(x,2) for x in base.extents)


def test_3mf_roundtrip():
    mesh,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=3,magnets=False,rim_chamfer_mm=0))
    with tempfile.NamedTemporaryFile(suffix=".3mf") as f:
        export_3mf(mesh,f.name)
        loaded=trimesh.load(f.name,force="mesh")
        assert loaded.is_watertight
        assert loaded.extents.tolist()==mesh.extents.tolist()
        assert abs(loaded.volume-mesh.volume)<1e-3

