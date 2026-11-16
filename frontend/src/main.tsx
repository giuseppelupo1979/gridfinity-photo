import React, {Suspense,lazy,useEffect,useRef,useState} from "react";
import {createRoot} from "react-dom/client";
import MobileScan from "./scan/MobileScan";
import {sessionFromQuery} from "./scan/api";
import {prepareShot} from "./scan/image";
import "./style.css";

type Analysis={analysis_id:string;outline_mm:number[][];bbox_mm:number[];area_mm2:number;preview_png_b64:string;parallax_scale:number;warnings:string[]};
const defaults={grid_x:3,grid_y:2,height_z:4,clearance_mm:.5,top_extra_mm:0,cavity_count:1,cavity_layout:"auto",pocket_depth_mm:null as number|null,floor_z_mm:5.95,rim_chamfer_mm:1.2,magnets:true,screws:false,magnet_chamfer:false,stacking_lip:false,lite_base:false,rest_pads:"none",pad_size_mm:12,pad_height_mm:4,finger_scallops:"none",scallop_radius_mm:11,scallop_depth_mm:9,scallop_width_mm:24,through_hole_mm:0,label_tab:"none",label_height_mm:8,label_depth_mm:2,embossed_text:"",text_depth_mm:.6,filename_prefix:"gridfinity_photo",raised_floor_mm:0};
const acqDefaults={object_height_mm:0,distance_mm:600,shadow_sensitivity:.5,shape_mode:"raw",smooth:false,corner_radius_mm:3};

// three.js sta in un modulo separato: la pagina del telefono non lo scarica mai
const LazyViewer=lazy(()=>import("./Viewer"));
function Viewer({data}:{data?:string}){return <Suspense fallback={<div className="viewer"/>}><LazyViewer data={data}/></Suspense>}
type Edit={x_mm:number,y_mm:number,radius_mm:number,mode:string};
type Profile={max_thickness_mm:number;raised_floor_mm:number;raised_ranges_mm:number[][];preview_png_b64:string;length_mm:number;flip:boolean};
type Acq=typeof acqDefaults;
const SHAPE_KEYS=["shape_mode","smooth","corner_radius_mm"];

let closeOpenInfo=()=>{};
const POP_W=238;
function Info({title,text}:{title:string;text:string}){
 // Fumetto in posizione fissa calcolata dall'icona e tenuta dentro la finestra: con il
 // posizionamento relativo al pannello usciva dallo schermo, a sinistra o in basso.
 const [pos,setPos]=useState<React.CSSProperties|null>(null);const ref=useRef<HTMLSpanElement>(null);
 useEffect(()=>{if(!pos)return;const close=()=>setPos(null);
  const h=(e:MouseEvent)=>{if(!ref.current?.contains(e.target as Node))close()};
  const k=(e:KeyboardEvent)=>{if(e.key==="Escape")close()};
  document.addEventListener("click",h);document.addEventListener("keydown",k);
  // un fumetto fisso non segue lo scorrimento del pannello: meglio chiuderlo
  window.addEventListener("scroll",close,true);window.addEventListener("resize",close);
  return()=>{document.removeEventListener("click",h);document.removeEventListener("keydown",k);window.removeEventListener("scroll",close,true);window.removeEventListener("resize",close)}},[pos]);
 function toggle(el:Element){
  if(pos){setPos(null);return}
  closeOpenInfo();closeOpenInfo=()=>setPos(null);
  const r=el.getBoundingClientRect(),m=8;
  const left=Math.min(Math.max(m,r.left-8),window.innerWidth-POP_W-m);
  const below=window.innerHeight-r.bottom,above=r.top;
  setPos(below>=240||below>=above
   ?{left,top:r.bottom+6,maxHeight:below-6-m}
   :{left,bottom:window.innerHeight-r.top+6,maxHeight:above-6-m});
 }
 return <span className="info" ref={ref}>
  <span role="button" tabIndex={0} aria-label={`Informazioni: ${title}`} aria-expanded={!!pos} className="infoi"
   onClick={e=>{e.preventDefault();e.stopPropagation();toggle(e.currentTarget)}}
   onKeyDown={e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();toggle(e.currentTarget)}}}>i</span>
  {pos&&<span className="infopop" role="tooltip" style={pos} onClick={e=>{e.preventDefault();e.stopPropagation()}}><b>{title}</b>{text}</span>}
 </span>
}

