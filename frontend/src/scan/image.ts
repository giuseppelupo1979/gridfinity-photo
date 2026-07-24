// Preparazione dello scatto prima dell'invio.
//
// Un iPhone recente scatta a 48 megapixel: sono 8-12 MB per foto, e venti foto
// significano oltre 150 MB da caricare. Ridurle qui rende l'invio praticabile e
// alleggerisce il server, che gira con poca memoria.
//
// Il problema è che il ridimensionamento su canvas BUTTA VIA l'EXIF, quindi anche
// la lunghezza focale, che è il dato che rende accurata la ricostruzione. Va
// letta dal file originale prima di toccarlo e mandata a parte.

export const MAX_LONG_SIDE = 2400;      // oltre non serve: la posa non migliora
export const JPEG_QUALITY = 0.9;

export type PreparedShot = { blob: Blob; width: number; height: number;
                             focal35: number | null; originalBytes: number };

/** Legge FocalLengthIn35mmFilm (tag 0xA405) dall'EXIF di un JPEG.
 *  Nessuna libreria: si percorrono i segmenti fino ad APP1 e si leggono le IFD. */
export async function readFocal35(file: Blob): Promise<number | null> {
  try {
    // bastano i primi 256 kB: l'EXIF sta all'inizio del file
    const view = new DataView(await file.slice(0, 256 * 1024).arrayBuffer());
    if (view.byteLength < 4 || view.getUint16(0) !== 0xffd8) return null;   // non è JPEG
    let offset = 2;
    while (offset + 4 < view.byteLength) {
      if (view.getUint8(offset) !== 0xff) return null;
      const marker = view.getUint8(offset + 1);
      const size = view.getUint16(offset + 2);
      if (marker === 0xe1) {                                   // APP1: qui vive l'Exif
        const exif = offset + 4;
        if (view.getUint32(exif) !== 0x45786966) return null;   // "Exif"
        const tiff = exif + 6;
        const little = view.getUint16(tiff) === 0x4949;
        if (view.getUint16(tiff + 2, little) !== 0x002a) return null;
        const ifd0 = tiff + view.getUint32(tiff + 4, little);
        const sub = findTag(view, ifd0, tiff, little, 0x8769);  // puntatore alla sub-IFD Exif
        for (const dir of [sub === null ? null : tiff + sub, ifd0]) {
          if (dir === null) continue;
          const focal = findTag(view, dir, tiff, little, 0xa405);
          if (focal !== null && focal > 0) return focal;
        }
        return null;
      }
      if (marker === 0xda) return null;                        // inizio dati immagine
      offset += 2 + size;
    }
    return null;
  } catch {
    return null;                                               // mai bloccare uno scatto per l'EXIF
  }
}

function findTag(view: DataView, dir: number, tiff: number, little: boolean,
                 wanted: number): number | null {
  if (dir + 2 > view.byteLength) return null;
  const count = view.getUint16(dir, little);
  for (let i = 0; i < count; i++) {
    const entry = dir + 2 + i * 12;
    if (entry + 12 > view.byteLength) return null;
    if (view.getUint16(entry, little) !== wanted) continue;
    const type = view.getUint16(entry + 2, little);
    if (type === 3) return view.getUint16(entry + 8, little);         // SHORT
    if (type === 4) return view.getUint32(entry + 8, little);          // LONG
    if (type === 5) {                                                  // RATIONAL
      const at = tiff + view.getUint32(entry + 8, little);
      const den = view.getUint32(at + 4, little);
      return den ? view.getUint32(at, little) / den : null;
    }
    return null;
  }
  return null;
}

/** Riduce lo scatto e recupera la focale dall'originale. */
export async function prepareShot(file: File, maxLongSide = MAX_LONG_SIDE):
    Promise<PreparedShot> {
  const focal35 = await readFocal35(file);
  const bitmap = await loadBitmap(file);            // applica già l'orientamento EXIF
  const scale = Math.min(1, maxLongSide / Math.max(bitmap.width, bitmap.height));
  const width = Math.round(bitmap.width * scale);
  const height = Math.round(bitmap.height * scale);
  const canvas = document.createElement("canvas");
  canvas.width = width; canvas.height = height;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("canvas non disponibile");
  context.imageSmoothingQuality = "high";
  context.drawImage(bitmap, 0, 0, width, height);
  if ("close" in bitmap) (bitmap as ImageBitmap).close();
  const blob = await new Promise<Blob | null>(
    resolve => canvas.toBlob(resolve, "image/jpeg", JPEG_QUALITY));
  if (!blob) throw new Error("conversione dello scatto non riuscita");
  return { blob, width, height, focal35, originalBytes: file.size };
}

async function loadBitmap(file: File): Promise<ImageBitmap | HTMLImageElement> {
  if ("createImageBitmap" in window) {
    try {
      // imageOrientation: senza questo le foto verticali dell'iPhone arriverebbero
      // coricate, perché la rotazione sta solo nell'EXIF
      return await createImageBitmap(file, { imageOrientation: "from-image" });
    } catch { /* Safari più vecchi: si ripiega su <img> */ }
  }
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.decoding = "sync";
    await new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = () => reject(new Error("immagine non leggibile"));
      image.src = url;
    });
    return image;
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}
