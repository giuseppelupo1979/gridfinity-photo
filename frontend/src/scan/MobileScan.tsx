import React, {useEffect, useRef, useState} from "react";
import {ScanApiError, Session, scanApi, sessionFromQuery, tokenFromHash} from "./api";
import {SECTORS, cameraCapability, coveredSectors} from "./coverage";
import {prepareShot} from "./image";

/** Anello dei settori: mostra a colpo d'occhio da dove si è già scattato. */
function OrbitRing({covered, sectors = SECTORS}: {covered: number[]; sectors?: number}) {
  const radius = 52, centre = 62;
  return (
    <svg width={124} height={124} viewBox="0 0 124 124" role="img"
         aria-label={`Copertura: ${covered.length} settori su ${sectors}`}>
      {Array.from({length: sectors}, (_, i) => {
        const from = (i / sectors) * 2 * Math.PI - Math.PI / 2;
        const to = ((i + 0.86) / sectors) * 2 * Math.PI - Math.PI / 2;
        const done = covered.includes(i);
        return <path key={i} fill="none" strokeWidth={10} strokeLinecap="round"
          stroke={done ? "#4caf7d" : "#d6d1c8"}
          d={`M ${centre + radius * Math.cos(from)} ${centre + radius * Math.sin(from)}
              A ${radius} ${radius} 0 0 1
              ${centre + radius * Math.cos(to)} ${centre + radius * Math.sin(to)}`}/>;
      })}
      <text x={centre} y={centre + 6} textAnchor="middle" fontSize="20" fontWeight="700"
            fill="#172126">{covered.length}/{sectors}</text>
    </svg>
  );
}

