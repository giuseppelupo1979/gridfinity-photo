import React, {useEffect,useRef,useState} from "react";
import {createRoot} from "react-dom/client";
import * as THREE from "three";
import {GLTFLoader} from "three/examples/jsm/loaders/GLTFLoader.js";
import {OrbitControls} from "three/examples/jsm/controls/OrbitControls.js";
import MobileScan from "./scan/MobileScan";
import ScanPanel from "./scan/ScanPanel";
import {sessionFromQuery} from "./scan/api";
import {prepareShot} from "./scan/image";
import "./style.css";

type Analysis={analysis_id:string;outline_mm:number[][];bbox_mm:number[];area_mm2:number;preview_png_b64:string;parallax_scale:number;warnings:string[]};
const defaults={grid_x:3,grid_y:2,height_z:4,clearance_mm:.5,top_extra_mm:0,cavity_count:1,cavity_layout:"auto",pocket_depth_mm:null as number|null,floor_z_mm:5.95,rim_chamfer_mm:1.2,magnets:true,screws:false,magnet_chamfer:false,stacking_lip:false,lite_base:false,rest_pads:"none",pad_size_mm:12,pad_height_mm:4,finger_scallops:"none",scallop_radius_mm:11,scallop_depth_mm:9,scallop_width_mm:24,through_hole_mm:0,label_tab:"none",label_height_mm:8,label_depth_mm:2,embossed_text:"",text_depth_mm:.6,filename_prefix:"gridfinity_photo"};
const acqDefaults={object_height_mm:0,distance_mm:600,shadow_sensitivity:.5,shape_mode:"raw",smooth:false,corner_radius_mm:3};

function Viewer({data}:{data?:string}){
 const host=useRef<HTMLDivElement>(null);
 useEffect(()=>{if(!host.current)return; const el=host.current,scene=new THREE.Scene();scene.background=new THREE.Color("#0b1215");
 const cam=new THREE.PerspectiveCamera(42,el.clientWidth/el.clientHeight,.1,1000);cam.position.set(120,-150,110);
 const renderer=new THREE.WebGLRenderer({antialias:true});renderer.setSize(el.clientWidth,el.clientHeight);el.appendChild(renderer.domElement);
 scene.add(new THREE.HemisphereLight(0xffffff,0x203038,3));const light=new THREE.DirectionalLight(0xffffff,3);light.position.set(80,-50,160);scene.add(light);
 const grid=new THREE.GridHelper(250,10,0x284a51,0x17272c);grid.rotation.x=Math.PI/2;scene.add(grid);const controls=new OrbitControls(cam,renderer.domElement);controls.target.set(0,0,12);
 let disposed=false;if(data){const bytes=Uint8Array.from(atob(data),c=>c.charCodeAt(0));new GLTFLoader().parse(bytes.buffer,"",g=>{g.scene.traverse(o=>{if((o as THREE.Mesh).isMesh)(o as THREE.Mesh).material=new THREE.MeshStandardMaterial({color:"#ec6849",roughness:.55,metalness:.05})});scene.add(g.scene)},console.error)}
 const loop=()=>{if(disposed)return;renderer.render(scene,cam);requestAnimationFrame(loop)};loop();
 return()=>{disposed=true;renderer.dispose();el.replaceChildren()}},[data]);return <div className="viewer" ref={host}/>;
}

