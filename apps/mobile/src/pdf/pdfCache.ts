export type PdfVariant = "original" | "normalized";

export interface PdfCacheFs {
  cacheDir: string;
  getInfo(uri: string): Promise<{ exists: boolean; size?: number }>;
  readBase64(uri: string, position: number, length: number): Promise<string>;
  readText(uri: string): Promise<string>;
  download(
    url: string,
    dest: string,
    headers: Record<string, string>,
  ): Promise<{ status: number; uri: string }>;
  move(from: string, to: string): Promise<void>;
  delete(uri: string): Promise<void>;
  list(dir: string): Promise<string[]>;
}

export interface PdfFetchOptions {
  id: string;
  variant: PdfVariant;
  version?: string | null;
  url: string;
  token: string;
  title?: string;
}

export class PdfDownloadError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "PdfDownloadError";
    this.status = status;
  }
}

const B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function base64ToBytes(b64: string): Uint8Array {
  const clean = b64.replace(/[^A-Za-z0-9+/=]/g, "");
  const out: number[] = [];
  let acc = 0;
  let bits = 0;
  for (const ch of clean) {
    if (ch === "=") break;
    const v = B64_CHARS.indexOf(ch);
    if (v < 0) continue;
    acc = (acc << 6) | v;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      out.push((acc >> bits) & 0xff);
    }
  }
  return new Uint8Array(out);
}

function safeSegment(s: string): string {
  return s.replace(/[^A-Za-z0-9_-]/g, "_");
}

function versionToken(version?: string | null): string {
  if (!version) return "unversioned";
  let h = 2166136261;
  for (let i = 0; i < version.length; i++) {
    h ^= version.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (h >>> 0).toString(16).padStart(8, "0");
}

function cachePrefix(cacheDir: string, id: string, variant: PdfVariant): string {
  return `${cacheDir}${safeSegment(id)}-${variant}`;
}

export function pdfCacheTarget(
  cacheDir: string,
  id: string,
  variant: PdfVariant,
  version?: string | null,
): string {
  return `${cachePrefix(cacheDir, id, variant)}-${versionToken(version)}.pdf`;
}

export async function hasPdfHeader(fs: PdfCacheFs, uri: string): Promise<boolean> {
  try {
    const b64 = await fs.readBase64(uri, 0, 8);
    const bytes = base64ToBytes(b64);
    return (
      bytes.length >= 5 &&
      bytes[0] === 0x25 &&
      bytes[1] === 0x50 &&
      bytes[2] === 0x44 &&
      bytes[3] === 0x46 &&
      bytes[4] === 0x2d
    );
  } catch {
    return false;
  }
}

async function cleanupOtherVersions(
  fs: PdfCacheFs,
  target: string,
  id: string,
  variant: PdfVariant,
): Promise<void> {
  try {
    const entryPrefix = `${safeSegment(id)}-${variant}`;
    const names = await fs.list(fs.cacheDir);
    const keepName = target.slice(fs.cacheDir.length);
    for (const name of names) {
      if (!name.startsWith(entryPrefix)) continue;
      if (name === keepName) continue;
      if (!name.endsWith(".pdf") && !name.endsWith(".pdf.download")) continue;
      await fs.delete(`${fs.cacheDir}${name}`).catch(() => {});
    }
  } catch {
    // opportunistic cleanup only
  }
}

async function downloadVerifiedOnce(
  fs: PdfCacheFs,
  opts: PdfFetchOptions,
  target: string,
): Promise<string> {
  const tmp = `${target}.download`;
  await fs.delete(tmp).catch(() => {});
  try {
    const res = await fs.download(opts.url, tmp, { Authorization: `Bearer ${opts.token}` });
    if (res.status !== 200) {
      let detail = `HTTP ${res.status}`;
      try {
        const info = await fs.getInfo(tmp);
        if (info.exists && (info.size ?? 0) <= 64 * 1024) {
          const text = await fs.readText(tmp);
          try {
            const parsed = JSON.parse(text) as { detail?: unknown };
            if (typeof parsed.detail === "string" && parsed.detail.trim()) detail = parsed.detail;
            else if (text.trim()) detail = text.trim().slice(0, 200);
          } catch {
            if (text.trim()) detail = text.trim().slice(0, 200);
          }
        }
      } catch {
        // keep HTTP status fallback
      }
      throw new PdfDownloadError(res.status, detail);
    }
    if (!(await hasPdfHeader(fs, tmp))) {
      throw new PdfDownloadError(200, "server did not return a valid PDF file");
    }
    await fs.delete(target).catch(() => {});
    await fs.move(tmp, target);
    return target;
  } catch (e) {
    await fs.delete(tmp).catch(() => {});
    throw e;
  }
}

export async function ensureVerifiedPdf(
  fs: PdfCacheFs,
  opts: PdfFetchOptions,
): Promise<string> {
  if (!fs.cacheDir) throw new PdfDownloadError(0, "cache directory unavailable");
  const target = pdfCacheTarget(fs.cacheDir, opts.id, opts.variant, opts.version);
  try {
    const info = await fs.getInfo(target);
    if (info.exists) {
      if (await hasPdfHeader(fs, target)) {
        await cleanupOtherVersions(fs, target, opts.id, opts.variant);
        return target;
      }
      await fs.delete(target).catch(() => {});
    }
  } catch {
    await fs.delete(target).catch(() => {});
  }

  const verified = await downloadVerifiedOnce(fs, opts, target);
  await cleanupOtherVersions(fs, verified, opts.id, opts.variant);
  return verified;
}

export async function shareVerifiedPdf(
  fs: PdfCacheFs,
  shareAsync: (uri: string, opts: { mimeType: string; dialogTitle?: string }) => Promise<void>,
  opts: PdfFetchOptions,
): Promise<string> {
  const uri = await ensureVerifiedPdf(fs, opts);
  await shareAsync(uri, { mimeType: "application/pdf", dialogTitle: opts.title });
  return uri;
}
