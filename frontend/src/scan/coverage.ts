// Logica pura della copertura orbitale, separata dai componenti per poterla
// testare senza montare React.

export const SECTORS = 12;

export function sectorOf(azimuthDeg: number, sectors = SECTORS) {
  return Math.floor(((azimuthDeg % 360) + 360) % 360 / (360 / sectors));
}

/** Settori coperti a partire dalle pose accettate. */
export function coveredSectors(poses: { azimuth_deg: number }[], sectors = SECTORS) {
  return Array.from(new Set(poses.map(p => sectorOf(p.azimuth_deg, sectors)))).sort((a, b) => a - b);
}

/** Buco angolare più grande: oltre 90° resta un intero fianco non visto. */
export function largestGapDeg(azimuths: number[]) {
  if (azimuths.length === 0) return 360;
  if (azimuths.length === 1) return 360;
  const sorted = [...azimuths].map(a => ((a % 360) + 360) % 360).sort((a, b) => a - b);
  let gap = 360 - sorted[sorted.length - 1] + sorted[0];
  for (let i = 1; i < sorted.length; i++) gap = Math.max(gap, sorted[i] - sorted[i - 1]);
  return gap;
}

/** L'app può usare la fotocamera dal vivo solo in contesto sicuro (HTTPS o
 *  localhost). Altrimenti resta la cattura foto per foto, che funziona ovunque. */
export function cameraCapability() {
  const secure = typeof window !== "undefined" && window.isSecureContext;
  const stream = typeof navigator !== "undefined"
    && !!navigator.mediaDevices?.getUserMedia;
  if (secure && stream) return { mode: "live" as const,
    why: "Fotocamera dal vivo disponibile." };
  if (!secure) return { mode: "file" as const,
    why: "La pagina non è su HTTPS: il browser non concede la fotocamera dal vivo. "
       + "Si scatta una foto per volta, il risultato è identico." };
  return { mode: "file" as const,
    why: "Questo browser non espone la fotocamera dal vivo. Si scatta una foto per volta." };
}

export type CaptureState = "connessione" | "tappetino" | "cattura" | "completato" | "errore";

/** Transizioni consentite: tenerle in un posto solo evita stati impossibili. */
export function nextState(current: CaptureState, event: string): CaptureState {
  const table: Record<CaptureState, Record<string, CaptureState>> = {
    connessione: { collegato: "tappetino", fallito: "errore" },
    tappetino: { confermato: "cattura", fallito: "errore" },
    cattura: { finito: "completato", fallito: "errore", altre: "cattura" },
    completato: { altre: "cattura" },
    errore: { riprova: "connessione" },
  };
  return table[current]?.[event] ?? current;
}
