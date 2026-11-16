import React, {useEffect, useRef, useState} from "react";
import {GuideResult, ScanApiError, Session, scanApi, sessionFromQuery, tokenFromHash} from "./api";
import {SECTORS, cameraCapability, coveredSectors} from "./coverage";
import {prepareShot} from "./image";

type SensorStatus = "idle" | "requesting" | "active" | "denied" | "unsupported";
type SensorReading = {
  heading: number | null;
  compassAccuracy: number | null;
  elevation: number | null;
  stable: boolean;
  rotationRate: number | null;
};

const emptySensors: SensorReading = {
  heading: null, compassAccuracy: null, elevation: null, stable: true, rotationRate: null,
};

function normaliseAngle(value: number) {
  return ((value % 360) + 360) % 360;
}

function angleDelta(target: number, current: number) {
  return ((target - current + 540) % 360) - 180;
}

function circularBlend(previous: number, next: number, nextWeight = .25) {
  const delta = angleDelta(next, previous);
  return normaliseAngle(previous + delta * nextWeight);
}

function cardinal(heading: number) {
  const names = ["N", "NE", "E", "SE", "S", "SO", "O", "NO"];
  return names[Math.round(normaliseAngle(heading) / 45) % names.length];
}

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

function canvasBlob(canvas: HTMLCanvasElement, quality: number) {
  return new Promise<Blob | null>(
    resolve => canvas.toBlob(resolve, "image/jpeg", quality));
}

function freezeVideoFrame(video: HTMLVideoElement, maxLongSide = 1920) {
  const scale = Math.min(1, maxLongSide / Math.max(video.videoWidth, video.videoHeight));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
  canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
  const context = canvas.getContext("2d");
  if (!context) throw new Error("canvas non disponibile");
  context.drawImage(video, 0, 0, canvas.width, canvas.height);
  return {
    /** Valuta una copia leggera, ma conserva immutato il fotogramma originale. */
    preview: async () => {
      const previewScale = Math.min(1, 720 / Math.max(canvas.width, canvas.height));
      const preview = document.createElement("canvas");
      preview.width = Math.max(1, Math.round(canvas.width * previewScale));
      preview.height = Math.max(1, Math.round(canvas.height * previewScale));
      const previewContext = preview.getContext("2d");
      if (!previewContext) throw new Error("anteprima non disponibile");
      previewContext.drawImage(canvas, 0, 0, preview.width, preview.height);
      const blob = await canvasBlob(preview, 0.72);
      if (!blob) throw new Error("anteprima non disponibile");
      return blob;
    },
    /** Se la guida accetta l'anteprima, invia esattamente lo stesso istante. */
    photo: async () => {
      const blob = await canvasBlob(canvas, 0.92);
      if (!blob) throw new Error("fotogramma non disponibile");
      return blob;
    },
  };
}

