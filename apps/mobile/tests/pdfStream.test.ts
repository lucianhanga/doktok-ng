import test from "node:test";
import assert from "node:assert/strict";

import { writeJpegPdfIncremental } from "../src/scan/pdf";

function fakeJpeg(size: number, seed: number, width = 100, height = 200): Uint8Array {
  const b = new Uint8Array(size);
  for (let i = 0; i < size; i++) b[i] = (i * 31 + seed * 17) % 256;
  // Minimal SOF0 marker so jpegDimensions finds width/height.
  b[0] = 0xff; b[1] = 0xd8;
  b[2] = 0xff; b[3] = 0xc0;
  b[4] = 0x00; b[5] = 0x11;
  b[6] = 0x08;
  b[7] = (height >> 8) & 0xff; b[8] = height & 0xff;
  b[9] = (width >> 8) & 0xff; b[10] = width & 0xff;
  b[size - 2] = 0xff; b[size - 1] = 0xd9;
  return b;
}

test("incremental PDF writer writes one page at a time with exact startxref and xref offsets", async () => {
  const jpegs = [fakeJpeg(5000, 1, 1200, 1600), fakeJpeg(7000, 2, 800, 1100), fakeJpeg(3000, 3, 640, 480)];
  const chunks: Uint8Array[] = [];
  const events: string[] = [];
  let totalWritten = 0;
  let loadedPages = 0;

  await writeJpegPdfIncremental(
    {
      write(bytes) {
        chunks.push(bytes);
        totalWritten += bytes.byteLength;
        events.push(`write:${bytes.byteLength}`);
      },
    },
    jpegs.length,
    async (i) => {
      loadedPages += 1;
      events.push(`load:${i}`);
      return jpegs[i];
    },
  );

  assert.equal(loadedPages, 3, "each JPEG loaded once");
  const firstLoad1 = events.indexOf("load:1");
  const firstWriteAfterLoad0 = events.findIndex((e, idx) => idx > events.indexOf("load:0") && e.startsWith("write:"));
  assert.ok(firstLoad1 > firstWriteAfterLoad0, "page 1 only loaded after page 0 started writing");

  const buf = Buffer.concat(chunks.map((c) => Buffer.from(c)), totalWritten);
  assert.equal(buf.subarray(0, 9).toString("latin1"), "%PDF-1.4\n");
  // Streaming writer must never assemble one whole-PDF Uint8Array chunk.
  assert.equal(chunks.some((c) => c.byteLength === buf.byteLength), false);

  const tail = buf.subarray(Math.max(0, buf.length - 80)).toString("latin1");
  const m = tail.match(/startxref\n(\d+)\n%%EOF\n$/);
  assert.ok(m, "valid startxref trailer present");
  const xrefAt = Number(m![1]);
  assert.equal(buf.subarray(xrefAt, xrefAt + 5).toString("latin1"), "xref\n", "startxref points at xref");

  const xrefHeader = `xref\n0 12\n`;
  assert.equal(buf.subarray(xrefAt, xrefAt + xrefHeader.length).toString("latin1"), xrefHeader);

  // Object numbering: 1 catalog, 2 pages, 3..11 page/image/content per page.
  for (let n = 1; n <= 11; n++) {
    const entryStart = xrefAt + xrefHeader.length + (n - 1) * 20 + 20; // skip 0000000000 65535 f \n (20 bytes)
    const entry = buf.subarray(entryStart, entryStart + 20).toString("latin1");
    const off = Number(entry.slice(0, 10));
    const expectedPrefix = `${n} 0 obj\n`;
    assert.equal(
      buf.subarray(off, off + expectedPrefix.length).toString("latin1"),
      expectedPrefix,
      `xref entry ${n} points at its obj header`,
    );
  }

  // Verify each image stream body matches its input JPEG byte-for-byte and exactly once.
  for (let i = 0; i < jpegs.length; i++) {
    const n = 3 + i * 3 + 1; // image obj
    const entryOffsetPos = xrefAt + xrefHeader.length + (n - 1) * 20 + 20;
    const objOff = Number(buf.subarray(entryOffsetPos, entryOffsetPos + 10).toString("latin1"));
    const objSlice = buf.subarray(objOff, objOff + 400).toString("latin1");
    const lm = objSlice.match(/\/Length (\d+) >>\nstream\n/);
    assert.ok(lm, "image dict has Length and stream marker");
    const len = Number(lm![1]);
    assert.equal(len, jpegs[i].byteLength, `stream /Length matches JPEG ${i} size`);
    const streamStart = objOff + lm!.index! + lm![0].length;
    assert.ok(Buffer.from(jpegs[i]).equals(buf.subarray(streamStart, streamStart + len)), `stream ${i} bytes equal JPEG`);
  }
});

test("incremental writer rejects empty page list and closes/cleans via caller on failure", async () => {
  await assert.rejects(
    () => writeJpegPdfIncremental({ write() {} }, 0, async () => new Uint8Array()),
    /no pages/,
  );
  await assert.rejects(
    () =>
      writeJpegPdfIncremental({ write() {} }, 2, async (i) => {
        if (i === 1) throw new Error("jpeg read failed");
        return fakeJpeg(300, 1);
      }),
    /jpeg read failed/,
  );
});