let closeOpenInfo=()=>{};
function Info({title,text}:{title:string;text:string}){
 const [open,setOpen]=useState(false);const [pos,setPos]=useState("l");const ref=useRef<HTMLSpanElement>(null);
 useEffect(()=>{if(!open)return;const h=(e:MouseEvent)=>{if(!ref.current?.contains(e.target as Node))setOpen(false)};document.addEventListener("click",h);return()=>document.removeEventListener("click",h)},[open]);
 return <span className="info" ref={ref}>
  <span role="button" tabIndex={0} aria-label={`Informazioni: ${title}`} className="infoi"
   onClick={e=>{e.preventDefault();e.stopPropagation();if(open){setOpen(false);return}closeOpenInfo();closeOpenInfo=()=>setOpen(false);
    const r=(e.currentTarget as Element).getBoundingClientRect();const c=(e.currentTarget as Element).closest("aside,.split,main")?.getBoundingClientRect();
    setPos((c&&r.left+250>c.right?"r":"l")+(r.top>window.innerHeight-230?" up":""));setOpen(true)}}
   onKeyDown={e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();(e.currentTarget as HTMLElement).click()}}}>i</span>
  {open&&<span className={`infopop ${pos}`} onClick={e=>{e.preventDefault();e.stopPropagation()}}><b>{title}</b>{text}</span>}
 </span>
}

function Field({label,value,onChange,min=0,max=100,step=.1,unit="mm",info}:{label:string,value:number,onChange:(v:number)=>void,min?:number,max?:number,step?:number,unit?:string,info?:string}){
 return <label className="field"><span><span>{label}{info&&<Info title={label} text={info}/>}</span><small>{value} {unit}</small></span><input type="range" value={value} min={min} max={max} step={step} onChange={e=>onChange(+e.target.value)}/></label>
}

