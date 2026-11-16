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
