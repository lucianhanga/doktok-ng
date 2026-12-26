// Client-side multi-page PDF assembly for the phone scanner (#1047).
// Lazy-loads @pdfme/pdf-lib (maintained MIT fork of pdf-lib) only on submit so the app
// startup bundle is unaffected. Each page's size follows its scanned aspect ratio.

export interface PdfPageInput {
  canvas: HTMLCanvasElement;
  filter?: "original" | "enhanced" | "bw";
}

export function defaultScanFilename(now = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  return `scan-${stamp}.pdf`;
}

export function sanitizePdfFilename(raw: string): string {
  const cleaned = Array.from(raw.trim(), (ch) => (ch.charCodeAt(0) < 32 ? "-" : ch)).join("");
  const trimmed = cleaned.replace(/[\\/:*?"<>|]/g, "-");
  if (!trimmed) return defaultScanFilename();
  return trimmed.toLowerCase().endsWith(".pdf") ? trimmed : `${trimmed}.pdf`;
}

function dataUrlToBytes(dataUrl: string): Uint8Array {
  const comma = dataUrl.indexOf(",");
  const b64 = dataUrl.slice(comma + 1);
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

const A4_LONG_PT = 841.89;

/** Build one PDF containing all pages in order, page sizes adapted to each scan's aspect ratio. */
export async function buildPdfFile(
  pages: PdfPageInput[],
  filename: string,
): Promise<File> {
  if (pages.length === 0) throw new Error("No pages to export");
  const { PDFDocument } = await import("@pdfme/pdf-lib");
  const pdf = await PDFDocument.create();
  for (const p of pages) {
    const quality = p.filter === "bw" ? 0.92 : 0.85;
    const dataUrl = p.canvas.toDataURL("image/jpeg", quality);
    const jpg = await pdf.embedJpg(dataUrlToBytes(dataUrl));
    const longSide = Math.max(p.canvas.width, p.canvas.height) || 1;
    const scale = A4_LONG_PT / longSide;
    const w = Math.max(1, p.canvas.width * scale);
    const h = Math.max(1, p.canvas.height * scale);
    const page = pdf.addPage([w, h]);
    page.drawImage(jpg, { x: 0, y: 0, width: w, height: h });
  }
  pdf.setTitle(sanitizePdfFilename(filename).replace(/\.pdf$/i, ""));
  pdf.setProducer("DokTok Scanner");
  pdf.setCreationDate(new Date());
  const bytes = await pdf.save({ useObjectStreams: true });
  const safeName = sanitizePdfFilename(filename);
  return new File([new Blob([bytes as BlobPart], { type: "application/pdf" })], safeName, {
    type: "application/pdf",
    lastModified: Date.now(),
  });
}