function App(){
 const [file,setFile]=useState<File>();const [source,setSource]=useState("");const [analysis,setAnalysis]=useState<Analysis>();const [params,setParams]=useState({...defaults});const [acq,setAcq]=useState({...acqDefaults});const [glb,setGlb]=useState<string>();const [job,setJob]=useState("");const [stale,setStale]=useState(false);const [fix,setFix]=useState<number[]|null>(null);const [busy,setBusy]=useState("");const [message,setMessage]=useState("Carica una foto per iniziare.");const [corners,setCorners]=useState<number[][]>([]);const img=useRef<HTMLImageElement>(null);const lastCorners=useRef<number[][]|undefined>(undefined);
 const [scanning,setScanning]=useState(false);
 const [brush,setBrush]=useState({mode:"off" as "off"|"add"|"erase",radius:4});const [cursor,setCursor]=useState<{x:number,y:number}|null>(null);const stroke=useRef<{x:number,y:number}[]>([]);const maskImg=useRef<HTMLImageElement>(null);
 const patch=(k:string,v:unknown)=>setParams(p=>({...p,[k]:v}));
 const patchA=(k:string,v:unknown)=>setAcq(a=>({...a,[k]:v}));
 const int=(v:string,min:number,max:number)=>Math.min(max,Math.max(min,Math.round(+v||min)));
 async function analyze(manual?:number[][]){
  if(!file||busy)return;
  const controller=new AbortController();
  const timeout=window.setTimeout(()=>controller.abort(),120_000);
  try{
   setBusy("Preparazione foto…");
   const shot=await prepareShot(file);
   const naturalWidth=img.current?.naturalWidth||shot.width;
   const naturalHeight=img.current?.naturalHeight||shot.height;
   const scaledCorners=manual?.length===4
    ?manual.map(([x,y])=>[x*shot.width/naturalWidth,y*shot.height/naturalHeight])
    :undefined;
   const fd=new FormData();
   fd.append("image",shot.blob,"foto.jpg");
   fd.append("options",JSON.stringify({corners:scaledCorners,...acq,
    focal_35mm:shot.focal35,parallax_enabled:true,simplify_mm:.3}));
   setBusy("Caricamento e analisi…");
   const r=await fetch("/api/analyze",{method:"POST",body:fd,signal:controller.signal});
   const contentType=r.headers.get("content-type")||"";
   const j=contentType.includes("application/json")?await r.json():null;
   if(!r.ok){
    const detail=j?[j.message,j.hint].filter(Boolean).join(" "):`Errore del server (${r.status}).`;
    setMessage(detail||"Non è stato possibile analizzare la foto.");
    if(j?.code==="sheet_not_found")setCorners([]);
    return;
   }
   if(!j)throw new Error("risposta del server non valida");
   lastCorners.current=manual?.length===4?manual:undefined;
   setAnalysis(j);
   setMessage(j.warnings?.[0]||"Sagoma rilevata. Controlla le misure.");
   setCorners([]);
  }catch(error){
   const timedOut=error instanceof DOMException&&error.name==="AbortError";
   setMessage(timedOut
    ?"L’analisi ha impiegato troppo tempo. La foto è stata ridotta: controlla la connessione e riprova."
    :"Caricamento o analisi non riusciti. Controlla la connessione e riprova.");
  }finally{
   window.clearTimeout(timeout);
   setBusy("");
  }
 }
 async function generate(){if(!analysis)return;setBusy("Generazione 3D…");const r=await fetch("/api/generate",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({outline_mm:analysis.outline_mm,params})});const j=await r.json();setBusy("");
  if(!r.ok){
   // il modello a schermo non corrisponde più ai parametri: marcalo e togli i download,
   // altrimenti si scarica un STL che non è quello impostato
   setStale(true);setJob("");
   setFix(j.minimum_grid?[Math.max(params.grid_x,j.minimum_grid[0]),Math.max(params.grid_y,j.minimum_grid[1])]:null);
   setMessage(j.message+" "+j.hint);return}
  setStale(false);setFix(null);setGlb(j.mesh_glb_b64);setJob(j.job_id);setMessage(`Pronto · ${j.stats.volume_cm3} cm³ · ${j.stats.watertight?"chiuso":"errore mesh"}`)}
 useEffect(()=>{if(!analysis)return;const t=setTimeout(generate,700);return()=>clearTimeout(t)},[analysis,params]);
 useEffect(()=>{if(!file||!analysis)return;const t=setTimeout(()=>analyze(lastCorners.current),700);return()=>clearTimeout(t)},[acq]);
 function useScan(outline:number[][],heightMm:number){
  // l'impronta della scansione entra dove entrerebbe quella della foto: da qui in
  // poi il generatore del bin non sa (e non deve sapere) da dove arriva
  // La vecchia foto va disattivata prima di aggiornare `acq`: altrimenti l'effetto
  // che rianalizza la foto sovrascrive la scansione dopo 700 ms.
  if(source)URL.revokeObjectURL(source);
  setFile(undefined);setSource("");lastCorners.current=undefined;
  const xs=outline.map(p=>p[0]), ys=outline.map(p=>p[1]);
  setAnalysis({analysis_id:"scan",outline_mm:outline,
   bbox_mm:[+(Math.max(...xs)-Math.min(...xs)).toFixed(2),+(Math.max(...ys)-Math.min(...ys)).toFixed(2)],
   area_mm2:0,preview_png_b64:"",parallax_scale:1,warnings:[]});
  patchA("object_height_mm",Math.round(heightMm*10)/10);
  const suggested=Math.max(1,Math.min(20,Math.ceil((heightMm+6)/7)));
  setParams(p=>({...p,height_z:suggested}));
  setScanning(false);
  setMessage(`Scansione applicata · altezza ${heightMm.toFixed(1)} mm · altezza Z proposta ${suggested}`);
 }
 function choose(f:File){if(source)URL.revokeObjectURL(source);setFile(f);setSource(URL.createObjectURL(f));setAnalysis(undefined);setGlb(undefined);setJob("");setStale(false);setFix(null);lastCorners.current=undefined;setMessage("Foto pronta. Avvia il rilevamento.")}
 function clickCorner(e:React.MouseEvent){if(!img.current||!file||analysis)return;const r=img.current.getBoundingClientRect();const x=(e.clientX-r.left)*img.current.naturalWidth/r.width,y=(e.clientY-r.top)*img.current.naturalHeight/r.height;const next=[...corners,[x,y]];setCorners(next);if(next.length===4)analyze(next)}
 function brushPoint(e:React.PointerEvent){const el=maskImg.current!;const r=el.getBoundingClientRect();const portrait=el.naturalHeight>=el.naturalWidth;return {x:(e.clientX-r.left)/r.width*(portrait?210:297),y:(e.clientY-r.top)/r.height*(portrait?297:210)}}
 async function endStroke(){const pts=stroke.current;stroke.current=[];if(!analysis||!pts.length||brush.mode==="off")return;
  const edits=pts.map(p=>({x_mm:p.x,y_mm:p.y,radius_mm:brush.radius,mode:brush.mode}));
  const r=await fetch("/api/mask/refine",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({analysis_id:analysis.analysis_id,edits,simplify_mm:.3})});const j=await r.json();
  if(!r.ok){setMessage(j.message+" "+j.hint);return}
  setAnalysis(a=>a&&({...a,outline_mm:j.outline_mm,preview_png_b64:j.preview_png_b64,bbox_mm:j.bbox_mm,area_mm2:j.area_mm2}));setMessage("Maschera corretta. Il modello si rigenera.")}
 function brushDown(e:React.PointerEvent){if(brush.mode==="off")return;(e.target as Element).setPointerCapture(e.pointerId);stroke.current=[brushPoint(e)]}
 function brushMove(e:React.PointerEvent){const el=maskImg.current;if(!el)return;const r=el.getBoundingClientRect();setCursor({x:e.clientX-r.left,y:e.clientY-r.top});
  if(brush.mode==="off"||!stroke.current.length||!(e.buttons&1))return;const p=brushPoint(e);const last=stroke.current[stroke.current.length-1];if(Math.hypot(p.x-last.x,p.y-last.y)>brush.radius*.6)stroke.current.push(p)}
 return <main>
  <header><div><b>GF</b><span><strong>Gridfinity Photo</strong><small>Foto A4 → inserto stampabile</small></span></div><div className="meta"><span className="version">v{__APP_VERSION__}</span><span className="credit"><em>Sviluppato da </em><strong>Giuseppe Lupo</strong></span><i>100% locale</i></div></header>
  <section className="workspace">
   <aside>
    <h2>01 · Acquisizione<Info title="Acquisizione" text="Carica una foto JPEG o PNG con l'oggetto appoggiato su un foglio A4 interamente visibile. «Rileva foglio e oggetto» trova il foglio e ritaglia la sagoma; se il foglio non viene trovato, clicca i suoi quattro angoli direttamente sulla foto."/></h2>
    <label className="drop" onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();const f=e.dataTransfer.files[0];if(f)choose(f)}}><input type="file" accept="image/*" onChange={e=>e.target.files?.[0]&&choose(e.target.files[0])}/><span>↑</span><strong>Trascina la foto A4</strong><small>JPEG o PNG · foglio interamente visibile</small></label>
    {file&&<button className="primary" disabled={!!busy} onClick={()=>analyze()}>Rileva foglio e oggetto</button>}
    <button className="scanstart" onClick={()=>setScanning(true)}>Scansione 3D con smartphone<Info title="Scansione 3D con smartphone" text="Alternativa alla foto singola: il telefono scatta 8-16 foto girando attorno all'oggetto e il computer ne ricostruisce l'ingombro 3D, ricavando anche l'altezza senza calibro. Serve il tappetino A4 con i marker stampato al 100% (assets/scan_mat_a4.pdf). La foto singola resta disponibile e invariata."/></button>
    <h2>02 · Misure e forma<Info title="Misure e forma" text="Parametri del rilevamento della sagoma. Se la foto è già stata analizzata, ogni modifica fa ripartire l'analisi da sola dopo un attimo."/></h2>
    <div className="twocol"><label>Altezza oggetto<Info title="Altezza oggetto" text="Altezza reale dell'oggetto in mm, misurata col calibro. Serve a correggere la parallasse: la parte alta dell'oggetto in foto appare più larga del suo reale appoggio sul foglio. Con 0 nessuna correzione."/><input type="number" min="0" step="0.5" value={acq.object_height_mm} onChange={e=>patchA("object_height_mm",Math.max(0,+e.target.value||0))}/></label><label>Distanza scatto<Info title="Distanza scatto" text="Distanza approssimativa fotocamera–foglio in mm. Usata per la correzione di parallasse quando la foto non contiene dati EXIF; se l'EXIF c'è, viene calcolata da sola."/><input type="number" min="100" step="10" value={acq.distance_mm} onChange={e=>patchA("distance_mm",Math.max(100,+e.target.value||600))}/></label></div>
    <Field label="Sensibilità ombre" value={acq.shadow_sensitivity} min={0} max={1} step={.05} unit="" onChange={v=>patchA("shadow_sensitivity",v)} info="Soglia di separazione tra oggetto e foglio. Valori bassi ignorano ombre leggere e riflessi; valori alti catturano anche dettagli poco contrastati, ma rischiano di includere le ombre nella sagoma."/>
    <label className="select"><span>Forma<Info title="Forma" text="Come trattare la sagoma rilevata: «Fedele» segue il contorno reale; «Convessa» lo avvolge senza rientranze; «Rettangolo» usa il rettangolo minimo (anche con angoli raccordati); «Simmetrizzata» la rende speculare rispetto all'asse verticale."/></span><select value={acq.shape_mode} onChange={e=>patchA("shape_mode",e.target.value)}><option value="raw">Fedele</option><option value="hull">Convessa</option><option value="min-rect">Rettangolo</option><option value="rounded-rect">Rettangolo raccordato</option><option value="symmetrised">Simmetrizzata</option></select></label>
    {acq.shape_mode==="rounded-rect"&&<Field label="Raggio angoli" value={acq.corner_radius_mm} min={0} max={15} step={.5} onChange={v=>patchA("corner_radius_mm",v)} info="Raggio di raccordo degli angoli del rettangolo minimo."/>}
    <div className="checks"><label><input type="checkbox" checked={acq.smooth} onChange={e=>patchA("smooth",e.target.checked)}/>Levigatura contorno<Info title="Levigatura contorno" text="Ammorbidisce il contorno con lo smoothing di Chaikin: meno spigoli e una tasca più fluida. Utile per oggetti dai bordi irregolari."/></label></div>
    {analysis?<div className="metrics"><div><small>Ingombro</small><b>{analysis.bbox_mm.join(" × ")} mm</b></div><div><small>Area</small><b>{Math.round(analysis.area_mm2)} mm²</b></div><div><small>Parallasse</small><b>{((1-analysis.parallax_scale)*100).toFixed(1)}%</b></div></div>:<p className="muted">Le misure compaiono dopo l’analisi.</p>}
    <h2>03 · Parametri<Info title="Parametri" text="Dimensioni e opzioni del bin. Ogni modifica rigenera il modello 3D da sola dopo un attimo; STL e 3MF si scaricano dal fondo pagina."/></h2>
    <div className="twocol"><label>Griglia X<Info title="Griglia X" text="Numero di celle Gridfinity (42 mm l'una) in larghezza. Se la tasca non ci sta, compare un errore col minimo richiesto."/><input type="number" min="1" max="12" value={params.grid_x} onChange={e=>patch("grid_x",int(e.target.value,1,12))}/></label><label>Griglia Y<Info title="Griglia Y" text="Numero di celle Gridfinity (42 mm l'una) in profondità."/><input type="number" min="1" max="12" value={params.grid_y} onChange={e=>patch("grid_y",int(e.target.value,1,12))}/></label><label>Altezza Z<Info title="Altezza Z" text="Altezza del bin in unità Gridfinity da 7 mm: 4 = 28 mm totali."/><input type="number" min="1" max="20" value={params.height_z} onChange={e=>patch("height_z",int(e.target.value,1,20))}/></label><label>Cavità<Info title="Cavità" text="Quante copie identiche della tasca ricavare nel bin, disposte in griglia con 4 mm di parete tra una e l'altra."/><input type="number" min="1" max="6" value={params.cavity_count} onChange={e=>patch("cavity_count",int(e.target.value,1,6))}/></label></div>
    {params.cavity_count>1&&<label className="select"><span>Disposizione<Info title="Disposizione cavità" text="Come affiancare le cavità, riferito all'anteprima a sinistra. «In fila»: una a fianco all'altra in orizzontale, si toccano lungo i lati verticali della sagoma. «In colonna»: una sopra l'altra, si toccano lungo i lati orizzontali. «Automatica» le dispone nella griglia più compatta. Cambiando disposizione cambia la griglia minima richiesta."/></span><select value={params.cavity_layout} onChange={e=>patch("cavity_layout",e.target.value)}><option value="auto">Automatica (compatta)</option><option value="row">In fila (affiancate ↔)</option><option value="column">In colonna (impilate ↕)</option></select></label>}
    <Field label="Gioco per lato" value={params.clearance_mm} min={0} max={3} onChange={v=>patch("clearance_mm",v)} info="Margine aggiunto tutto attorno alla sagoma: 0,3–0,5 mm per un incastro preciso, 1 mm o più per estrarre l'oggetto senza sforzo."/><Field label="Quota pavimento" value={params.floor_z_mm} min={5.95} max={20} onChange={v=>patch("floor_z_mm",v)} info="Altezza del fondo della tasca dal piano di stampa. Minimo 5,95 mm per lasciare spazio a piedini e magneti. Più è alta, meno profonda è la tasca."/>
    <Field label="Smusso bordo" value={params.rim_chamfer_mm} min={0} max={4} onChange={v=>patch("rim_chamfer_mm",v)} info="Smusso d'invito sul bordo superiore della tasca: guida l'oggetto in fase di inserimento."/>
    <Field label="Apertura superiore" value={params.top_extra_mm} min={0} max={5} onChange={v=>patch("top_extra_mm",v)} info="Allarga la parte alta della tasca di questo valore su tutta la profondità: più spazio per afferrare l'oggetto con le dita."/>
    <Field label="Foro espulsione" value={params.through_hole_mm} min={0} max={40} onChange={v=>patch("through_hole_mm",v)} info="Diametro di un foro passante al centro del pavimento: spingendo da sotto si estrae l'oggetto. 0 = nessun foro."/>
    <label className="select"><span>Supporti<Info title="Supporti" text="Rialzi sul fondo della tasca su cui appoggia l'oggetto: quattro angoli, anello perimetrale o nervatura centrale. Utili per oggetti con sporgenze sul retro (obiettivi, viti, display)."/></span><select value={params.rest_pads} onChange={e=>patch("rest_pads",e.target.value)}><option value="none">Nessuno</option><option value="corners">Quattro angoli</option><option value="perimeter">Perimetro</option><option value="rib">Nervatura centrale</option></select></label>
    {params.rest_pads!=="none"&&<><Field label="Dimensione supporto" value={params.pad_size_mm} min={2} max={50} step={1} onChange={v=>patch("pad_size_mm",v)} info="Lato dei pad angolari, spessore dell'anello perimetrale o larghezza della nervatura."/><Field label="Altezza supporto" value={params.pad_height_mm} min={0} max={30} step={.5} onChange={v=>patch("pad_height_mm",v)} info="Quanto i supporti si alzano dal pavimento della tasca: l'oggetto appoggia lì e resta sollevato."/></>}
    <label className="select"><span>Scassi dita<Info title="Scassi dita" text="Incavo semicilindrico ricavato sul bordo superiore della cavità, per infilare le dita e sfilare l'oggetto. Segue i lati della tasca, non il perimetro esterno del bin, e con più cavità viene ricavato su ognuna. «Lati lunghi» e «Lati corti» si riferiscono ai lati della sagoma."/></span><select value={params.finger_scallops} onChange={e=>patch("finger_scallops",e.target.value)}><option value="none">Nessuno</option><option value="long">Lati lunghi</option><option value="short">Lati corti</option><option value="both">Entrambi</option></select></label>
    {params.finger_scallops!=="none"&&<><Field label="Larghezza scasso" value={params.scallop_width_mm} min={8} max={120} step={1} onChange={v=>patch("scallop_width_mm",v)} info="Quanto è largo l'incavo lungo il bordo della cavità. Un dito indice è largo circa 19 mm: 22–26 mm è la misura comoda per un dito, 40 mm e oltre per due."/>
    <Field label="Profondità scasso" value={params.scallop_depth_mm} min={0} max={30} step={1} onChange={v=>patch("scallop_depth_mm",v)} info="Quanto l'incavo scende sotto il bordo superiore. Viene limitato al raggio per non creare sottosquadri che la stampante non può realizzare."/>
    <Field label="Raggio scasso" value={params.scallop_radius_mm} min={2} max={40} step={1} onChange={v=>patch("scallop_radius_mm",v)} info="Curvatura dell'incavo e quanto affonda nella parete verso l'esterno. Raggi ampi danno una svasatura dolce, raggi piccoli un intaglio netto."/></>}
    <label className="select"><span>Etichetta<Info title="Etichetta" text="Linguetta sporgente verso l'interno sul bordo frontale, per applicarci un'etichetta adesiva. A sinistra, a destra o su tutta la larghezza."/></span><select value={params.label_tab} onChange={e=>patch("label_tab",e.target.value)}><option value="none">Nessuna</option><option value="left">Sinistra</option><option value="right">Destra</option><option value="full">Tutta larghezza</option></select></label>
    <label className="select"><span>Testo inciso<Info title="Testo inciso" text="Testo inciso sulla parete frontale esterna del bin, per identificare il contenuto senza etichette."/></span><input type="text" maxLength={40} placeholder="es. VITI M3" value={params.embossed_text} onChange={e=>patch("embossed_text",e.target.value)}/></label>
    {params.embossed_text&&<Field label="Profondità testo" value={params.text_depth_mm} min={.2} max={2} step={.1} onChange={v=>patch("text_depth_mm",v)} info="Profondità dell'incisione nella parete. 0,4–0,8 mm è ben leggibile con un ugello da 0,4."/>}
    <div className="checks"><label><input type="checkbox" checked={params.magnets} onChange={e=>patch("magnets",e.target.checked)}/>Magneti Ø6,5<Info title="Magneti Ø6,5" text="Fori Ø6,5 × 2,4 mm sotto i quattro angoli di ogni piedino, per i magneti standard Gridfinity: il bin resta ancorato alla base."/></label><label><input type="checkbox" checked={params.screws} onChange={e=>patch("screws",e.target.checked)}/>Viti M3<Info title="Viti M3" text="Fori Ø3 mm profondi 6 negli stessi punti dei magneti, per fissare il bin alla base con viti M3."/></label><label><input type="checkbox" checked={params.magnet_chamfer} disabled={!params.magnets} onChange={e=>patch("magnet_chamfer",e.target.checked)}/>Smusso magneti<Info title="Smusso magneti" text="Svasatura conica all'imbocco dei fori magnete: inserimento più facile e primo layer più pulito. Attivo solo con i magneti."/></label><label><input type="checkbox" checked={params.stacking_lip} onChange={e=>patch("stacking_lip",e.target.checked)}/>Stacking lip<Info title="Stacking lip" text="Bordo superiore sagomato col profilo Gridfinity: un altro bin appoggiato sopra si centra da solo e resta impilato. Aggiunge 4,75 mm all'altezza."/></label><label><input type="checkbox" checked={params.lite_base} onChange={e=>patch("lite_base",e.target.checked)}/>Base lite<Info title="Base lite" text="Svuota l'interno della base sotto il pavimento della tasca: meno materiale e tempo di stampa. Il pavimento resta pieno."/></label></div>
   </aside>
   <article>
    {scanning&&<ScanPanel Info={Info} onClose={()=>setScanning(false)} onOutline={useScan}/>}
    <div className="stage">
     {analysis&&!analysis.preview_png_b64?<div className="viewerwrap solo"><Viewer data={glb}/>{stale&&<span className="stale">Modello non aggiornato: non corrisponde ai parametri attuali</span>}</div>:!source?<div className="empty"><span>42</span><h1>Dal profilo reale<br/>al bin perfetto.</h1><p>Fotografa l’oggetto su un A4. Il foglio diventa il riferimento metrico.</p><p className="by">Progettato e sviluppato da Giuseppe Lupo</p></div>:analysis?<div className="split"><div>
      <div className="brushbar">
       <button className={brush.mode==="add"?"active":""} onClick={()=>setBrush(b=>({...b,mode:b.mode==="add"?"off":"add"}))}>+ Aggiungi</button>
       <button className={brush.mode==="erase"?"active":""} onClick={()=>setBrush(b=>({...b,mode:b.mode==="erase"?"off":"erase"}))}>− Cancella</button>
       <input type="range" min={1} max={20} step={1} value={brush.radius} onChange={e=>setBrush(b=>({...b,radius:+e.target.value}))}/><small>{brush.radius} mm</small>
       <Info title="Pennello di correzione" text="Corregge la maschera rilevata: «+ Aggiungi» include zone mancanti (parti chiare dell'oggetto), «− Cancella» rimuove ombre o sbavature. Regola il raggio col cursore e trascina direttamente sul disegno: contorno, misure e modello 3D si aggiornano da soli."/>
      </div>
      <div className="maskwrap" style={{cursor:brush.mode==="off"?"default":"none"}} onPointerDown={brushDown} onPointerMove={brushMove} onPointerUp={endStroke} onPointerLeave={()=>setCursor(null)}>
       <img ref={maskImg} src={`data:image/png;base64,${analysis.preview_png_b64}`} draggable={false}/>
       {cursor&&brush.mode!=="off"&&(()=>{const el=maskImg.current;const scale=el?el.getBoundingClientRect().width/(el.naturalHeight>=el.naturalWidth?210:297):2;return <span className="brushcursor" style={{left:cursor.x,top:cursor.y,width:brush.radius*2*scale,height:brush.radius*2*scale,borderColor:brush.mode==="add"?"#4caf7d":"#ed684b"}}/>})()}
      </div>
      <small>{brush.mode==="off"?"Contorno rilevato · scala 0,1 mm/px":"Trascina sul disegno per correggere la maschera"}</small>
     </div><div className="viewerwrap"><Viewer data={glb}/>{stale&&<span className="stale">Modello non aggiornato: non corrisponde ai parametri attuali</span>}</div></div>:<div className="photo"><img ref={img} src={source} onClick={clickCorner}/>{corners.map((p,i)=><span key={i} style={{left:`${p[0]/(img.current?.naturalWidth||1)*100}%`,top:`${p[1]/(img.current?.naturalHeight||1)*100}%`}}>{i+1}</span>)}<small>{corners.length?"Clicca i quattro angoli del foglio":"Anteprima foto"}</small></div>}
     {busy&&<div className="busy"><span/><b>{busy}</b></div>}
    </div>
    <footer><p className={stale?"err":""}>{message}</p><div>{job&&<><a href={`/api/download/${job}.stl`}>STL</a><a href={`/api/download/${job}.3mf`}>3MF</a><a href={`/api/download/${job}.json`}>Ricetta</a><Info title="Download" text="STL: mesh per qualsiasi slicer. 3MF: stesso modello con unità in millimetri già dichiarate. Ricetta: JSON con sagoma e parametri, per riprodurre o modificare il modello in seguito. «Rigenera» ricalcola subito il 3D."/></>}{fix&&<button onClick={()=>setParams(p=>({...p,grid_x:fix[0],grid_y:fix[1]}))}>Adatta griglia a {fix[0]} × {fix[1]}</button>}<button className="primary" disabled={!analysis||!!busy} onClick={generate}>Rigenera</button></div></footer>
   </article>
  </section>
 </main>
}
// La SPA è servita da StaticFiles senza fallback di routing: la pagina del telefono
// vive quindi nello stesso indirizzo, distinta dalla query ?scan=<id>.
const scanSession = sessionFromQuery();
createRoot(document.getElementById("root")!).render(
  scanSession ? <MobileScan/> : <App/>);
