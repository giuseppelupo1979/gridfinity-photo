import base64, io, math, zipfile
from pathlib import Path
import numpy as np
import trimesh
from shapely.geometry import Polygon, box
from shapely import affinity
from trimesh.creation import cylinder, extrude_polygon

PITCH, CLEAR, R_OUT, SEG = 42.0, .25, 4.0, 16


def rrect(w, h, r, n=SEG):
    r = min(r, w/2, h/2); a, b = w/2-r, h/2-r; pts=[]
    for cx,cy,a0 in ((a,-b,-90),(a,b,0),(-a,b,90),(-a,-b,180)):
        for i in range(n):
            t=math.radians(a0+90*i/n); pts.append((cx+r*math.cos(t),cy+r*math.sin(t)))
    return pts


def loft(levels, off=(0,0)):
    rings=[np.array([(x+off[0],y+off[1],z) for x,y in rrect(w,h,r)]) for z,w,h,r in levels]
    n=len(rings[0]); faces=[]
    for k in range(len(rings)-1):
        for i in range(n):
            j=(i+1)%n; b=k*n; t=(k+1)*n
            faces.extend(([b+i,b+j,t+j],[b+i,t+j,t+i]))
    top=(len(rings)-1)*n
    for i in range(1,n-1): faces.extend(([0,i+1,i],[top,top+i,top+i+1]))
    return trimesh.Trimesh(np.vstack(rings),np.asarray(faces),process=True)


def prism(poly,z0,z1):
    m=extrude_polygon(poly,z1-z0); m.apply_translation((0,0,z0)); return m


def cyl(radius,z0,z1,x,y):
    m=cylinder(radius=radius,height=z1-z0,sections=48); m.apply_translation((x,y,(z0+z1)/2)); return m


def wall_scoop(radius, width, axis, center):
    """Scasso dita: `width` è l'ingombro TOTALE lungo la parete. La capsula aggiunge due
    calotte di raggio r alla parte cilindrica, quindi va scontata o l'incavo esce
    largo width+2r."""
    radius=min(radius,width/2)
    m=trimesh.creation.capsule(height=max(.01,width-2*radius),radius=radius,count=[24,24])
    rotation=(0,1,0) if axis=="x" else (1,0,0)
    m.apply_transform(trimesh.transformations.rotation_matrix(math.pi/2,rotation))
    m.apply_translation(center); return m


def frustum(r_bottom, r_top, z0, z1, x, y):
    m=trimesh.creation.revolve(np.array([(0.,z0),(r_bottom,z0),(r_top,z1),(0.,z1)]),sections=48)
    m.apply_translation((x,y,0)); return m


def text_solid(text, cap_height, depth):
    """Testo estruso (piano XY, centrato sull'origine, spessore depth in +Z)."""
    import cv2
    from PIL import Image, ImageDraw, ImageFont
    from shapely.ops import unary_union
    try:
        font=ImageFont.load_default(96)
    except TypeError:
        font=ImageFont.load_default()
    l,t,r,b=font.getbbox(text)
    if b<=t or r<=l: return None
    img=Image.new("L",(r-l+20,b-t+20),0)
    ImageDraw.Draw(img).text((10-l,10-t),text,255,font=font)
    arr=(np.asarray(img)>127).astype(np.uint8)*255
    contours,hierarchy=cv2.findContours(arr,cv2.RETR_CCOMP,cv2.CHAIN_APPROX_SIMPLE)
    if not contours: return None
    hier=hierarchy[0]
    polys=[]
    for i,cnt in enumerate(contours):
        if hier[i][3]==-1 and len(cnt)>=3:
            holes=[contours[j][:,0,:] for j in range(len(contours)) if hier[j][3]==i and len(contours[j])>=3]
            polys.append(Polygon(cnt[:,0,:],holes).buffer(0))
    geom=unary_union(polys)
    if geom.is_empty: return None
    scale=cap_height/(b-t)
    geom=affinity.scale(geom,scale,-scale,origin=(0,0))  # pixel y verso il basso -> mm verso l'alto
    minx,miny,maxx,maxy=geom.bounds
    geom=affinity.translate(geom,-(minx+maxx)/2,-(miny+maxy)/2)
    pieces=[geom] if geom.geom_type=="Polygon" else list(geom.geoms)
    meshes=[extrude_polygon(g,depth) for g in pieces if not g.is_empty]
    return boolean("union",meshes) if meshes else None


def boolean(op, meshes):
    fn=trimesh.boolean.union if op=="union" else trimesh.boolean.difference
    return fn(meshes,engine="manifold")


def normalize_outline(points, clearance):
    p=Polygon(points).buffer(0).buffer(clearance,join_style="round")
    c=p.centroid; return affinity.translate(p,-c.x,-c.y)