async function videoBlob(video: HTMLVideoElement, maxLongSide: number) {
  return freezeVideoFrame(video, maxLongSide).photo();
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
  const [rulerError, setRulerError] = useState<{message: string; hint: string} | null>(null);
  const [guide, setGuide] = useState(true);
  const [assisted, setAssisted] = useState(() => cameraCapability().mode === "live");
  const [continuous, setContinuous] = useState(true);
  const [pauseReason, setPauseReason] = useState("");
  const [liveGuide, setLiveGuide] = useState<GuideResult | null>(null);
  const [sensorStatus, setSensorStatus] = useState<SensorStatus>("idle");
  const [sensors, setSensors] = useState<SensorReading>(emptySensors);
  const [compassCalibrated, setCompassCalibrated] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const guideBusy = useRef(false);
  const captureBusy = useRef(false);
  const wasGuideReady = useRef(false);
  const sensorsRef = useRef<SensorReading>(emptySensors);
  const compassOffset = useRef<number | null>(null);
  const lastMotionUpdate = useRef(0);
  const lastOrientationUpdate = useRef(0);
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

  // Lo schermo che si spegne a metà giro interrompe camera e invio: lo si tiene acceso
  // finché si scatta. Il blocco cade da solo quando la scheda va in secondo piano.
  useEffect(() => {
    if (phase !== "cattura") return;
    type Lock = {release: () => Promise<void>};
    const nav = navigator as Navigator & {wakeLock?: {request: (t: "screen") => Promise<Lock>}};
    let lock: Lock | null = null, stopped = false;
    const acquire = () => {
      if (document.visibilityState !== "visible" || !nav.wakeLock) return;
      nav.wakeLock.request("screen")
        .then(l => { if (stopped) l.release().catch(() => {}); else lock = l; })
        .catch(() => {});
    };
    acquire();
    document.addEventListener("visibilitychange", acquire);
    return () => {
      stopped = true;
      document.removeEventListener("visibilitychange", acquire);
      lock?.release().catch(() => {});
    };
  }, [phase]);

  useEffect(() => {
    if (phase !== "cattura" || !assisted || capability.mode !== "live") return;
    let cancelled = false;
    navigator.mediaDevices.getUserMedia({
      video: {facingMode: {ideal: "environment"},
              width: {ideal: 2560}, height: {ideal: 1920}},
      audio: false,
    }).then(media => {
      if (cancelled) { media.getTracks().forEach(t => t.stop()); return; }
      stream.current = media;
      if (video.current) {
        video.current.srcObject = media;
        video.current.play().catch(() => {});
      }
    }).catch(() => {
      setAssisted(false);
      setMessage("Fotocamera live non disponibile: puoi continuare con il pulsante Scatta.");
    });
    return () => {
      cancelled = true;
      stream.current?.getTracks().forEach(t => t.stop());
      stream.current = null;
    };
  }, [phase, assisted, capability.mode]);

  useEffect(() => {
    if (phase !== "cattura" || !assisted || !token) return;
    const timer = window.setInterval(() => inspectLiveFrame(), continuous ? 400 : 850);
    return () => window.clearInterval(timer);
  }, [phase, assisted, token, sensorStatus, continuous]);

  useEffect(() => {
    if (sensorStatus !== "active") return;

    const orientation = (event: DeviceOrientationEvent) => {
      const now = performance.now();
      if (now - lastOrientationUpdate.current < 100) return;
      lastOrientationUpdate.current = now;
      const ios = event as DeviceOrientationEvent & {
        webkitCompassHeading?: number;
        webkitCompassAccuracy?: number;
      };
      let heading: number | null = null;
      if (typeof ios.webkitCompassHeading === "number") {
        heading = normaliseAngle(ios.webkitCompassHeading);
      } else if (event.absolute && typeof event.alpha === "number") {
        heading = normaliseAngle(360 - event.alpha);
      }
      if (heading === null) return;
      const next = {
        ...sensorsRef.current,
        heading,
        compassAccuracy: typeof ios.webkitCompassAccuracy === "number"
          ? ios.webkitCompassAccuracy : null,
      };
      sensorsRef.current = next; setSensors(next);
    };

    const motion = (event: DeviceMotionEvent) => {
      const now = performance.now();
      if (now - lastMotionUpdate.current < 100) return;
      lastMotionUpdate.current = now;
      const gravity = event.accelerationIncludingGravity;
      let elevation: number | null = sensorsRef.current.elevation;
      if (gravity?.x != null && gravity.y != null && gravity.z != null) {
        const length = Math.hypot(gravity.x, gravity.y, gravity.z);
        if (length > 1) {
          // La componente di gravità perpendicolare allo schermo cresce quando la
          // fotocamera guarda il tavolo: 0° a filo, 90° dall'alto.
          elevation = Math.asin(Math.min(1, Math.abs(gravity.z) / length)) * 180 / Math.PI;
        }
      }
      const rate = event.rotationRate;
      const rotationRate = rate
        ? Math.hypot(rate.alpha ?? 0, rate.beta ?? 0, rate.gamma ?? 0) : null;
      const stable = rotationRate === null || rotationRate < 18;
      const next = {...sensorsRef.current, elevation, rotationRate, stable};
      sensorsRef.current = next; setSensors(next);
    };

    window.addEventListener("deviceorientation", orientation, true);
    window.addEventListener("devicemotion", motion, true);
    return () => {
      window.removeEventListener("deviceorientation", orientation, true);
      window.removeEventListener("devicemotion", motion, true);
    };
  }, [sensorStatus]);

  async function enableSensors() {
    type PermissionConstructor = {
      requestPermission?: () => Promise<"granted" | "denied">;
    };
    const orientation = window.DeviceOrientationEvent as unknown as
      PermissionConstructor | undefined;
    const motion = window.DeviceMotionEvent as unknown as PermissionConstructor | undefined;
    if (!window.isSecureContext || (!orientation && !motion)) {
      setSensorStatus("unsupported");
      return;
    }
    setSensorStatus("requesting");
    try {
      const ask = async (api: PermissionConstructor | undefined) => {
        if (!api) return false;
        return api.requestPermission
          ? (await api.requestPermission.call(api)) === "granted"
          : true;
      };
      const [orientationGranted, motionGranted] = await Promise.all([
        ask(orientation), ask(motion),
      ]);
      setSensorStatus(orientationGranted || motionGranted ? "active" : "denied");
    } catch {
      setSensorStatus("denied");
    }
  }

  async function confirmRuler() {
    if (!token) return;
    const measured = parseFloat(ruler.replace(",", "."));
    if (!Number.isFinite(measured) || measured <= 0) {
      setRulerError({message: "Scrivi la lunghezza in millimetri.", hint: "Per esempio 100 o 99,5."});
      return;
    }
    setBusy(true);
    try {
      await scanApi.setMatScale(id, token, measured);
      setPhase("cattura");
      setMessage("Appoggia l’oggetto al centro e cammina lentamente: la scansione parte da sola.");
      setRulerError(null);
    } catch (e) {
      // Errore mostrato nella scheda, non a tutto schermo: un refuso nel numero
      // lasciava una pagina senza via d'uscita se non riscansionare il QR.
      const err = e as ScanApiError;
      setRulerError({message: err.message, hint: err.hint});
    } finally { setBusy(false); }
  }

  async function send(file: File | Blob, captureMode: "manual" | "continuous" = "manual") {
    if (!token) return;
    setBusy(true); captureBusy.current = true; setLastReasons([]);
    try {
      // Un iPhone recente scatta a 48 megapixel: senza ridurre, ogni foto pesa
      // una decina di MB e il server la rifiuta. La focale va letta prima, perché
      // il ridimensionamento su canvas cancella l'EXIF.
      const shot = file instanceof File ? await prepareShot(file) : null;
      const result = await scanApi.upload(
        id, token, shot?.blob ?? file, `${Date.now()}`,
        {...(shot?.focal35 ? {focal_35mm: shot.focal35} : {}),
         capture_mode: captureMode});
      setSession(result.session);
      setLastReasons(result.accepted ? result.warnings ?? [] : result.reasons);
      setMessage(result.accepted ? result.next_hint || "Scatto acquisito."
                                 : "Scatto non utilizzabile, rifallo.");
      setLiveGuide(null);
      wasGuideReady.current = false;
      if (result.accepted && navigator.vibrate) navigator.vibrate(40);
      const acceptedFrames = result.session.frames.filter(f => f.state === "accepted");
      const acceptedCount = acceptedFrames.length;
      // senza almeno tre viste basse l'altezza esce sovrastimata di decine di mm:
      // prima la scansione si fermava da sola dicendo «copertura sufficiente» lo stesso
      const lowViews = acceptedFrames.filter(f => f.pose && f.pose.elevation_deg < 22).length;
      const complete = lowViews >= 3 && (acceptedCount >= 16
        || (acceptedCount >= 10 && result.session.coverage.coverage_score >= 0.8));
      // solo le foto valide: quelle scartate il server le elimina da solo per fare posto
      const nearlyFull = acceptedCount >= result.session.limits.max_frames - 1;
      if (captureMode === "continuous" && (complete || nearlyFull)) {
        setContinuous(false);
        const why = complete
          ? "Copertura sufficiente: ora premi «Ricostruisci» sul computer."
          : lowViews < 3
            ? "Limite di foto quasi raggiunto e mancano viste basse: dal computer escludi "
              + "qualche foto dall'alto, poi riprendi col telefono quasi a filo del tavolo."
            : "Limite di foto quasi raggiunto: ora premi «Ricostruisci» sul computer.";
        setPauseReason(why); setMessage(why);
        if (navigator.vibrate) navigator.vibrate([60, 50, 120]);
      }
    } catch (e) {
      const err = e as ScanApiError;
      setLastReasons([err.message || "Invio non riuscito."]);
      setMessage(err.hint || "Controlla la connessione e riprova: la sessione è ancora attiva.");
    } finally {
      setBusy(false); captureBusy.current = false;
      if (input.current) input.current.value = "";
    }
  }

  async function inspectLiveFrame() {
    if (!token || guideBusy.current || captureBusy.current || !video.current
        || video.current.readyState < 2) return;
    guideBusy.current = true;
    try {
      // Il candidato resta congelato mentre il server valuta l'anteprima: se è
      // valido carichiamo proprio quel fotogramma, non uno scattato più tardi.
      const frozen = freezeVideoFrame(video.current, continuous ? 1920 : 2400);
      const result = await scanApi.guide(id, token, await frozen.preview());
      const sensor = sensorsRef.current;
      if (result.pose && sensor.heading !== null
          && (sensor.compassAccuracy === null || sensor.compassAccuracy <= 35)) {
        const observed = normaliseAngle(sensor.heading - result.pose.azimuth_deg);
        compassOffset.current = compassOffset.current === null
          ? observed : circularBlend(compassOffset.current, observed);
        setCompassCalibrated(true);
      }
      // Durante il giro continuo il controllo ottico della nitidezza è decisivo:
      // il giroscopio blocca solo movimenti rapidi, non la camminata lenta.
      const sensorStable = sensorStatus !== "active" || (continuous
        ? sensor.rotationRate === null || sensor.rotationRate < 28
        : sensor.stable);
      const ready = result.ready && sensorStable;
      setLiveGuide({...result, ready});
      if (continuous && ready && !wasGuideReady.current && navigator.vibrate) navigator.vibrate(25);
      wasGuideReady.current = ready;
      setMessage(!sensorStable
        ? "Rallenta il movimento e tieni fermo l’iPhone."
        : result.hint);
      if (continuous && ready) {
        await send(await frozen.photo(), "continuous");
      }
    } catch {
      // Un singolo controllo perso non deve interrompere la cattura.
      wasGuideReady.current = false;
    } finally { guideBusy.current = false; }
  }

  async function captureLive() {
    if (captureBusy.current || !video.current) return;
    const track = stream.current?.getVideoTracks()[0];
    const ImageCaptureCtor = (window as unknown as {
      ImageCapture?: new (track: MediaStreamTrack) => {takePhoto: () => Promise<Blob>}
    }).ImageCapture;
    try {
      if (track && ImageCaptureCtor) {
        const photo = await new ImageCaptureCtor(track).takePhoto();
        // takePhoto può restituire il JPEG pieno da 48 MP: passa dalla stessa
        // riduzione e lettura EXIF usata dallo scatto manuale.
        await send(new File([photo], "scatto-assistito.jpg",
                            {type: photo.type || "image/jpeg"}), "manual");
      } else {
        await send(await videoBlob(video.current, 2400), "manual");
      }
    } catch {
      setLastReasons(["Scatto automatico non riuscito."]);
      setMessage("Resta nella posizione corrente e premi Scatta.");
    }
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
  const sensorTarget = session?.coverage.missing_views[0] ?? null;
  const desiredHeading = sensorTarget && compassOffset.current !== null
    ? normaliseAngle(sensorTarget.azimuth_deg + compassOffset.current) : null;
  const headingDelta = desiredHeading !== null && sensors.heading !== null
    ? angleDelta(desiredHeading, sensors.heading) : null;
  const elevationDelta = sensorTarget && sensors.elevation !== null
    ? sensorTarget.elevation_deg - sensors.elevation : null;
  const poseHeadingDelta = sensorTarget && liveGuide?.pose
    ? angleDelta(sensorTarget.azimuth_deg, liveGuide.pose.azimuth_deg) : headingDelta;
  const poseElevationDelta = sensorTarget && liveGuide?.pose
    ? sensorTarget.elevation_deg - liveGuide.pose.elevation_deg : elevationDelta;
  const markersReady = liveGuide?.checks.markers?.ok ?? false;
  const motionTooFast = sensorStatus === "active" && (continuous
    ? sensors.rotationRate !== null && sensors.rotationRate >= 28
    : !sensors.stable);
  const overlayMode = !continuous
    ? "paused"
    : liveGuide?.ready
    ? "ready"
    : motionTooFast
      ? "steady"
      : !markersReady
        ? "frame"
        : poseHeadingDelta !== null && Math.abs(poseHeadingDelta) > 18
          ? poseHeadingDelta > 0 ? "right" : "left"
          : poseElevationDelta !== null && Math.abs(poseElevationDelta) > 12
            ? poseElevationDelta > 0 ? "up" : "down"
            : "quality";
  const overlayContent = {
    // il motivo della pausa va dove si sta guardando, cioè sulla fotocamera
    paused: {symbol: "Ⅱ", label: pauseReason || "Scansione in pausa"},
    ready: {symbol: "✓", label: continuous ? "Fotogramma acquisito" : "Pronto: resta fermo"},
    steady: {symbol: "◎", label: "Rallenta e tieni fermo"},
    frame: {symbol: "⌗", label: "Inquadra tutto il tappetino"},
    right: {symbol: "↻", label: "Continua lentamente verso destra"},
    left: {symbol: "↺", label: "Continua lentamente verso sinistra"},
    up: {symbol: "↑", label: "Continua il giro tenendo il telefono più alto"},
    down: {symbol: "↓", label: "Continua il giro abbassando il telefono"},
    quality: {symbol: "◎", label: liveGuide?.hint || "Mantieni l’oggetto nel mirino"},
  }[overlayMode];
  const directionText = headingDelta === null
    ? "Inquadra il tappetino per calibrare la bussola."
    : Math.abs(headingDelta) <= 18
      ? "Direzione corretta."
      : `${headingDelta > 0 ? "Segui lentamente ↻" : "Segui lentamente ↺"}: `
        + "la foto utile verrà scelta automaticamente.";
  const elevationText = elevationDelta === null
    ? "Elevazione in attesa."
    : Math.abs(elevationDelta) <= 12
      ? "Altezza corretta."
      : elevationDelta > 0
        ? "Alza gradualmente il telefono mentre continui il giro."
        : "Abbassa gradualmente il telefono mentre continui il giro.";

  return (
    <main className="mscan">
      <header className="mhead">
        <b>GF</b><span>Scansione 3D<small>Gridfinity Photo · v{__APP_VERSION__}</small></span>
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
                         onChange={e => { setRuler(e.target.value); setRulerError(null); }}/> mm</span>
          </label>
          {rulerError && <p className="mwarn" role="alert">{rulerError.message} {rulerError.hint}</p>}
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
                  ne servono almeno due interi, con uno solo la posizione è ambigua.</li>
                <li>Premi <strong>Riprendi scansione continua</strong>, poi
                  <strong> cammina lentamente</strong> attorno all’oggetto. Non fermarti
                  per scattare: l’app sceglie da sola gli istanti migliori.</li>
                <li>Fai un giro col telefono <strong>quasi a filo del tavolo</strong> e
                  un secondo giro più in alto, inclinato di circa 45°. Le viste basse
                  sono indispensabili per misurare l’altezza.</li>
                <li>Una foto <strong>dall'alto a picco</strong> chiude la copertura.</li>
                <li>Luce diffusa, niente ombre nette; tieni fermo il telefono e non
                  usare lo zoom.</li>
              </ol>
            )}
          </div>

          {capability.mode === "live" && (
            <div className="mcard massist">
              <div className="massisthead">
                <div><strong>Scatto assistito</strong>
                  <small>Cammina lentamente: sceglie e salva da solo i fotogrammi migliori.</small>
                </div>
                <label className="mswitch">
                  <input type="checkbox" checked={assisted}
                         onChange={e => setAssisted(e.target.checked)}/>
                  <span>{assisted ? "Attivo" : "Spento"}</span>
                </label>
              </div>
              {assisted && <>
                <div className="mlive">
                  <video ref={video} playsInline muted autoPlay/>
                  <div className={`maroverlay ${overlayMode}`} role="status"
                       aria-live="polite" aria-label={overlayContent.label}>
                    <span className="mararrow" aria-hidden="true">{overlayContent.symbol}</span>
                    <strong>{overlayContent.label}</strong>
                    {overlayMode === "ready" &&
                      <small>Salvataggio automatico</small>}
                  </div>
                  <div className={`mlivestate ${liveGuide?.ready ? "ready" : ""}`}>
                    {!continuous ? "In pausa"
                      : liveGuide?.ready ? "Acquisizione automatica"
                      : "Cammina lentamente attorno all’oggetto"}
                    </div>
                </div>
                <button className={`mbtn msweep ${continuous ? "active" : ""}`}
                        disabled={busy}
                        onClick={() => {
                          setContinuous(value => !value); setPauseReason("");
                          setMessage(continuous
                            ? "Scansione continua in pausa."
                            : "Cammina lentamente attorno all’oggetto: le foto vengono scelte da sole.");
                        }}>
                  {continuous ? "Ⅱ Pausa scansione continua" : "▶ Riprendi scansione continua"}
                </button>
                {sensorStatus !== "active" ? (
                  <div className="msensorinvite">
                    <p><strong>Guida con i sensori dell’iPhone</strong>
                      Bussola, accelerometro e giroscopio possono indicare la
                      direzione successiva e aspettare che il telefono sia fermo.</p>
                    {sensorStatus === "denied" || sensorStatus === "unsupported"
                      ? <small>{sensorStatus === "denied"
                          ? "Permesso non concesso: lo scatto assistito continua senza sensori."
                          : "Sensori non disponibili in questo browser o senza HTTPS."}</small>
                      : <button className="msensorbtn" disabled={sensorStatus === "requesting"}
                                onClick={enableSensors}>
                          {sensorStatus === "requesting" ? "Richiesta permesso…"
                                                        : "Attiva bussola e movimento"}
                        </button>}
                  </div>
                ) : (
                  <div className="msensors" aria-live="polite">
                    <div className="msensorvalues">
                      <span><small>Bussola</small><b>{sensors.heading === null ? "—"
                        : `${Math.round(sensors.heading)}° ${cardinal(sensors.heading)}`}</b></span>
                      <span><small>Elevazione</small><b>{sensors.elevation === null ? "—"
                        : `${Math.round(sensors.elevation)}°`}</b></span>
                      <span className={sensors.stable ? "ok" : "moving"}>
                        <small>Movimento</small><b>{sensors.stable ? "Fermo" : "Rallenta"}</b>
                      </span>
                    </div>
                    <p className={headingDelta !== null && Math.abs(headingDelta) <= 18 ? "ok" : ""}>
                      <strong>{compassCalibrated ? "Direzione" : "Calibrazione"}</strong>
                      {directionText}
                    </p>
                    <p className={elevationDelta !== null && Math.abs(elevationDelta) <= 12 ? "ok" : ""}>
                      <strong>Altezza</strong>{elevationText}
                    </p>
                    {sensors.compassAccuracy !== null && sensors.compassAccuracy > 35 &&
                      <small className="mwarn">Bussola poco precisa: muovi l’iPhone a forma di 8.</small>}
                  </div>
                )}
                <div className="mchecks" aria-live="polite">
                  {Object.entries(liveGuide?.checks ?? {
                    markers: {ok: false, value: null, label: "marker visibili"},
                    sharpness: {ok: false, value: null, label: "telefono fermo"},
                    exposure: {ok: false, value: null, label: "luce corretta"},
                    novel_view: {ok: false, value: null, label: "posizione nuova"},
                  }).map(([key, check]) =>
                    <span key={key} className={check.ok ? "ok" : ""}>
                      {check.ok ? "✓" : "○"} {check.label}
                    </span>)}
                </div>
                <button className="mbtn mmanual" disabled={busy}
                        onClick={captureLive}>Scatta ora</button>
              </>}
            </div>
          )}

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
            <span>{busy ? "Invio…" : assisted ? "Scatto manuale alternativo"
                                             : "Scatta"}</span>
          </label>

          <p className="mcap">{capability.why}</p>

          {accepted.length >= 8 && lowDone && (
            <p className="mdone">Puoi fermarti: prosegui dal computer per la ricostruzione.
               Ogni foto in più stringe la misura.</p>
          )}
        </>
      )}
    </main>
  );
}
