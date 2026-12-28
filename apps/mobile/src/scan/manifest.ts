export const SCAN_MANIFEST_FILENAME = "scan-session.json";

export interface ScanManifestPage {
  uri: string;
  crop?: unknown;
}

export interface ScanManifest {
  version: 1;
  createdAt: number;
  updatedAt: number;
  pages: ScanManifestPage[];
}

export interface ManifestIo {
  read(uri: string): Promise<string>;
  write(uri: string, text: string): Promise<void>;
  move(from: string, to: string): Promise<void>;
  delete(uri: string): Promise<void>;
  exists(uri: string): Promise<boolean>;
}

export function parseManifest(raw: string | null): ScanManifest | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<ScanManifest> | null;
    if (!parsed || typeof parsed !== "object" || !Array.isArray(parsed.pages)) return null;
    const pages: ScanManifestPage[] = [];
    for (const p of parsed.pages) {
      if (!p || typeof p !== "object" || typeof p.uri !== "string" || !p.uri) continue;
      pages.push(p.crop !== undefined ? { uri: p.uri, crop: p.crop } : { uri: p.uri });
    }
    return {
      version: 1,
      createdAt: typeof parsed.createdAt === "number" ? parsed.createdAt : 0,
      updatedAt: typeof parsed.updatedAt === "number" ? parsed.updatedAt : 0,
      pages,
    };
  } catch {
    return null;
  }
}

export function buildManifest(uris: string[], previousCreatedAt?: number, now = Date.now()): ScanManifest {
  return {
    version: 1,
    createdAt: previousCreatedAt ?? now,
    updatedAt: now,
    pages: uris.map((uri) => ({ uri })),
  };
}

export async function saveScanManifest(
  io: ManifestIo,
  uri: string,
  manifest: ScanManifest,
): Promise<void> {
  const tmp = `${uri}.tmp`;
  await io.write(tmp, JSON.stringify(manifest));
  try {
    await io.move(tmp, uri);
  } catch {
    await io.delete(uri).catch(() => {});
    await io.move(tmp, uri);
  }
}

export async function loadScanManifest(io: ManifestIo, uri: string): Promise<ScanManifest | null> {
  try {
    if (!(await io.exists(uri))) return null;
    return parseManifest(await io.read(uri));
  } catch {
    return null;
  }
}

export async function clearScanManifest(io: ManifestIo, uri: string): Promise<void> {
  await io.delete(uri).catch(() => {});
  await io.delete(`${uri}.tmp`).catch(() => {});
}

export async function filterExistingManifestPages(
  io: Pick<ManifestIo, "exists">,
  manifest: ScanManifest,
): Promise<string[]> {
  const out: string[] = [];
  for (const page of manifest.pages) {
    try {
      if (await io.exists(page.uri)) out.push(page.uri);
    } catch {
      // treat unreadable/missing file as gone
    }
  }
  return out;
}

export async function deletePageFiles(
  io: Pick<ManifestIo, "delete">,
  uris: string[],
): Promise<void> {
  for (const uri of uris) {
    await io.delete(uri).catch(() => {});
  }
}

export function planRemovePage(
  uris: string[],
  index: number,
): { nextUris: string[]; removedUri: string | null } {
  if (index < 0 || index >= uris.length) return { nextUris: uris, removedUri: null };
  return { nextUris: uris.filter((_, i) => i !== index), removedUri: uris[index] };
}

export function shouldClearSessionAfterUpload(outcome: { accepted: string[] }): boolean {
  return outcome.accepted.length > 0;
}
