import test from "node:test";
import assert from "node:assert/strict";

import {
  sanitizeUploadFilename,
  withStagedUpload,
  type UploadStagingFs,
} from "../src/scan/uploadStaging";

function makeStagingFs() {
  const files = new Map<string, string>();
  const dirs = new Set<string>();
  const deleted: string[] = [];
  files.set("file:///cache/DocumentPicker/generated-123.pdf", "PDFDATA");
  files.set("file:///cache/scan.jpg", "JPGDATA");
  const fs: UploadStagingFs & { files: Map<string, string>; dirs: Set<string>; deleted: string[] } = {
    cacheDir: "file:///cache/",
    files,
    dirs,
    deleted,
    async makeDir(uri) {
      dirs.add(uri);
    },
    async copy(from, to) {
      const data = files.get(from);
      if (!data) throw new Error("source missing");
      files.set(to, data);
    },
    async delete(uri) {
      deleted.push(uri);
      for (const k of [...files.keys()]) {
        if (k === uri || k.startsWith(uri.replace(/\/$/, "") + "/")) files.delete(k);
      }
      for (const d of [...dirs]) {
        if (d === uri || d.startsWith(uri.replace(/\/$/, "") + "/")) dirs.delete(d);
      }
    },
  };
  return fs;
}

test("sanitizeUploadFilename keeps basename only across unix and windows separators", () => {
  assert.equal(sanitizeUploadFilename("../evil/../../report.pdf"), "report.pdf");
  assert.equal(sanitizeUploadFilename("C:\\fakepath\\Invoice 2024.pdf"), "Invoice 2024.pdf");
  assert.equal(sanitizeUploadFilename("photos/scan.jpg"), "scan.jpg");
  const fallback = sanitizeUploadFilename("..");
  assert.ok(fallback.length > 0);
  assert.equal(/[\\/]/.test(fallback), false);
  const emptyFallback = sanitizeUploadFilename("");
  assert.ok(emptyFallback.length > 0);
  assert.equal(/[\\/]/.test(emptyFallback), false);
});

test("picker upload stages file under real asset.name in unique subdir and cleans up after await", async () => {
  const fs = makeStagingFs();
  const seenUris: string[] = [];
  const result = await withStagedUpload(
    fs,
    "file:///cache/DocumentPicker/generated-123.pdf",
    "Quarterly Report.pdf",
    async (stagedUri) => {
      seenUris.push(stagedUri);
      assert.equal(fs.files.get(stagedUri), "PDFDATA", "staged file exists during upload");
      assert.equal(stagedUri.split("/").pop(), "Quarterly Report.pdf");
      return { accepted: ["Quarterly Report.pdf"], rejected: [] };
    },
  );
  assert.deepEqual(result.accepted, ["Quarterly Report.pdf"]);
  assert.equal(seenUris.length, 1);
  const staged = seenUris[0];
  assert.equal(staged.startsWith("file:///cache/uploads/"), true);
  assert.equal(fs.files.has(staged), false, "staged file removed after upload");
  const dirUri = staged.slice(0, staged.lastIndexOf("/") + 1);
  assert.equal(fs.dirs.has(dirUri), false, "staging dir removed after upload");

  // Second upload with same display name uses a distinct directory.
  await withStagedUpload(fs, "file:///cache/DocumentPicker/generated-123.pdf", "Quarterly Report.pdf", async (u) => {
    assert.notEqual(u, staged);
    return null;
  });
});

test("staging cleanup runs in finally when upload rejects or returns non-accepted", async () => {
  const fs = makeStagingFs();
  await assert.rejects(
    () =>
      withStagedUpload(fs, "file:///cache/scan.jpg", "scan.jpg", async (stagedUri) => {
        assert.ok(fs.files.has(stagedUri));
        throw new Error("network down");
      }),
    /network down/,
  );
  assert.equal([...fs.files.keys()].some((k) => k.startsWith("file:///cache/uploads/")), false);
  assert.equal([...fs.dirs].some((d) => d.startsWith("file:///cache/uploads/")), false);
});
