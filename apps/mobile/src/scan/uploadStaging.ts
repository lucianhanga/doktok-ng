export interface UploadStagingFs {
  cacheDir: string | null;
  makeDir(uri: string): Promise<void>;
  copy(from: string, to: string): Promise<void>;
  delete(uri: string): Promise<void>;
}

export function sanitizeUploadFilename(name: string | null | undefined): string {
  const last = (name ?? "").split(/[\\/]/).pop()?.trim() ?? "";
  const cleaned = last.replace(/[\u0000-\u001f]/g, "").trim();
  if (!cleaned || cleaned === "." || cleaned === "..") return "upload";
  return cleaned.slice(0, 180);
}

function basenameOnly(uri: string): string {
  return sanitizeUploadFilename(uri.split(/[\\/]/).pop());
}

function newUploadId(): string {
  const cryptoObj = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto;
  if (cryptoObj?.randomUUID) return cryptoObj.randomUUID();
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export async function withStagedUpload<T>(
  fs: UploadStagingFs,
  sourceUri: string,
  displayName: string | undefined,
  upload: (stagedUri: string) => Promise<T>,
): Promise<T> {
  if (!fs.cacheDir) return upload(sourceUri);
  const root = fs.cacheDir.endsWith("/") ? fs.cacheDir : `${fs.cacheDir}/`;
  const dir = `${root}uploads/${newUploadId()}/`;
  const safeName = displayName ? sanitizeUploadFilename(displayName) : basenameOnly(sourceUri);
  const stagedUri = `${dir}${safeName}`;
  await fs.makeDir(dir);
  try {
    await fs.copy(sourceUri, stagedUri);
    return await upload(stagedUri);
  } finally {
    await fs.delete(stagedUri).catch(() => {});
    await fs.delete(dir).catch(() => {});
  }
}