export default function MobileScan() {
  const id = sessionFromQuery()!;
  const [token] = useState(() => tokenFromHash(id));
  const [session, setSession] = useState<Session | null>(null);
  const [phase, setPhase] = useState<"connessione" | "tappetino" | "cattura">("connessione");
  const [message, setMessage] = useState("Collegamento al computer…");
  const [error, setError] = useState<{message: string; hint: string} | null>(null);
  const [busy, setBusy] = useState(false);
  const [lastReasons, setLastReasons] = useState<string[]>([]);
  const [ruler, setRuler] = useState("100");
  const [guide, setGuide] = useState(true);
  const input = useRef<HTMLInputElement>(null);
  const capability = useRef(cameraCapability()).current;

  useEffect(() => {
    // il token va tolto dalla barra: resterebbe nella cronologia e nei Referer
    if (location.hash) history.replaceState(null, "", location.pathname + location.search);
    if (!token) { setError({message: "Codice di sessione mancante.",
                            hint: "Riapri la pagina inquadrando il QR sul computer."}); return; }
    scanApi.pair(id, token)
      .then(s => { setSession(s); setPhase("tappetino"); setMessage(""); })
      .catch((e: ScanApiError) => {
        if (e.code === "already_paired") {
          scanApi.get(id, token).then(s => { setSession(s); setPhase("tappetino"); })
            .catch(() => setError({message: e.message, hint: e.hint}));
        } else setError({message: e.message, hint: e.hint});
      });
  }, [id, token]);

  async function confirmRuler() {
    if (!token) return;
    setBusy(true);
    try {
      await scanApi.setMatScale(id, token, parseFloat(ruler.replace(",", ".")));
      setPhase("cattura");
      setMessage("Appoggia l'oggetto al centro del tappetino e scatta la prima foto.");
      setError(null);
    } catch (e) {
      const err = e as ScanApiError;
      setError({message: err.message, hint: err.hint});
    } finally { setBusy(false); }
  }

  async function send(file: File) {
    if (!token) return;
    setBusy(true); setLastReasons([]);
    try {
      // Un iPhone recente scatta a 48 megapixel: senza ridurre, ogni foto pesa
      // una decina di MB e il server la rifiuta. La focale va letta prima, perché
      // il ridimensionamento su canvas cancella l'EXIF.
      const shot = await prepareShot(file);
      const result = await scanApi.upload(id, token, shot.blob, `${Date.now()}`,
                                          shot.focal35 ? {focal_35mm: shot.focal35} : {});
      setSession(result.session);
      setLastReasons(result.accepted ? [] : result.reasons);
      setMessage(result.accepted ? result.next_hint || "Scatto acquisito."
                                 : "Scatto non utilizzabile, rifallo.");
      if (result.accepted && navigator.vibrate) navigator.vibrate(40);
    } catch (e) {
      const err = e as ScanApiError;
      setError({message: err.message, hint: err.hint});
    } finally { setBusy(false); if (input.current) input.current.value = ""; }
  }

  if (error) return (
    <main className="mscan">
      <div className="mcard merr">
        <h1>Non si può proseguire</h1>
        <p>{error.message}</p>
        {error.hint && <p className="mhint">{error.hint}</p>}
      </div>
    </main>
  );

  const accepted = session?.frames.filter(f => f.state === "accepted") ?? [];
  const covered = coveredSectors(accepted.filter(f => f.pose)
    .map(f => ({azimuth_deg: f.pose!.azimuth_deg})));
  const bands = new Set(accepted.filter(f => f.pose)
    .map(f => Math.floor(f.pose!.elevation_deg / 22)));
  const lowDone = accepted.some(f => f.pose && f.pose.elevation_deg < 22);

  return (
    <main className="mscan">
      <header className="mhead">
        <b>GF</b><span>Scansione 3D<small>Gridfinity Photo</small></span>
      </header>

      {phase === "connessione" && <div className="mcard"><p>{message}</p></div>}

      {phase === "tappetino" && (
        <div className="mcard">
          <h1>Controlla la stampa</h1>
          <p>Misura col righello il segmento stampato sul tappetino e scrivi quanto è
             lungo <strong>davvero</strong>.</p>
          <p className="mhint">Serve perché una stampa ridotta (per esempio «adatta alla
             pagina») sbaglierebbe tutte le misure della stessa percentuale, e dalle foto
             non si può accorgersene.</p>
          <label className="mfield">
            Lunghezza misurata
            <span><input inputMode="decimal" value={ruler} aria-label="Lunghezza misurata in mm"
                         onChange={e => setRuler(e.target.value)}/> mm</span>
          </label>
          <button className="mbtn" disabled={busy} onClick={confirmRuler}>Continua</button>
        </div>
      )}

      {phase === "cattura" && (
        <>
          <div className="mcard mguide">
            <button className="mguidetoggle" onClick={() => setGuide(g => !g)}
                    aria-expanded={guide}>
              Come scattare {guide ? "▲" : "▼"}
            </button>
            {guide && (
              <ol>
                <li><strong>Oggetto al centro</strong> del tappetino, dentro il
                  rettangolo tratteggiato. Non spostarlo più fino alla fine.</li>
                <li><strong>Tutto il foglio nell'inquadratura</strong>, marker compresi:
                  se ne vede almeno due, la foto vale.</li>
                <li><strong>Gira attorno all'oggetto</strong> spostandoti di circa un
                  passo per volta, 8–16 foto in tutto. Non ruotare il tappetino: giri tu.</li>
                <li><strong>Metà foto dall'alto</strong> (inclinato ~45°) e
                  <strong> metà quasi a filo del tavolo</strong>: le foto basse sono le
                  uniche che misurano l'altezza.</li>
                <li>Una foto <strong>dall'alto a picco</strong> chiude la copertura.</li>
                <li>Luce diffusa, niente ombre nette; tieni fermo il telefono e non
                  usare lo zoom.</li>
              </ol>
            )}
          </div>

          <div className="mcard mring">
            <OrbitRing covered={covered}/>
            <div>
              <b>{accepted.length}</b> foto valide
              <small>{covered.length} settori su {SECTORS} · {bands.size} altezze</small>
              {!lowDone && <small className="mwarn">manca una vista bassa</small>}
            </div>
          </div>

          <div className="mcard">
            <p className="mnext">{message || session?.coverage.next_hint}</p>
            {lastReasons.length > 0 && (
              <ul className="mreasons" aria-live="polite">
                {lastReasons.map((reason, i) => <li key={i}>✕ {reason}</li>)}
              </ul>
            )}
          </div>

          <label className="mshoot">
            <input ref={input} type="file" accept="image/*" capture="environment"
                   disabled={busy}
                   onChange={e => e.target.files?.[0] && send(e.target.files[0])}/>
            <span>{busy ? "Invio…" : "Scatta"}</span>
          </label>

          <p className="mcap">{capability.why}</p>

          {accepted.length >= 8 && (
            <p className="mdone">Puoi fermarti: prosegui dal computer per la ricostruzione.
               Ogni foto in più stringe la misura.</p>
          )}
        </>
      )}
    </main>
  );
}