function Field({label,value,onChange,min=0,max=100,step=.1,unit="mm",info}:{label:string,value:number,onChange:(v:number)=>void,min?:number,max?:number,step?:number,unit?:string,info?:string}){
 return <label className="field"><span><span>{label}{info&&<Info title={label} text={info}/>}</span><small>{value} {unit}</small></span><input type="range" value={value} min={min} max={max} step={step} onChange={e=>onChange(+e.target.value)}/></label>
}

function App(){
 const [file,setFile]=useState<File>();const [source,setSource]=useState("");const [analysis,setAnalysis]=useState<Analysis>();const [params,setParams]=useState({...defaults});const [acq,setAcq]=useState({...acqDefaults});const [glb,setGlb]=useState<string>();const [job,setJob]=useState("");const [stale,setStale]=useState(false);const [fix,setFix]=useState<number[]|null>(null);const [busy,setBusy]=useState("");const [message,setMessage]=useState("Carica una foto per iniziare.");const [corners,setCorners]=useState<number[][]>([]);const img=useRef<HTMLImageElement>(null);const lastCorners=useRef<number[][]|undefined>(undefined);
 const [scanning,setScanning]=useState(false);
 // riferimenti all'ultimo stato: le analisi rimandate e i timer non devono usare valori vecchi
 const fileRef=useRef<File|undefined>(undefined);fileRef.current=file;
 const acqRef=useRef<Acq>(acq);acqRef.current=acq;
 const applied=useRef<Acq>(acq);            // misure dell'ultima analisi riuscita
 const edits=useRef<Edit[]>([]);            // pennello: va rispedito a ogni rianalisi
 const analyzing=useRef(false);const rerun=useRef<{manual?:number[][]}|null>(null);
 const genSeq=useRef(0);const recipeInput=useRef<HTMLInputElement>(null);
 // foto di profilo: spessore massimo e zone del fondo da rialzare (tasca a due livelli)
 const [profile,setProfile]=useState<Profile|null>(null);const profileRef=useRef<Profile|null>(null);profileRef.current=profile;const [zones,setZones]=useState<number[][][]>([]);
 const profileInput=useRef<HTMLInputElement>(null);
 const [brush,setBrush]=useState({mode:"off" as "off"|"add"|"erase",radius:4});const [cursor,setCursor]=useState<{x:number,y:number}|null>(null);const stroke=useRef<{x:number,y:number}[]>([]);const maskImg=useRef<HTMLImageElement>(null);
 const patch=(k:string,v:unknown)=>setParams(p=>({...p,[k]:v}));
 const patchA=(k:string,v:unknown)=>setAcq(a=>({...a,[k]:v}));
 const int=(v:string,min:number,max:number)=>Math.min(max,Math.max(min,Math.round(+v||min)));
 async function analyze(manual?:number[][]){
  const file=fileRef.current;if(!file)return;
  // Prima una modifica fatta durante un'altra elaborazione veniva scartata in silenzio:
  // ora si accoda e parte appena finisce quella in corso, con i valori più recenti.
  if(analyzing.current){rerun.current={manual};return}
  analyzing.current=true;
  const controller=new AbortController();
  const timeout=window.setTimeout(()=>controller.abort(),120_000);
  try{
   setBusy("Preparazione foto…");
   // 4000 px: a 2400 il foglio scendeva a ~0,15 mm per pixel, peggio della scala di lavoro
   const shot=await prepareShot(file,4000);
   const naturalWidth=img.current?.naturalWidth||shot.width;
   const naturalHeight=img.current?.naturalHeight||shot.height;
   const scaledCorners=manual?.length===4
    ?manual.map(([x,y])=>[x*shot.width/naturalWidth,y*shot.height/naturalHeight])
    :undefined;
   const fd=new FormData();
   fd.append("image",shot.blob,"foto.jpg");
   const a=acqRef.current;
   fd.append("options",JSON.stringify({corners:scaledCorners,...a,
    distance_mm:Math.max(100,a.distance_mm||600),object_height_mm:Math.max(0,a.object_height_mm||0),
    focal_35mm:shot.focal35,parallax_enabled:true,simplify_mm:.3,mask_edits:edits.current}));
   setBusy("Caricamento e analisi…");
   const slowHint=window.setTimeout(()=>setBusy(b=>b?"Sta impiegando più del solito… se compare una finestra di accesso, inserisci utente e password.":b),12_000);
   let r:Response;
   try{r=await fetch("/api/analyze",{method:"POST",body:fd,signal:controller.signal})}finally{window.clearTimeout(slowHint)}
   const contentType=r.headers.get("content-type")||"";
   const j=contentType.includes("application/json")?await r.json():null;
   if(!r.ok){
    const detail=j?[j.message,j.hint].filter(Boolean).join(" "):`Errore del server (${r.status}).`;
    if(j?.code==="object_not_found"&&edits.current.length){
     edits.current=[];setMessage(detail+" Le correzioni del pennello sono state azzerate.");return}
    setMessage(detail||"Non è stato possibile analizzare la foto.");
    if(j?.code==="sheet_not_found")setCorners([]);
    return;
   }
   if(!j)throw new Error("risposta del server non valida");
   applied.current=a;
   lastCorners.current=manual?.length===4?manual:undefined;
   setAnalysis(j);
   setMessage(j.warnings?.[0]||(profileRef.current?"Sagoma aggiornata con lo spessore della foto di lato."
    :"Sagoma rilevata. Se l'oggetto ha parti sollevate, aggiungi la foto di lato (passo 2 a sinistra)."));
   setCorners([]);
  }catch(error){
   const timedOut=error instanceof DOMException&&error.name==="AbortError";
   setMessage(timedOut
    ?"L’analisi ha impiegato troppo tempo. La foto è stata ridotta: controlla la connessione e riprova."
    :"Caricamento o analisi non riusciti. Controlla la connessione e riprova.");
  }finally{
   window.clearTimeout(timeout);
   setBusy("");analyzing.current=false;
   const again=rerun.current;rerun.current=null;
   if(again)analyze(again.manual);
  }
 }
 // Forma e levigatura agiscono sul contorno: si ricalcolano dalla maschera già sul
 // server in un attimo, invece di ricaricare e rianalizzare tutta la foto.
 async function reshape(){
  if(!analysis||!/^[0-9a-f]{32}$/.test(analysis.analysis_id))return;
  const a=acqRef.current;
  try{
   const r=await fetch("/api/mask/refine",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({analysis_id:analysis.analysis_id,edits:[],simplify_mm:.3,
     shape_mode:a.shape_mode,smooth:a.smooth,corner_radius_mm:a.corner_radius_mm})});
   const j=await r.json().catch(()=>null);
   if(!r.ok||!j){if(j?.code==="analysis_expired")analyze(lastCorners.current);else setMessage(j?`${j.message} ${j.hint}`:"Aggiornamento forma non riuscito.");return}
   applied.current={...applied.current,shape_mode:a.shape_mode,smooth:a.smooth,corner_radius_mm:a.corner_radius_mm};
   setAnalysis(x=>x&&({...x,outline_mm:j.outline_mm,preview_png_b64:j.preview_png_b64,bbox_mm:j.bbox_mm,area_mm2:j.area_mm2}));
   setMessage("Forma aggiornata. Il modello si rigenera.");
  }catch{setMessage("Server non raggiungibile: riprova.")}
 }
 async function generate(){if(!analysis)return;
  // Numero di sequenza: risposte arrivate fuori ordine non devono sostituire il
  // modello più recente con uno vecchio.
  const seq=++genSeq.current;setBusy("Generazione 3D…");
  try{
   const r=await fetch("/api/generate",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({outline_mm:analysis.outline_mm,params,raised_zones_mm:zones})});
   const j=await r.json().catch(()=>null);
   if(seq!==genSeq.current)return;
   if(!r.ok||!j){
    // il modello a schermo non corrisponde più ai parametri: marcalo e togli i download,
    // altrimenti si scarica un STL che non è quello impostato
    setStale(true);setJob("");
    setFix(j?.minimum_grid?[Math.max(params.grid_x,j.minimum_grid[0]),Math.max(params.grid_y,j.minimum_grid[1])]:null);
    setMessage(j?`${j.message} ${j.hint}`:`Errore del server (${r.status}).`);return}
   setStale(false);setFix(null);setGlb(j.mesh_glb_b64);setJob(j.job_id);
   setMessage([`Pronto · ${j.stats.volume_cm3} cm³ · ${j.stats.watertight?"chiuso":"errore mesh"}`,...(j.stats.warnings||[]),
    ...(profileRef.current?[]:["puoi già scaricare l'STL: la foto di lato è facoltativa"])].join(" · "));
  }catch{
   // prima un errore di rete lasciava «Generazione 3D…» a schermo per sempre
   if(seq===genSeq.current){setStale(true);setJob("");setMessage("Generazione non riuscita: controlla che il server sia acceso e riprova.")}
  }finally{if(seq===genSeq.current)setBusy("")}
 }
 useEffect(()=>{if(!analysis)return;const t=setTimeout(generate,700);return()=>clearTimeout(t)},[analysis,params,zones]);
 // la sagoma cambia (forma, pennello, rianalisi) o si inverte il verso: le zone vanno ricalcolate
 useEffect(()=>{if(!profile||!analysis)return;let stop=false;
  fetch("/api/profile/zones",{method:"POST",headers:{"Content-Type":"application/json"},
   body:JSON.stringify({outline_mm:analysis.outline_mm,ranges_mm:profile.raised_ranges_mm,flip:profile.flip})})
   .then(r=>r.ok?r.json():null).then(j=>{if(!stop&&j)setZones(j.raised_zones_mm)}).catch(()=>{});
  return()=>{stop=true}},[analysis?.outline_mm,profile]);
 async function loadProfile(f:File){
  if(!analysis){setMessage("Prima analizza la foto dall'alto: serve la lunghezza dell'oggetto.");return}
  setBusy("Analisi foto di profilo…");
  try{
   const shot=await prepareShot(f,2400);const fd=new FormData();
   fd.append("image",shot.blob,"profilo.jpg");
   fd.append("options",JSON.stringify({outline_mm:analysis.outline_mm,flip:false}));
   const r=await fetch("/api/profile",{method:"POST",body:fd});const j=await r.json().catch(()=>null);
   if(!r.ok||!j){setMessage(j?`${j.message} ${j.hint}`:`Errore del server (${r.status}).`);return}
   setProfile({...j,flip:false});setZones(j.raised_zones_mm);
   const max=j.max_thickness_mm;
   patchA("object_height_mm",max);
   setParams(p=>({...p,raised_floor_mm:j.raised_floor_mm,height_z:Math.max(1,Math.min(20,Math.ceil((max+6)/7)))}));
   setMessage(j.raised_floor_mm>0
    ?`Profilo: spessore massimo ${max} mm, fondo rialzato di ${j.raised_floor_mm} mm sotto la parte sollevata (in verde).`
    :`Profilo: spessore massimo ${max} mm. L'oggetto appoggia per tutta la lunghezza: fondo piatto.`);
  }catch{setMessage("Analisi della foto di profilo non riuscita: riprova.")}
  finally{setBusy("");if(profileInput.current)profileInput.current.value=""}
 }
 function dropProfile(){setProfile(null);setZones([]);setParams(p=>({...p,raised_floor_mm:0}))}
 useEffect(()=>{if(!file||!analysis)return;
  // confronto con l'ultima analisi applicata, non col render precedente: così una
  // modifica annullata dal debounce non va persa
  const changed=(Object.keys(acq) as (keyof Acq)[]).filter(k=>acq[k]!==applied.current[k]);
  if(!changed.length)return;
  const shapeOnly=changed.every(k=>SHAPE_KEYS.includes(k));
  const t=setTimeout(()=>shapeOnly?reshape():analyze(lastCorners.current),shapeOnly?200:700);return()=>clearTimeout(t)},[acq]);
 function applyScan(outline:number[][],heightMm:number){applyOutline(outline,"scan",heightMm)}
 function applyOutline(outline:number[][],origin:string,heightMm?:number){
  // l'impronta della scansione entra dove entrerebbe quella della foto: da qui in
  // poi il generatore del bin non sa (e non deve sapere) da dove arriva
  // La vecchia foto va disattivata prima di aggiornare `acq`: altrimenti l'effetto
  // che rianalizza la foto sovrascrive la scansione dopo 700 ms.
  if(source)URL.revokeObjectURL(source);
  setFile(undefined);setSource("");lastCorners.current=undefined;edits.current=[];setCorners([]);
  const xs=outline.map(p=>p[0]), ys=outline.map(p=>p[1]);
  setAnalysis({analysis_id:origin,outline_mm:outline,
   bbox_mm:[+(Math.max(...xs)-Math.min(...xs)).toFixed(2),+(Math.max(...ys)-Math.min(...ys)).toFixed(2)],
   area_mm2:0,preview_png_b64:"",parallax_scale:1,warnings:[]});
  setScanning(false);
  if(heightMm===undefined)return;
  patchA("object_height_mm",Math.round(heightMm*10)/10);
  const suggested=Math.max(1,Math.min(20,Math.ceil((heightMm+6)/7)));
  setParams(p=>({...p,height_z:suggested}));
  setMessage(`Scansione applicata · altezza ${heightMm.toFixed(1)} mm · altezza Z proposta ${suggested}`);
 }
 // La ricetta si scaricava ma non c'era modo di ricaricarla: ora ripristina sagoma e parametri.
 async function importRecipe(f:File){
  try{
   const recipe=JSON.parse(await f.text());
   const r=await fetch("/api/recipe/import",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({recipe_json:recipe})});
   const j=await r.json();
   if(!r.ok){setMessage(`${j.message} ${j.hint}`);return}
   applyOutline(j.outline_mm,"recipe");setParams({...defaults,...j.params});setProfile(null);setZones(j.raised_zones_mm||[]);
   setMessage("Ricetta caricata: sagoma e parametri ripristinati.");
  }catch{setMessage("File non leggibile: serve il JSON scaricato col pulsante «Ricetta».")}
  finally{if(recipeInput.current)recipeInput.current.value=""}
 }
 function redoCorners(){setAnalysis(undefined);setGlb(undefined);setJob("");setStale(false);setCorners([]);edits.current=[];lastCorners.current=undefined;
  setMessage("Clicca i quattro angoli del foglio sulla foto, in qualsiasi ordine.")}
 useEffect(()=>{if(file&&!analysis)analyze()},[file]);
 // Sul server la pagina è pubblica ma le richieste dell'app sono protette da Basic Auth:
 // senza credenziali il browser non le aveva ancora e la prima chiamata restava appesa
 // sul login (visto su un utente reale: «Caricamento e analisi…» per sempre). Una
 // richiesta protetta all'avvio fa comparire subito la finestra di accesso.
 useEffect(()=>{fetch("/api/health").then(r=>{if(r.status===401)setMessage("Accesso richiesto: ricarica la pagina e inserisci utente e password.")}).catch(()=>{})},[]);
 function choose(f:File){if(source)URL.revokeObjectURL(source);setFile(f);setSource(URL.createObjectURL(f));setAnalysis(undefined);setGlb(undefined);setJob("");setStale(false);setFix(null);lastCorners.current=undefined;edits.current=[];setCorners([]);applied.current=acqRef.current;setProfile(null);setZones([]);setParams(p=>({...p,raised_floor_mm:0}));setMessage("Foto pronta. Avvia il rilevamento.")}
 function clickCorner(e:React.MouseEvent){if(!img.current||!file||analysis)return;const r=img.current.getBoundingClientRect();const x=(e.clientX-r.left)*img.current.naturalWidth/r.width,y=(e.clientY-r.top)*img.current.naturalHeight/r.height;const next=[...corners,[x,y]];setCorners(next);if(next.length===4)analyze(next)}
 function brushPoint(e:React.PointerEvent){const el=maskImg.current!;const r=el.getBoundingClientRect();const portrait=el.naturalHeight>=el.naturalWidth;return {x:(e.clientX-r.left)/r.width*(portrait?210:297),y:(e.clientY-r.top)/r.height*(portrait?297:210)}}
 async function endStroke(){const pts=stroke.current;stroke.current=[];if(!analysis||!pts.length||brush.mode==="off")return;
  const stroke_=pts.map(p=>({x_mm:p.x,y_mm:p.y,radius_mm:brush.radius,mode:brush.mode}));
  try{
   const r=await fetch("/api/mask/refine",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({analysis_id:analysis.analysis_id,edits:stroke_,simplify_mm:.3})});const j=await r.json().catch(()=>null);
   if(!r.ok||!j){setMessage(j?`${j.message} ${j.hint}`:"Correzione non riuscita.");return}
   edits.current=[...edits.current,...stroke_];
  setAnalysis(a=>a&&({...a,outline_mm:j.outline_mm,preview_png_b64:j.preview_png_b64,bbox_mm:j.bbox_mm,area_mm2:j.area_mm2}));setMessage("Maschera corretta. Il modello si rigenera.")
  }catch{setMessage("Server non raggiungibile: la correzione non è stata applicata.")}}
 function brushDown(e:React.PointerEvent){if(brush.mode==="off")return;(e.target as Element).setPointerCapture(e.pointerId);stroke.current=[brushPoint(e)]}
 function brushMove(e:React.PointerEvent){const el=maskImg.current;if(!el)return;const r=el.getBoundingClientRect();setCursor({x:e.clientX-r.left,y:e.clientY-r.top});
  if(brush.mode==="off"||!stroke.current.length||!(e.buttons&1))return;const p=brushPoint(e);const last=stroke.current[stroke.current.length-1];if(Math.hypot(p.x-last.x,p.y-last.y)>brush.radius*.6)stroke.current.push(p)}
 return <main>
  <header><div><b>GF</b><span><strong>Gridfinity Photo</strong><small>Foto A4 → inserto stampabile</small></span></div><div className="meta"><span className="version">v{__APP_VERSION__}</span><span className="credit"><em>Sviluppato da </em><strong>Giuseppe Lupo</strong></span><i>100% locale</i></div></header>
  <section className="workspace">
   <aside>
    <h2>01 · Foto<Info title="Foto" text="Due foto, una sotto l'altra. La prima, dall'alto, dà la sagoma: oggetto appoggiato su un foglio A4 tutto visibile. La seconda, di lato, è facoltativa: serve solo se l'oggetto ha parti sollevate dal tavolo (i manici di una pinza) o spessore molto irregolare, e ne ricava spessore e rialzo del fondo."/></h2>
    <div className={`step ${analysis?"done":""}`}>
     <div className="stephead"><b>1</b><span><strong>Foto dall'alto</strong><small>oggetto su un foglio A4, foglio tutto visibile</small></span>{analysis&&<i aria-label="fatto">✓</i>}</div>
    <label className="drop" onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();const f=e.dataTransfer.files[0];if(f)choose(f)}}><input type="file" accept="image/*" onChange={e=>e.target.files?.[0]&&choose(e.target.files[0])}/><span>↑</span><strong>Trascina la foto A4</strong><small>JPEG o PNG · foglio interamente visibile</small></label>
     {file&&!analysis&&!busy&&<button className="primary" onClick={()=>analyze()}>Riprova il rilevamento</button>}
    </div>
    <div className={`step ${profile?"done":""} ${analysis?"":"locked"}`}>
     <div className="stephead"><b>2</b><span><strong>Foto di lato <em className="pill">facoltativa</em></strong><small>solo per oggetti con parti sollevate dal tavolo: altrimenti salta questo passo</small></span>{profile&&<i aria-label="fatto">✓</i>}<Info title="Come scattare la foto di lato" text="Lascia l'oggetto sul foglio, parallelo al lato lungo. Dietro metti in piedi un foglio bianco (appoggiato a un libro). Appoggia il telefono sul foglio davanti all'oggetto, con l'obiettivo a filo del piano, zoom 2×, e scatta dal bordo del foglio che nella foto dall'alto sta in basso. Niente marker: la scala viene dalla lunghezza già misurata dall'alto."/></div>
     <input ref={profileInput} type="file" accept="image/*" hidden onChange={e=>e.target.files?.[0]&&loadProfile(e.target.files[0])}/>
     {!analysis?<p className="muted">Si attiva dopo la foto dall'alto.</p>
     :!profile?<label className="drop small" onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();const f=e.dataTransfer.files[0];if(f)loadProfile(f)}} onClick={e=>{e.preventDefault();profileInput.current?.click()}}><span>↑</span><strong>Trascina la foto di lato</strong><small>facoltativa · telefono sul foglio, foglio bianco in piedi dietro</small></label>
     :<div className="profilebox">
      <img src={`data:image/png;base64,${profile.preview_png_b64}`} alt="Profilo laterale con linea del tavolo e parti sollevate"/>
      <div className="twocol">
       <label>Spessore massimo<input type="number" min="0" step="0.5" value={acq.object_height_mm} onChange={e=>{const v=Math.max(0,+e.target.value||0);patchA("object_height_mm",v);if(v>0)setParams(p=>({...p,height_z:Math.max(1,Math.min(20,Math.ceil((v+6)/7)))}))}}/></label>
       <label>Rialzo del fondo<input type="number" min="0" max="60" step="0.5" value={params.raised_floor_mm} onChange={e=>patch("raised_floor_mm",Math.min(60,Math.max(0,+e.target.value||0)))}/></label>
      </div>
      <div className="profilebtns">
       <button disabled={!profile.raised_ranges_mm.length} onClick={()=>setProfile(x=>x&&({...x,flip:!x.flip}))} title="Se la zona verde sta dal lato sbagliato della sagoma">Inverti verso</button>
       <button onClick={()=>profileInput.current?.click()}>Altra foto</button>
       <button onClick={dropProfile}>Rimuovi</button>
      </div>
     </div>}
    </div>
    <button className="scanstart" onClick={()=>recipeInput.current?.click()}>Carica ricetta salvata<Info title="Carica ricetta" text="Riapre un modello salvato col pulsante «Ricetta»: sagoma e parametri tornano come allora, pronti da modificare."/></button>
    <input ref={recipeInput} type="file" accept="application/json,.json" hidden onChange={e=>e.target.files?.[0]&&importRecipe(e.target.files[0])}/>
    <h2>02 · Misure e forma<Info title="Misure e forma" text="Parametri del rilevamento della sagoma. Se la foto è già stata analizzata, ogni modifica fa ripartire l'analisi da sola dopo un attimo."/></h2>
    <div className="twocol"><label>Altezza oggetto<Info title="Altezza oggetto" text="Altezza totale dell'oggetto in mm, misurata col calibro. Serve a due cose. Corregge la prospettiva: in foto la parte alta dell'oggetto è più vicina alla fotocamera e appare ingrandita (l'app considera metà altezza, dove di solito l'oggetto è più largo). E propone l'Altezza Z del contenitore, perché la tasca sia abbastanza profonda. Con 0 nessuna correzione e misure un po' abbondanti."/><input type="number" min="0" step="0.5" value={acq.object_height_mm} onChange={e=>{const h=Math.max(0,+e.target.value||0);patchA("object_height_mm",h);
      // l'altezza dell'oggetto decide anche quanto deve essere alto il contenitore
      if(h>0){const z=Math.max(1,Math.min(20,Math.ceil((h+6)/7)));setParams(p=>({...p,height_z:z}))}}}/></label><label>Distanza scatto<Info title="Distanza scatto" text="Distanza approssimativa fotocamera–foglio in mm. Usata per la correzione di parallasse quando la foto non contiene dati EXIF; se l'EXIF c'è, viene calcolata da sola."/><input type="number" min="100" step="10" value={acq.distance_mm} onChange={e=>patchA("distance_mm",+e.target.value||0)} onBlur={()=>patchA("distance_mm",Math.max(100,acq.distance_mm||600))}/></label></div>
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
    <div className="checks"><label><input type="checkbox" checked={params.magnets&&!params.lite_base} disabled={params.lite_base} onChange={e=>patch("magnets",e.target.checked)}/>Magneti Ø6,5<Info title="Magneti Ø6,5" text="Fori Ø6,5 × 2,4 mm sotto i quattro angoli di ogni piedino, per i magneti standard Gridfinity: il bin resta ancorato alla base."/></label><label><input type="checkbox" checked={params.screws&&!params.lite_base} disabled={params.lite_base} onChange={e=>patch("screws",e.target.checked)}/>Viti M3<Info title="Viti M3" text="Fori Ø3 mm profondi 6 negli stessi punti dei magneti, per fissare il bin alla base con viti M3."/></label><label><input type="checkbox" checked={params.magnet_chamfer} disabled={!params.magnets||params.lite_base} onChange={e=>patch("magnet_chamfer",e.target.checked)}/>Smusso magneti<Info title="Smusso magneti" text="Svasatura conica all'imbocco dei fori magnete: inserimento più facile e primo layer più pulito. Attivo solo con i magneti."/></label><label><input type="checkbox" checked={params.stacking_lip} onChange={e=>patch("stacking_lip",e.target.checked)}/>Stacking lip<Info title="Stacking lip" text="Bordo superiore sagomato col profilo Gridfinity: un altro bin appoggiato sopra si centra da solo e resta impilato. Aggiunge 4,75 mm all'altezza."/></label><label><input type="checkbox" checked={params.lite_base} onChange={e=>patch("lite_base",e.target.checked)}/>Base lite<Info title="Base lite" text="Svuota da sotto i piedini di ogni cella, lasciando pareti da 1,2 mm e un fondo pieno sotto la tasca: meno materiale e tempo di stampa. Non compatibile con magneti e viti, che cadrebbero nel vuoto."/></label></div>
   </aside>
   <article>
    <div className="stage">
     {analysis&&!analysis.preview_png_b64?<div className="viewerwrap solo"><Viewer data={glb}/>{stale&&<span className="stale">Modello non aggiornato: non corrisponde ai parametri attuali</span>}</div>:!source?<div className="empty"><span>42</span><h1>Dal profilo reale<br/>al bin perfetto.</h1><ol className="howto"><li>Trascina a sinistra la <b>foto dall'alto</b>: oggetto su un foglio A4.</li><li>Se l'oggetto ha parti sollevate, aggiungi la <b>foto di lato</b>.</li><li>Regola il contenitore e scarica l'<b>STL</b>.</li></ol><p className="by">Progettato e sviluppato da Giuseppe Lupo</p></div>:analysis?<div className="split"><div>
      <div className="brushbar">
       <button className={brush.mode==="add"?"active":""} onClick={()=>setBrush(b=>({...b,mode:b.mode==="add"?"off":"add"}))}>+ Aggiungi</button>
       <button className={brush.mode==="erase"?"active":""} onClick={()=>setBrush(b=>({...b,mode:b.mode==="erase"?"off":"erase"}))}>− Cancella</button>
       <input type="range" min={1} max={20} step={1} value={brush.radius} onChange={e=>setBrush(b=>({...b,radius:+e.target.value}))}/><small>{brush.radius} mm</small>
       <button onClick={redoCorners} title="Torna alla foto e clicca a mano i quattro angoli del foglio">Ridefinisci angoli</button>
       <Info title="Pennello di correzione" text="Corregge la maschera rilevata: «+ Aggiungi» include zone mancanti (parti chiare dell'oggetto), «− Cancella» rimuove ombre o sbavature. Regola il raggio col cursore e trascina direttamente sul disegno: contorno, misure e modello 3D si aggiornano da soli."/>
      </div>
      <div className="maskwrap" style={{cursor:brush.mode==="off"?"default":"none"}} onPointerDown={brushDown} onPointerMove={brushMove} onPointerUp={endStroke} onPointerLeave={()=>setCursor(null)}>
       <div className="maskstack">
        <img ref={maskImg} src={`data:image/png;base64,${analysis.preview_png_b64}`} draggable={false}/>
        {zones.length>0&&params.raised_floor_mm>0&&(()=>{const el=maskImg.current;const portrait=!el||el.naturalHeight>=el.naturalWidth;const W=portrait?210:297,H=portrait?297:210;
         return <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" aria-hidden="true">{zones.map((z,i)=><polygon key={i} points={z.map(([x,y])=>`${x},${-y}`).join(" ")}/>)}</svg>})()}
       </div>
       {cursor&&brush.mode!=="off"&&(()=>{const el=maskImg.current;const scale=el?el.getBoundingClientRect().width/(el.naturalHeight>=el.naturalWidth?210:297):2;return <span className="brushcursor" style={{left:cursor.x,top:cursor.y,width:brush.radius*2*scale,height:brush.radius*2*scale,borderColor:brush.mode==="add"?"#4caf7d":"#ed684b"}}/>})()}
      </div>
      <small>{brush.mode==="off"?"Contorno rilevato · scala 0,1 mm/px":"Trascina sul disegno per correggere la maschera"}</small>
     </div><div className="viewerwrap"><Viewer data={glb}/>{stale&&<span className="stale">Modello non aggiornato: non corrisponde ai parametri attuali</span>}</div></div>:<div className="photo"><img ref={img} src={source} onClick={clickCorner}/>{corners.map((p,i)=><span key={i} style={{left:`${p[0]/(img.current?.naturalWidth||1)*100}%`,top:`${p[1]/(img.current?.naturalHeight||1)*100}%`}}>{i+1}</span>)}<small>{corners.length?`Angolo ${corners.length} di 4: continua a cliccare`:"Anteprima foto · se il foglio non viene trovato, clicca i suoi quattro angoli"}</small>{corners.length>0&&<button className="cornerreset" onClick={e=>{e.stopPropagation();setCorners([])}}>Annulla angoli</button>}</div>}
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
