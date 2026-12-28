import test from "node:test";
import assert from "node:assert/strict";

import {
  clearScanManifest,
  deletePageFiles,
  filterExistingManifestPages,
  loadScanManifest,
  planRemovePage,
  shouldClearSessionAfterUpload,
  parseManifest,
  saveScanManifest,
  type ManifestIo,
  type ScanManifest,
} from "../src/scan/manifest";

function makeIo(initialFiles: Record<string, string> = {}) {
  const files = new Map<string, string>(Object.entries(initialFiles));
  const directWrites: string[] = [];
  const io: ManifestIo & { files: Map<string, string>; directWrites: string[] } = {
    files,
    directWrites,
    async read(uri) {
      const v = files.get(uri);
      if (v === undefined) throw new Error("ENOENT");
      return v;
    },
    async write(uri, text) {
      directWrites.push(uri);
      files.set(uri, text);
    },
    async move(from, to) {
      const v = files.get(from);
      if (v === undefined) throw new Error("ENOENT move");
      files.delete(from);
      files.set(to, v);
    },
    async delete(uri) {
      files.delete(uri);
    },
    async exists(uri) {
      return files.has(uri);
    },
  };
  return io;
}

const MURI = "file:///doc/scan-session.json";

function manifest(uris: string[], updatedAt = 1000): ScanManifest {
  return {
    version: 1,
    createdAt: 500,
    updatedAt,
    pages: uris.map((uri) => ({ uri, crop: { left: 0.1, top: 0.2, width: 0.8, height: 0.7 } })),
  };
}

test("manifest atomic write goes to .tmp then move; load roundtrips pages and crop metadata", async () => {
  const io = makeIo();
  await saveScanManifest(io, MURI, manifest(["file:///cache/p1.jpg", "file:///cache/p2.jpg"]));
  assert.deepEqual(io.directWrites, [MURI + ".tmp"]);
  assert.equal(io.files.has(MURI + ".tmp"), false);
  assert.equal(io.files.has(MURI), true);

  const loaded = await loadScanManifest(io, MURI);
  assert.deepEqual(loaded, manifest(["file:///cache/p1.jpg", "file:///cache/p2.jpg"]));
});

test("parseManifest / loadScanManifest tolerate corrupt or malformed JSON without throwing", async () => {
  assert.equal(parseManifest("{broken"), null);
  assert.equal(parseManifest(JSON.stringify({ pages: "nope" })), null);
  assert.equal(parseManifest(JSON.stringify({ pages: [{ uri: 123 }, { uri: "ok.jpg" }] }))?.pages.length, 1);
  const io = makeIo({ [MURI]: "garbage" });
  assert.equal(await loadScanManifest(io, MURI), null);
});

test("filterExistingManifestPages skips deleted JPEGs preserving order; deletePageFiles best-effort", async () => {
  const io = makeIo({ "b.jpg": "1", "c.jpg": "1" });
  const m = manifest(["a.jpg", "b.jpg", "c.jpg"]);
  const existing = await filterExistingManifestPages(io, m);
  assert.deepEqual(existing, ["b.jpg", "c.jpg"]);

  await deletePageFiles(
    {
      async delete(uri) {
        if (uri === "b.jpg") throw new Error("locked");
        await io.delete(uri);
      },
    },
    ["b.jpg", "c.jpg"],
  );
  assert.equal(io.files.has("c.jpg"), false);
});

test("clearScanManifest removes manifest and leftover tmp file", async () => {
  const io = makeIo({ [MURI]: "{}", [MURI + ".tmp"]: "{}" });
  await clearScanManifest(io, MURI);
  assert.equal(io.files.has(MURI), false);
  assert.equal(io.files.has(MURI + ".tmp"), false);
});

test("planRemovePage and shouldClearSessionAfterUpload drive page/session cleanup decisions", async () => {
  assert.deepEqual(planRemovePage(["a.jpg", "b.jpg", "c.jpg"], 1), {
    nextUris: ["a.jpg", "c.jpg"],
    removedUri: "b.jpg",
  });
  assert.deepEqual(planRemovePage(["a.jpg"], 5), {
    nextUris: ["a.jpg"],
    removedUri: null,
  });
  assert.equal(shouldClearSessionAfterUpload({ accepted: ["scan.pdf"] }), true);
  assert.equal(shouldClearSessionAfterUpload({ accepted: [] }), false);
});
