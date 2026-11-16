import tempfile, pytest, trimesh
from backend.app.geometry import GridTooSmall, build_mesh, export_3mf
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
    assert not material_at(m,42,21,6.0)     # piedino svuotato sotto il pavimento
    assert not material_at(m,42,21,.5)      # ...e aperto da sotto, niente camere chiuse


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


def test_two_cavities_are_both_cut():
    p=BinParams(grid_x=5,grid_y=2,height_z=4,cavity_count=2,magnets=False)
    m,_=build_mesh(OUTLINE,p)
    assert m.is_watertight
    # le due tasche stanno a ±(larghezza+4)/2 dal centro: entrambe devono essere vuote
    offset=(80+2*p.clearance_mm+4)/2
    assert not material_at(m,-offset,0,20)
    assert not material_at(m,offset,0,20)
    assert material_at(m,0,0,20)          # parete divisoria tra le due


def test_cavity_layout_controls_arrangement():
    outline_w=80+2*BinParams().clearance_mm
    outline_d=40+2*BinParams().clearance_mm
    # in fila: affiancate lungo X, il bin deve essere largo abbastanza per due sagome
    row,_=build_mesh(OUTLINE,BinParams(grid_x=5,grid_y=2,height_z=4,cavity_count=2,cavity_layout="row",magnets=False))
    off=(outline_w+4)/2
    assert not material_at(row,-off,0,20) and not material_at(row,off,0,20)
    assert material_at(row,0,0,20)                       # divisorio verticale al centro
    # in colonna: impilate lungo Y
    col,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=3,height_z=4,cavity_count=2,cavity_layout="column",magnets=False))
    offy=(outline_d+4)/2
    assert not material_at(col,0,-offy,20) and not material_at(col,0,offy,20)
    assert material_at(col,0,0,20)                       # divisorio orizzontale al centro


def test_cavity_layout_changes_minimum_grid():
    def need(layout):
        try:
            build_mesh(OUTLINE,BinParams(grid_x=1,grid_y=1,height_z=4,cavity_count=2,cavity_layout=layout))
        except GridTooSmall as e:
            return (e.needx,e.needy)
    assert need("row")==(5,2)       # due sagome da 81mm in larghezza
    assert need("column")==(3,3)    # due sagome da 41mm in profondità
    assert need("auto")==(5,2)


def test_scallops_follow_the_cavity_not_the_module():
    # tasca 81x41 dentro un modulo 4x3 (167.5 x 125.5): bordi cavità e bordi modulo
    # sono ben distinti, così un incavo sul posto sbagliato è rilevabile
    p=BinParams(grid_x=4,grid_y=3,height_z=4,magnets=False,finger_scallops="long",
                scallop_radius_mm=18,scallop_depth_mm=8,scallop_width_mm=40)
    m,_=build_mesh(OUTLINE,p)
    assert m.is_watertight
    edge_y=(40+2*p.clearance_mm)/2          # bordo della tasca
    top_z=28-2                              # appena sotto la sommità
    assert not material_at(m,0,edge_y+3,top_z), "nessun incavo sul bordo della cavità"
    assert material_at(m,0,125.5/2-3,top_z), "incavo scavato sulla parete esterna del modulo"


def test_scallop_width_is_the_real_width():
    # la capsula aggiunge due calotte di raggio r: senza scontarle l'incavo usciva
    # largo width+2r (con i vecchi default: 30 chiesti, 66 reali)
    w=24
    p=BinParams(grid_x=4,grid_y=3,height_z=4,magnets=False,finger_scallops="long",
                scallop_width_mm=w,scallop_radius_mm=11,scallop_depth_mm=9)
    m,_=build_mesh(OUTLINE,p)
    edge_y=(40+2*p.clearance_mm)/2+2      # dentro la parete, appena oltre il bordo tasca
    assert not material_at(m,0,edge_y,26)             # centro dell'incavo: scavato
    assert material_at(m,w/2+6,edge_y,26)             # oltre la larghezza chiesta: pieno
    assert material_at(m,-(w/2+6),edge_y,26)


def test_scallop_depth_never_undercuts():
    # profondità > raggio metterebbe l'asse sotto la sommità creando un sottosquadro
    p=BinParams(grid_x=4,grid_y=3,height_z=4,magnets=False,finger_scallops="long",
                scallop_radius_mm=10,scallop_depth_mm=40)
    m,_=build_mesh(OUTLINE,p)
    assert m.is_watertight
    edge_y=(40+2*p.clearance_mm)/2+2
    assert material_at(m,0,edge_y,28-12), "incavo sceso oltre il raggio: sottosquadro"


def test_each_cavity_gets_its_own_scallops():
    p=BinParams(grid_x=5,grid_y=2,height_z=4,magnets=False,cavity_count=2,cavity_layout="row",
                finger_scallops="long",scallop_radius_mm=18,scallop_depth_mm=8,scallop_width_mm=40)
    m,_=build_mesh(OUTLINE,p)
    assert m.is_watertight
    off=(80+2*p.clearance_mm+4)/2           # centro di ciascuna cavità
    edge_y=(40+2*p.clearance_mm)/2
    for cx in (-off,off):
        assert not material_at(m,cx,edge_y+3,26), f"cavità in x={cx} senza incavo"


def test_grid_too_small_reports_minimum():
    with pytest.raises(GridTooSmall) as exc:
        build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=4,cavity_count=2))
    assert (exc.value.needx,exc.value.needy)==(5,2)   # dato strutturato per il pulsante "Adatta griglia"
    assert "5 × 2" in str(exc.value)


def test_3mf_roundtrip():
    mesh,_=build_mesh(OUTLINE,BinParams(grid_x=3,grid_y=2,height_z=3,magnets=False,rim_chamfer_mm=0))
    with tempfile.NamedTemporaryFile(suffix=".3mf") as f:
        export_3mf(mesh,f.name)
        loaded=trimesh.load(f.name,force="mesh")
        assert loaded.is_watertight
        assert loaded.extents.tolist()==mesh.extents.tolist()
        assert abs(loaded.volume-mesh.volume)<1e-3

