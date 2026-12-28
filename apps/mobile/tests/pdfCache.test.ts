import test from "node:test";
import assert from "node:assert/strict";

import {
  ensureVerifiedPdf,
  pdfCacheTarget,
  shareVerifiedPdf,
  type PdfCacheFs,
} from "../src/pdf/pdfCache";

const PDF_BYTES = Buffer.from("%PDF-1.4\nhello world", "utf8");
const JSON_401 = Buffer.from(JSON.stringify({ detail: "token expired" }), "utf8");
const JSON_500 = Buffer.from(JSON.stringify({ detail: "boom on server" }), "utf8");

function makeFs(files: Record<string, Buffer> = {}, dir = "file:///cache/") {
  const store = new Map<string, Buffer>(Object.entries(files));
  const downloads: Array<{ url: string; dest: string }> = [];
  let script: Array<{ status: number; body: Buffer }> = [];
  const fs: PdfCacheFs & {
    store: Map<string, Buffer>;
    downloads: Array<{ url: string; dest: string }>;
    queueDownload: (status: number, body: Buffer) => void;
  } = {
    cacheDir: dir,
    store,
    downloads,
    queueDownload(status, body) {
      script = [...script, { status, body }];
    },
    async getInfo(uri) {
      const b = store.get(uri);
      return b ? { exists: true, size: b.length } : { exists: false };
    },
    async readBase64(uri, position, length) {
      const b = store.get(uri);
      if (!b) throw new Error("missing file");
      return b.subarray(position, position + length).toString("base64");
    },
    async readText(uri) {
      const b = store.get(uri);
      if (!b) throw new Error("missing file");
      return b.toString("utf8");
    },
    async download(url, dest) {
      downloads.push({ url, dest });
      const next = script.length > 0 ? script.shift()! : { status: 200, body: PDF_BYTES };
      store.set(dest, next.body);
      return { status: next.status, uri: dest };
    },
    async move(from, to) {
      const b = store.get(from);
      if (!b) throw new Error("move from missing file");
      store.delete(from);
      store.set(to, b);
    },
    async delete(uri) {
      store.delete(uri);
    },
    async list(d) {
      assert.equal(d, dir);
      const names = new Set<string>();
      for (const k of store.keys()) {
        if (k.startsWith(d)) names.add(k.slice(d.length).split("/")[0]);
      }
      return [...names];
    },
  };
  return fs;
}

const baseOpts = { id: "doc1", variant: "original" as const, url: "https://b/file", token: "tok" };

test("non-200 download never populates target, removes .download temp and parses detail", async () => {
  const fs = makeFs();
  fs.queueDownload(401, JSON_401);
  await assert.rejects(
    () => ensureVerifiedPdf(fs, { ...baseOpts, version: "2026-12-01T10:00:00Z" }),
    (e: unknown) => {
      assert.equal((e as { status?: number }).status, 401);
      assert.match((e as Error).message, /token expired/);
      return true;
    },
  );
  const target = pdfCacheTarget(fs.cacheDir, "doc1", "original", "2026-12-01T10:00:00Z");
  assert.equal(fs.store.has(target), false);
  assert.equal(fs.store.has(target + ".download"), false);
  assert.equal(fs.downloads.length, 1);
  assert.equal(fs.downloads[0].dest.endsWith(".pdf.download"), true);
});

test("poisoned cached target is evicted and re-downloaded once, share called with verified pdf", async () => {
  const version = "v2026";
  const target = pdfCacheTarget("file:///cache/", "doc1", "original", version);
  const fs = makeFs({ [target]: JSON_401 });
  let shareCalls: Array<{ uri: string; opts: { mimeType?: string } }> = [];

  const uri = await shareVerifiedPdf(
    fs,
    async (u, opts) => {
      shareCalls.push({ uri: u, opts });
    },
    { ...baseOpts, version },
  );

  assert.equal(uri, target);
  assert.equal(fs.downloads.length, 1);
  assert.equal(fs.store.get(target)?.subarray(0, 5).toString(), "%PDF-");
  assert.equal(shareCalls.length, 1);
  assert.equal(shareCalls[0].uri, target);
  assert.equal(shareCalls[0].opts.mimeType, "application/pdf");
});

test("200 response with non-PDF body rejects and share is never called", async () => {
  const fs = makeFs();
  fs.queueDownload(200, Buffer.from("<html>proxy error</html>"));
  await assert.rejects(
    () =>
      shareVerifiedPdf(
        fs,
        async () => {
          assert.fail("share must not be called for non-PDF");
        },
        { ...baseOpts, version: "v1" },
      ),
    /PDF/i,
  );
  const target = pdfCacheTarget(fs.cacheDir, "doc1", "original", "v1");
  assert.equal(fs.store.has(target), false);
  assert.equal(fs.store.has(target + ".download"), false);
});

test("500 error body cleans temp and reports server detail", async () => {
  const fs = makeFs();
  fs.queueDownload(500, JSON_500);
  await assert.rejects(
    () => ensureVerifiedPdf(fs, { ...baseOpts, version: "v1" }),
    (e: unknown) => {
      assert.equal((e as { status?: number }).status, 500);
      assert.match((e as Error).message, /boom on server/);
      return true;
    },
  );
  const target = pdfCacheTarget(fs.cacheDir, "doc1", "original", "v1");
  assert.equal(fs.store.has(target), false);
  assert.equal(fs.store.has(target + ".download"), false);
});

test("valid cached versioned file skips download; cache keys change with version and stale versions clean up", async () => {
  const t1 = pdfCacheTarget("file:///cache/", "doc1", "original", "v1");
  const t2 = pdfCacheTarget("file:///cache/", "doc1", "original", "v2");
  assert.notEqual(t1, t2);
  assert.equal(t1.endsWith(".pdf"), true);

  const legacy = "file:///cache/doc1-original.pdf";
  const unrelated = "file:///cache/doc1-normalized-v1.pdf";
  const fs = makeFs({ [t1]: PDF_BYTES });
  const first = await ensureVerifiedPdf(fs, { ...baseOpts, version: "v1" });
  assert.equal(first, t1);
  assert.equal(fs.downloads.length, 0);

  const cachedAfterOther = makeFs({ [t1]: PDF_BYTES, [legacy]: PDF_BYTES, [unrelated]: PDF_BYTES });
  fs.store.set(t1, PDF_BYTES);
  fs.store.set(legacy, PDF_BYTES);
  fs.store.set(unrelated, PDF_BYTES);
  const second = await ensureVerifiedPdf(fs, { ...baseOpts, version: "v2" });
  assert.equal(second, t2);
  assert.equal(fs.store.has(t2), true);
  assert.equal(fs.store.has(t1), false, "old version removed");
  assert.equal(fs.store.has(legacy), false, "legacy unversioned removed");
  assert.equal(fs.store.has(unrelated), true, "other variant untouched");
});
