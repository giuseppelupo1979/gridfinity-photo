// Client dell'API di scansione. Il token sta nel fragment dell'URL (che il browser
// non manda al server) e viaggia in header: in querystring finirebbe nei log.

export type Frame = {
  frame_id: string; filename: string; state: "accepted" | "rejected" | "excluded";
  quality: { sharpness: number; width: number; height: number; reasons: string[] };
  pose: { azimuth_deg: number; elevation_deg: number; distance_mm: number;
          reprojection_error_px: number } | null;
  focal_35mm: number | null;
};

export type Reconstruction = {
  status: "idle" | "running" | "done" | "failed" | "cancelled";
  phase: string; progress: number;
  bbox_mm: number[] | null; height_mm: number | null; volume_cm3: number | null;
  watertight: boolean | null; voxel_size_mm: number | null;
  coverage_score: number | null; confidence_score: number | null;
  height_tolerance_mm: number | null; footprint_mm: number[][] | null;
  warnings: string[]; error: { code: string; message: string; hint: string } | null;
};

export type Session = {
  id: string; state: string; mat_mode: string; paired: boolean; expires_at: number;
  frames: Frame[];
  coverage: { covered_sectors: number[]; elevation_bands: number[]; largest_gap_deg: number;
              coverage_score: number; next_hint: string;
              missing_views: { azimuth_deg: number; elevation_deg: number; reason: string;
                               priority: number }[] };
  reconstruction: Reconstruction;
  limits: { max_frames: number; min_short_side_px: number };
};

export type GuideResult = {
  ready: boolean;
  checks: Record<string, {ok: boolean; value: number | null; label: string}>;
  hint: string;
  pose: Frame["pose"];
  reasons: string[];
};

export class ScanApiError extends Error {
  code: string; hint: string;
  constructor(code: string, message: string, hint: string) {
    super(message); this.code = code; this.hint = hint;
  }
}

async function call(path: string, token: string | null, init: RequestInit = {}) {
  const headers = new Headers(init.headers || {});
  if (token) headers.set("X-Scan-Token", token);
  const response = await fetch(path, { ...init, headers });
  const body = response.headers.get("content-type")?.includes("json")
    ? await response.json() : null;
  if (!response.ok) {
    throw new ScanApiError(body?.code || "errore", body?.message || "Richiesta non riuscita.",
                           body?.hint || "");
  }
  return body;
}

export const scanApi = {
  create: (): Promise<{ session: Session; token: string; mobile_url: string;
                        qr_svg: string; lan_unreachable: boolean }> =>
    call("/api/scan/sessions", null,
         { method: "POST", headers: { "Content-Type": "application/json" },
           body: JSON.stringify({ mat_mode: "aruco" }) }),

  get: (id: string, token: string): Promise<Session> =>
    call(`/api/scan/sessions/${id}`, token),

  pair: (id: string, token: string): Promise<Session> =>
    call(`/api/scan/sessions/${id}/pair`, null,
         { method: "POST", headers: { "Content-Type": "application/json" },
           body: JSON.stringify({ token }) }),

  setMatScale: (id: string, token: string, measured_mm: number) =>
    call(`/api/scan/sessions/${id}/mat-scale`, token,
         { method: "POST", headers: { "Content-Type": "application/json" },
           body: JSON.stringify({ measured_mm }) }),

  upload: (id: string, token: string, file: File | Blob, frameId: string,
           extra: Record<string, unknown> = {}):
    Promise<{ accepted: boolean; reasons: string[]; warnings: string[];
              next_hint: string; session: Session }> => {
    const form = new FormData();
    form.append("image", file, "scatto.jpg");
    form.append("meta", JSON.stringify({ frame_id: frameId, ...extra }));
    return call(`/api/scan/sessions/${id}/frames`, token, { method: "POST", body: form });
  },

  guide: (id: string, token: string, image: Blob): Promise<GuideResult> => {
    const form = new FormData();
    form.append("image", image, "anteprima.jpg");
    return call(`/api/scan/sessions/${id}/guide`, token,
                {method: "POST", body: form});
  },

  patchFrame: (id: string, token: string, frameId: string,
               patch: { state?: string; mask_edits?: unknown[] }) =>
    call(`/api/scan/sessions/${id}/frames/${frameId}`, token,
         { method: "PATCH", headers: { "Content-Type": "application/json" },
           body: JSON.stringify(patch) }),

  reconstruct: (id: string, token: string): Promise<Session> =>
    call(`/api/scan/sessions/${id}/reconstruct`, token,
         { method: "POST", headers: { "Content-Type": "application/json" },
           body: JSON.stringify({}) }),

  remove: (id: string, token: string) =>
    call(`/api/scan/sessions/${id}`, token, { method: "DELETE" }),

  /** Le miniature richiedono il token in header: <img src> non può mandarlo,
   *  quindi si scarica il blob e si usa un object URL. */
  frameBlobUrl: async (id: string, token: string, filename: string) => {
    const response = await fetch(`/api/scan/sessions/${id}/frames/${filename}`,
                                 { headers: { "X-Scan-Token": token } });
    if (!response.ok) return "";
    return URL.createObjectURL(await response.blob());
  },
};

/** Il token arriva nel fragment (#t=...) e viene tolto subito dalla barra, perché
 *  resterebbe nella cronologia. Va però conservato per la durata della scheda: senza,
 *  un semplice aggiornamento della pagina obbligherebbe a riscansionare il QR.
 *  sessionStorage non finisce in nessun URL e muore alla chiusura della scheda. */
export function tokenFromHash(sessionId?: string | null): string | null {
  const key = `gfscan:${sessionId || sessionFromQuery() || ""}`;
  const match = /(?:^|[#&])t=([^&]+)/.exec(location.hash || "");
  if (match) {
    const token = decodeURIComponent(match[1]);
    try { sessionStorage.setItem(key, token); } catch { /* modalità privata */ }
    return token;
  }
  try { return sessionStorage.getItem(key); } catch { return null; }
}

/** Dimentica il token della scheda: usato quando la sessione viene chiusa. */
export function forgetToken(sessionId: string) {
  try { sessionStorage.removeItem(`gfscan:${sessionId}`); } catch { /* niente da fare */ }
}

export function sessionFromQuery(): string | null {
  return new URLSearchParams(location.search).get("scan");
}

/** Scarica la mesh come file, passando dall'header di autenticazione. */
export async function downloadScan(id: string, token: string, extension: "glb" | "stl") {
  const response = await fetch(`/api/scan/sessions/${id}/scan.${extension}`,
                               { headers: { "X-Scan-Token": token } });
  if (!response.ok) throw new ScanApiError("download", "Scaricamento non riuscito.", "");
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url; link.download = `scansione.${extension}`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