class GridTooSmall(ValueError):
    """Porta la griglia minima come dato, così il client può proporla in un clic."""
    def __init__(self,needx,needy):
        self.needx=needx; self.needy=needy
        super().__init__(f"Griglia troppo piccola: minimo {needx} × {needy}.")


def cavity_grid(count,layout="auto"):
    """Colonne e righe in cui disporre le cavità. Unica fonte per griglia minima e taglio."""
    if layout=="row": return count,1
    if layout=="column": return 1,count
    cols=math.ceil(math.sqrt(count)); return cols,math.ceil(count/cols)


def minimum_grid(poly,count=1,spacing=4,layout="auto"):
    minx,miny,maxx,maxy=poly.bounds; w=maxx-minx; d=maxy-miny
    cols,rows=cavity_grid(count,layout)
    return math.ceil((w*cols+spacing*(cols-1)+4)/(PITCH)), math.ceil((d*rows+spacing*(rows-1)+4)/PITCH)


def build_mesh(outline, p):
    pocket=normalize_outline(outline,p.clearance_mm)
    needx,needy=minimum_grid(pocket,p.cavity_count,layout=p.cavity_layout)
    if p.grid_x<needx or p.grid_y<needy:
        raise GridTooSmall(needx,needy)
    outw=p.grid_x*PITCH-.5; outd=p.grid_y*PITCH-.5; h=p.height_z*7
    floor=max(p.floor_z_mm,h-p.pocket_depth_mm) if p.pocket_depth_mm else p.floor_z_mm
    centers=[((ix-(p.grid_x-1)/2)*PITCH,(iy-(p.grid_y-1)/2)*PITCH) for ix in range(p.grid_x) for iy in range(p.grid_y)]
    profile=[(0,35.6,35.6,1.05),(.8,37.2,37.2,1.85),(2.6,37.2,37.2,1.85),(4.75,41.5,41.5,4)]
    feet=[loft(profile,c) for c in centers]
    body=prism(Polygon(rrect(outw,outd,R_OUT)),4.75,h)
    solid=boolean("union",feet+[body])
    if p.lite_base:
        inner=Polygon(rrect(outw-3.2,outd-3.2,max(.8,R_OUT-1.6)))
        solid=boolean("difference",[solid,prism(inner,4.75,max(4.76,floor-1.6))])
    cols,rows=cavity_grid(p.cavity_count,p.cavity_layout)
    bw=pocket.bounds[2]-pocket.bounds[0]; bd=pocket.bounds[3]-pocket.bounds[1]
    placements=[]
    for i in range(p.cavity_count):
        col=i%cols; row=i//cols
        placements.append(((col-(cols-1)/2)*(bw+4),(row-(rows-1)/2)*(bd+4)))
    top=h+2
    scallops=[]
    for x,y in placements:
        cut=affinity.translate(pocket,x,y)
        if p.top_extra_mm:
            solid=boolean("difference",[solid,prism(cut.buffer(p.top_extra_mm),floor,top)])
        solid=boolean("difference",[solid,prism(cut,floor,top)])
        if p.rim_chamfer_mm:
            enlarged=cut.buffer(p.rim_chamfer_mm)
            solid=boolean("difference",[solid,prism(enlarged,h-p.rim_chamfer_mm,top)])
        if p.rest_pads!="none" and p.pad_height_mm:
            pad_top=min(h-.2,floor+p.pad_height_mm)
            minx,miny,maxx,maxy=cut.bounds
            if p.rest_pads=="corners":
                s=p.pad_size_mm
                pads=[box(xx-s/2,yy-s/2,xx+s/2,yy+s/2) for xx in (minx+s/2,maxx-s/2) for yy in (miny+s/2,maxy-s/2)]
            elif p.rest_pads=="perimeter":
                pads=[cut.buffer(-1).difference(cut.buffer(-min(p.pad_size_mm,8)))]
            else:
                pads=[box(x-p.pad_size_mm/2,miny,x+p.pad_size_mm/2,maxy)]
            for pad in pads:
                if not pad.is_empty: solid=boolean("union",[solid,prism(pad,floor-.1,pad_top)])
        if p.finger_scallops!="none":
            # l'incavo va sulle pareti DI QUESTA tasca: serve a raggiungere l'oggetto con le dita,
            # quindi segue la cavità e non il perimetro del modulo
            minx,miny,maxx,maxy=cut.bounds
            # profondità oltre il raggio metterebbe l'asse sotto la sommità: sottosquadro
            # non stampabile, quindi la si limita al raggio
            axis_z=h+p.scallop_radius_mm-min(p.scallop_depth_mm,p.scallop_radius_mm)
            if p.finger_scallops in ("long","both"):
                length=min(p.scallop_width_mm,maxx-minx)
                scallops+=[wall_scoop(p.scallop_radius_mm,length,"x",((minx+maxx)/2,yy,axis_z)) for yy in (miny,maxy)]
            if p.finger_scallops in ("short","both"):
                length=min(p.scallop_width_mm,maxy-miny)
                scallops+=[wall_scoop(p.scallop_radius_mm,length,"y",(xx,(miny+maxy)/2,axis_z)) for xx in (minx,maxx)]
    if p.magnets or p.screws:
        holes=[]
        for cx,cy in centers:
            for sx in (-1,1):
                for sy in (-1,1):
                    if p.magnets:
                        holes.append(cyl(3.25,-.1,2.4,cx+sx*13,cy+sy*13))
                        if p.magnet_chamfer: holes.append(frustum(3.85,3.25,-.1,.6,cx+sx*13,cy+sy*13))
                    if p.screws: holes.append(cyl(1.5,-.1,6,cx+sx*13,cy+sy*13))
        solid=boolean("difference",[solid,boolean("union",holes)])
    if p.through_hole_mm:
        solid=boolean("difference",[solid,cyl(p.through_hole_mm/2,-.1,floor+.1,0,0)])
    if p.stacking_lip:
        # anello con profilo speculare al piede (+0,5 mm di gioco) così il bin sopra si centra davvero
        ring=prism(Polygon(rrect(outw,outd,R_OUT)),h,h+4.75)
        void=loft([(h-.01,outw-5.4,outd-5.4,1.05),(h+.8,outw-3.8,outd-3.8,1.85),
                   (h+2.6,outw-3.8,outd-3.8,1.85),(h+4.76,outw+.5,outd+.5,4)])
        solid=boolean("union",[solid,boolean("difference",[ring,void])])
    # dopo lo stacking lip: l'incavo deve attraversare anche il bordo di impilamento,
    # che altrimenti richiuderebbe sopra il dito
    if scallops:
        solid=boolean("difference",[solid]+scallops)
    if p.label_tab!="none":
        width=outw-8 if p.label_tab=="full" else min(38,outw/2-3)
        x=0 if p.label_tab=="full" else (-outw/2+width/2+3 if p.label_tab=="left" else outw/2-width/2-3)
        # aggetto verso l'interno sopra la tasca: fuori dal footprint romperebbe il passo 42 mm
        tab=box(x-width/2,-outd/2,x+width/2,-outd/2+1+p.label_depth_mm)
        solid=boolean("union",[solid,prism(tab,max(4.75,h-p.label_height_mm),h)])
    if p.embossed_text.strip():
        cap=min(6.,h-6.75)
        txt=text_solid(p.embossed_text.strip(),cap,p.text_depth_mm+.2) if cap>=3 else None
        if txt is not None:
            wtxt=txt.bounds[1][0]-txt.bounds[0][0]
            if wtxt>outw-10: txt.apply_scale([(outw-10)/wtxt,1,1])
            # incisione sulla parete frontale (y = -outd/2), lettura da fuori
            txt.apply_transform(trimesh.transformations.rotation_matrix(math.pi/2,(1,0,0)))
            txt.apply_translation((0,-outd/2+p.text_depth_mm,(4.75+h)/2))
            solid=boolean("difference",[solid,txt])
    solid.merge_vertices()
    if not solid.is_watertight: raise ValueError("La geometria generata non è chiusa (watertight).")
    return solid,{"bbox":[round(x,3) for x in solid.extents],"volume_cm3":round(solid.volume/1000,2),
                  "watertight":True,"grid":[p.grid_x,p.grid_y,p.height_z],"minimum_grid":[needx,needy],
                  "magnet_holes":4*len(centers) if p.magnets else 0}


def _dims(poly):
    minx,miny,maxx,maxy=poly.bounds; return maxx-minx,maxy-miny


def export_3mf(mesh,path):
    v=mesh.vertices; f=mesh.faces
    vs="".join(f'<vertex x="{a:.6f}" y="{b:.6f}" z="{c:.6f}"/>' for a,b,c in v)
    ts="".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a,b,c in f)
    model=('<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xml:lang="it-IT" '
           'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources><object id="1" '
           f'type="model"><mesh><vertices>{vs}</vertices><triangles>{ts}</triangles></mesh></object></resources>'
           '<build><item objectid="1"/></build></model>')
    rels=('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
          '<Relationship Id="rel0" Target="/3D/3dmodel.model" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    ct=('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
    with zipfile.ZipFile(path,"w",zipfile.ZIP_DEFLATED) as z:
        for name,data in sorted((("[Content_Types].xml",ct),("_rels/.rels",rels),("3D/3dmodel.model",model))):
            z.writestr(name,data)


def glb_b64(mesh):
    return base64.b64encode(mesh.export(file_type="glb")).decode()
