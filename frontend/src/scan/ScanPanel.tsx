import React, {useCallback, useEffect, useRef, useState} from "react";
import {ScanApiError, Session, downloadScan, loadDesktopScan, saveDesktopScan, scanApi,
        scanGlbBase64} from "./api";
import {SECTORS} from "./coverage";

type Props = {
  onOutline: (outline: number[][], heightMm: number) => void;
  onClose: () => void;
  Info: React.ComponentType<{title: string; text: string}>;
  Viewer: React.ComponentType<{data?: string}>;
};

export default function ScanPanel({onOutline, onClose, Info, Viewer}: Props) {
  const [session, setSession] = useState<Session | null>(null);
  const [token, setToken] = useState("");
  const [mobileUrl, setMobileUrl] = useState("");
  const [qr, setQr] = useState("");
  const [unreachable, setUnreachable] = useState(false);
  const [thumbs, setThumbs] = useState<Record<string, string>>({});
  const [message, setMessage] = useState("Creazione sessione…");
  const [copied, setCopied] = useState(false);
  const [preview, setPreview] = useState("");
  const alive = useRef(true);
  const thumbsRef = useRef<Record<string, string>>({});

  useEffect(() => {
    alive.current = true;
    const show = (s: Session, saved: {token: string; mobile_url: string; qr_svg: string;
                                      lan_unreachable: boolean}) => {
      setSession(s); setToken(saved.token); setMobileUrl(saved.mobile_url); setQr(saved.qr_svg);
      setUnreachable(!!saved.lan_unreachable);
    };
    const fresh = () => scanApi.create()
      .then(created => {
        if (!alive.current) return;
        saveDesktopScan({id: created.session.id, token: created.token,
                         mobile_url: created.mobile_url, qr_svg: created.qr_svg,
                         lan_unreachable: created.lan_unreachable});
        show(created.session, created);
        setMessage("Inquadra il QR col telefono per iniziare.");
      })
      .catch((e: ScanApiError) => setMessage(`${e.message} ${e.hint}`));
    const saved = loadDesktopScan();
    if (!saved) { fresh(); }
    else scanApi.get(saved.id, saved.token)
      .then(s => { if (alive.current) { show(s, saved); setMessage("Scansione ripresa."); } })
      .catch(() => { saveDesktopScan(null); fresh(); });   // scaduta o cancellata
    return () => { alive.current = false; };
  }, []);

  // Polling: più semplice e robusto di un WebSocket, e basta per un aggiornamento
  // ogni paio di secondi mentre l'utente scatta col telefono.
  useEffect(() => {
    if (!session || !token) return;
    const timer = setInterval(async () => {
      try {
        const fresh = await scanApi.get(session.id, token);
        if (alive.current) setSession(fresh);
      } catch { /* la sessione può essere scaduta: lo dice il prossimo tentativo */ }
    }, 2500);
    return () => clearInterval(timer);
  }, [session?.id, token]);

  const reconstruct = useCallback(async () => {
    if (!session || !token) return;
    setMessage("");
    try {
      // il server avvia il lavoro e risponde subito: l'avanzamento arriva dal
      // polling, così una risposta persa non lascia più l'interfaccia bloccata
      setSession(await scanApi.reconstruct(session.id, token));
    } catch (e) {
      const err = e as ScanApiError;
      setMessage(`${err.message} ${err.hint}`);
    }
  }, [session?.id, token]);

  useEffect(() => {
    if (!session || !token) return;
    let cancelled = false;
    const missing = session.frames.filter(f => !thumbs[f.filename]);
    if (missing.length === 0) return;
    Promise.all(missing.map(async f =>
      [f.filename, await scanApi.frameBlobUrl(session.id, token, f.filename, 240)] as const))
      .then(pairs => { if (!cancelled) setThumbs(prev => ({...prev, ...Object.fromEntries(pairs)})); });
    return () => { cancelled = true; };
  }, [session?.frames.length, token]);

  useEffect(() => { thumbsRef.current = thumbs; }, [thumbs]);
  // gli object URL vanno rilasciati o restano appesi a ogni sessione
  useEffect(() => () => Object.values(thumbsRef.current)
    .forEach(url => url && URL.revokeObjectURL(url)), []);

  async function toggleFrame(frameId: string, state: string) {
    if (!session || !token) return;
    try {
      await scanApi.patchFrame(session.id, token, frameId,
                               {state: state === "excluded" ? "accepted" : "excluded"});
      setSession(await scanApi.get(session.id, token));
    } catch (e) {
      const err = e as ScanApiError;
      setMessage(`${err.message} ${err.hint}`);
    }
  }

  async function discard() {
    if (session && token) { try { await scanApi.remove(session.id, token); } catch {} }
    saveDesktopScan(null);
    onClose();
  }

  function download(extension: "stl" | "glb") {
    if (!session) return;
    downloadScan(session.id, token, extension)
      .catch((e: ScanApiError) => setMessage(`${e.message} Riprova.`));
  }

  const accepted = session?.frames.filter(f => f.state === "accepted") ?? [];
  const reconstruction = session?.reconstruction;
  const ready = reconstruction?.status === "done";
  // lo stato viene dalla sessione, non da una variabile locale: se la risposta del
  // POST si perde, il pannello continua comunque a seguire il lavoro reale
  const busy = reconstruction?.status === "running";
  const resultKey = ready ? `${session?.id}:${reconstruction?.bbox_mm?.join(",")}:${reconstruction?.volume_cm3}` : "";
  useEffect(() => {
    if (!resultKey || !session) { setPreview(""); return; }
    let cancelled = false;
    scanGlbBase64(session.id, token).then(data => { if (!cancelled) setPreview(data); });
    return () => { cancelled = true; };
  }, [resultKey]);
  const phaseLabels: Record<string, string> = {
    avvio: "avvio", calibrazione: "calibrazione della fotocamera",
    segmentazione: "ritaglio dell'oggetto nelle foto",
    hull_coarse: "ricostruzione del volume", hull_fine: "affinamento del volume",
    mesh: "creazione della superficie", completata: "completata",
  };
  const statusText = busy
    ? `Ricostruzione: ${phaseLabels[reconstruction?.phase || ""] || reconstruction?.phase || ""}`
      + ` · ${Math.round((reconstruction?.progress ?? 0) * 100)}%`
    : reconstruction?.status === "failed"
      ? `${reconstruction.error?.message ?? "Ricostruzione non riuscita."} `
        + `${reconstruction.error?.hint ?? ""}`
      : ready
        ? `Ricostruito · ${reconstruction?.bbox_mm?.map(v => v.toFixed(1)).join(" × ")} mm · `
          + `affidabilità ${Math.round((reconstruction?.confidence_score ?? 0) * 100)}%`
        : message;

  return (
    <div className="scanpanel">
      <div className="scanhead">
        <h2>Scansione 3D con smartphone
          <Info title="Scansione 3D" text={
            "Il telefono fa da fotocamera: inquadri il QR, scatti 8-16 foto girando attorno "
            + "all'oggetto appoggiato sul tappetino stampato, e il computer ricostruisce "
            + "l'ingombro 3D. Serve il tappetino A4 con i marker, stampato al 100%: "
            + "scaricalo col pulsante qui a destra. Le foto restano su questo server e "
            + "vengono cancellate da sole entro 24 ore; «Annulla» le elimina subito."}/>
        </h2>
        <div className="scanheadbtns">
          <a className="scanmat" href="/api/scan/mat.pdf" target="_blank" rel="noopener">
            Stampa il tappetino
          </a>
          <Info title="Tappetino di scansione" text={
            "Foglio A4 con i marker che danno la scala e la posizione della fotocamera. "
            + "Va stampato a grandezza reale: nelle opzioni di stampa scegli «Dimensioni "
            + "effettive» o «100%», mai «adatta alla pagina». Il telefono ti chiederà poi "
            + "di misurare col righello il segmento da 100 mm stampato sul foglio."}/>
          <button className="scanclose" onClick={onClose}
                  title="Nasconde il pannello: la scansione resta e si riprende riaprendolo">
            Chiudi
          </button>
          <button className="scanclose" onClick={discard}
                  title="Chiude la scansione ed elimina subito le foto caricate"
                  aria-label="Annulla la scansione ed elimina le foto">
            Annulla
          </button>
        </div>
      </div>

      <div className="scangrid">
        <div className="scanqr">
          {qr && <img alt="QR per collegare il telefono col computer" src={qr}/>}
          <div className="scanurl">
            <code>{mobileUrl.replace(/#.*$/, "#…")}</code>
            <button onClick={() => {
              navigator.clipboard?.writeText(mobileUrl);
              setCopied(true); setTimeout(() => setCopied(false), 1800);
            }}>{copied ? "Copiato" : "Copia indirizzo"}</button>
          </div>
          <p className={session?.paired ? "scanok" : "scanwait"}>
            {session?.paired ? "Telefono collegato" : "In attesa del telefono…"}
          </p>
          {mobileUrl.startsWith("http:") && (
            <p className="scanlan">Pagina senza HTTPS: il telefono potrà scattare solo una foto
              per volta. Per la scansione continua avvia il server così e apri l'indirizzo
              https://, accettando l'avviso sul certificato:
              <code>GF_HTTPS=1 ./run.sh</code></p>
          )}
          {unreachable && (
            <p className="scanlan">Il telefono non riesce a raggiungere questo indirizzo: il
              server è in ascolto solo sul computer. Riavvialo così, poi riapri questa
              schermata.
              <code>GF_HOST=0.0.0.0 ./run.sh</code></p>
          )}
        </div>

        <div className="scanstate">
          <div className="scanmetrics">
            <div><small>Foto valide</small><b>{accepted.length}</b></div>
            <div><small>Settori</small>
                 <b>{session?.coverage.covered_sectors.length ?? 0}/{SECTORS}</b></div>
            <div><small>Copertura</small>
                 <b>{Math.round((session?.coverage.coverage_score ?? 0) * 100)}%</b></div>
          </div>
          {session?.coverage.next_hint &&
            <p className="scanhint">{session.coverage.next_hint}</p>}

          {reconstruction && ready && (
            <dl className="scanresult">
              <div><dt>Ingombro</dt>
                   <dd>{reconstruction.bbox_mm?.map(v => v.toFixed(1)).join(" × ")} mm</dd></div>
              <div><dt>Altezza</dt>
                   <dd>{reconstruction.height_mm?.toFixed(1)} mm
                     {reconstruction.height_tolerance_mm
                       ? ` (fino a +${reconstruction.height_tolerance_mm.toFixed(1)})` : ""}</dd></div>
              <div><dt>Affidabilità</dt>
                   <dd>{Math.round((reconstruction.confidence_score ?? 0) * 100)}%</dd></div>
            </dl>
          )}
          {preview && <div className="scanviewer"><Viewer data={preview}/></div>}
          {reconstruction?.warnings?.length ? (
            <ul className="scanwarn">
              {reconstruction.warnings.map((w, i) => <li key={i}>{w}</li>)}
            </ul>
          ) : null}
        </div>
      </div>

      {!!session?.frames.length && (
        <div className="scangallery">
          {session!.frames.map(frame => (
            <button key={frame.frame_id} className={`scanthumb ${frame.state}`}
                    title={frame.quality.reasons.join(" · ") || "Scatto valido"}
                    onClick={() => toggleFrame(frame.frame_id, frame.state)}>
              <img src={thumbs[frame.filename] || ""} alt=""/>
              <span>{frame.pose ? `${Math.round(frame.pose.azimuth_deg)}° / `
                                  + `${Math.round(frame.pose.elevation_deg)}°` : "—"}</span>
            </button>
          ))}
        </div>
      )}

      <footer className="scanfoot">
        <p>{message || statusText}
          {busy && (
            <span className="scanbar" role="progressbar"
                  aria-valuenow={Math.round((reconstruction?.progress ?? 0) * 100)}>
              <span style={{width: `${Math.round((reconstruction?.progress ?? 0) * 100)}%`}}/>
            </span>
          )}
          {session && <small className="scanprivacy">Le foto restano su questo server e si
            cancellano da sole entro 24 ore. «Annulla» le elimina subito.</small>}
        </p>
        <div>
          {ready && <>
            <button onClick={() => download("stl")}>STL scansione</button>
            <button onClick={() => download("glb")}>GLB</button>
          </>}
          <button className="primary" disabled={busy || accepted.length < 2}
                  onClick={reconstruct}>
            {busy ? "Ricostruzione…" : "Ricostruisci"}
          </button>
          {ready && reconstruction?.footprint_mm && (
            <button className="primary"
                    onClick={() => { saveDesktopScan(null);
                                     onOutline(reconstruction.footprint_mm!,
                                               reconstruction.height_mm ?? 0); }}>
              Usa per il bin
            </button>
          )}
        </div>
      </footer>
    </div>
  );
}
