import { afterEach, expect, test, vi } from "vitest";

import {
  chunkUploadFiles,
  uploadDocuments,
  type UploadProgress,
} from "./api";
import { stubFakeXhr } from "./test/fakeXhr";
import { clearSession, setSession } from "./session";

afterEach(() => {
  clearSession();
  vi.unstubAllGlobals();
});

test("upload XHR sends session bearer token and omits Authorization when logged out", async () => {
  setSession("upload-jwt", { id: "u1", email: "a@b.c", role: "admin", tenant_id: "t1" });
  const XHR = stubFakeXhr();
  const pendingAuth = uploadDocuments([sizedFile("a.pdf", 100)], { chunkMaxFiles: 1 });
  expect(XHR.instances[0].headers.Authorization).toBe("Bearer upload-jwt");
  XHR.instances[0].respond(200, { accepted: ["a.pdf"], rejected: [] });
  await pendingAuth;

  clearSession();
  const pendingAnon = uploadDocuments([sizedFile("b.pdf", 100)], { chunkMaxFiles: 1 });
  expect("Authorization" in XHR.instances[1].headers).toBe(false);
  XHR.instances[1].respond(200, { accepted: ["b.pdf"], rejected: [] });
  await pendingAnon;
});

function sizedFile(name: string, bytes: number): File {
  return new File([new Uint8Array(bytes)], name, { type: "application/pdf" });
}

function namesOf(chunks: File[][]): string[][] {
  return chunks.map((c) => c.map((f) => f.name));
}

test("chunkUploadFiles groups by max files and max bytes while isolating oversized files", () => {
  const many = Array.from({ length: 13 }, (_, i) => sizedFile(`f${i}`, 10));
  expect(namesOf(chunkUploadFiles(many, 5, 1024))).toEqual([
    ["f0", "f1", "f2", "f3", "f4"],
    ["f5", "f6", "f7", "f8", "f9"],
    ["f10", "f11", "f12"],
  ]);

  const MB = 1024 * 1024;
  const heavy = [
    sizedFile("a", 20 * MB),
    sizedFile("b", 20 * MB),
    sizedFile("c", 20 * MB),
  ];
  expect(namesOf(chunkUploadFiles(heavy, 8, 50 * MB))).toEqual([["a", "b"], ["c"]]);

  const mixed = [
    sizedFile("big1", 60 * MB),
    sizedFile("small", 10 * MB),
    sizedFile("big2", 60 * MB),
  ];
  expect(namesOf(chunkUploadFiles(mixed, 8, 50 * MB))).toEqual([
    ["big1"],
    ["small"],
    ["big2"],
  ]);
});

test("uploads in sequential chunks and reports monotonic byte and file progress", async () => {
  const XHR = stubFakeXhr();
  const files = Array.from({ length: 5 }, (_, i) => sizedFile(`f${i}.pdf`, 100));
  const events: UploadProgress[] = [];

  const pending = uploadDocuments(files, {
    chunkMaxFiles: 2,
    retryDelayMs: 0,
    onProgress: (p) => events.push(p),
  });

  // Sequential: chunk 1 started, chunk 2 NOT sent yet.
  expect(XHR.instances).toHaveLength(1);
  expect(XHR.instances[0].method).toBe("POST");
  expect(XHR.instances[0].url).toContain("/api/v1/ingestion/upload");
  expect(XHR.instances[0].fileNames()).toEqual(["f0.pdf", "f1.pdf"]);

  XHR.instances[0].progress(100, 200);
  expect(events.at(-1)).toMatchObject({ loadedBytes: 100, totalBytes: 500, percent: 20 });

  XHR.instances[0].respond(200, { accepted: ["f0.pdf", "f1.pdf"], rejected: [] });
  await vi.waitFor(() => expect(XHR.instances).toHaveLength(2));
  expect(XHR.instances[1].fileNames()).toEqual(["f2.pdf", "f3.pdf"]);

  XHR.instances[1].respond(200, { accepted: ["f2.pdf"], rejected: ["f3.pdf: exceeds 25 MB"] });
  await vi.waitFor(() => expect(XHR.instances).toHaveLength(3));
  XHR.instances[2].respond(200, { accepted: ["f4.pdf"], rejected: [] });

  const result = await pending;
  expect(result.accepted).toEqual(["f0.pdf", "f1.pdf", "f2.pdf", "f4.pdf"]);
  expect(result.rejected).toEqual(["f3.pdf: exceeds 25 MB"]);
  expect(result.aborted).toBeFalsy();

  const percents = events.map((e) => e.percent);
  expect([...percents].sort((a, b) => a - b)).toEqual(percents);
  expect(events.at(-1)).toMatchObject({ percent: 100, processedFiles: 5, totalFiles: 5 });
});

test("retries a failed chunk once and continues with remaining chunks", async () => {
  const XHR = stubFakeXhr();
  const files = Array.from({ length: 4 }, (_, i) => sizedFile(`f${i}.pdf`, 100));

  const pending = uploadDocuments(files, { chunkMaxFiles: 2, retryDelayMs: 0 });
  expect(XHR.instances).toHaveLength(1);
  XHR.instances[0].failNetwork();
  await vi.waitFor(() => expect(XHR.instances).toHaveLength(2));

  XHR.instances[1].respond(200, { accepted: ["f0.pdf", "f1.pdf"], rejected: [] });
  await vi.waitFor(() => expect(XHR.instances).toHaveLength(3));
  XHR.instances[2].respond(200, { accepted: ["f2.pdf", "f3.pdf"], rejected: [] });

  const result = await pending;
  expect(result.accepted).toEqual(["f0.pdf", "f1.pdf", "f2.pdf", "f3.pdf"]);
  expect(result.rejected).toEqual([]);
});

test("marks files rejected with server detail after both attempts fail and still uploads later chunks", async () => {
  const XHR = stubFakeXhr();
  const files = Array.from({ length: 3 }, (_, i) => sizedFile(`f${i}.pdf`, 100));

  const pending = uploadDocuments(files, { chunkMaxFiles: 1, retryDelayMs: 0 });
  expect(XHR.instances).toHaveLength(1);
  XHR.instances[0].respond(413, { detail: "batch exceeds limit" });
  await vi.waitFor(() => expect(XHR.instances).toHaveLength(2));
  XHR.instances[1].respond(413, { detail: "batch exceeds limit" });

  await vi.waitFor(() => expect(XHR.instances).toHaveLength(3));
  expect(XHR.instances[2].fileNames()).toEqual(["f1.pdf"]);
  XHR.instances[2].respond(200, { accepted: ["f1.pdf"], rejected: [] });
  await vi.waitFor(() => expect(XHR.instances).toHaveLength(4));
  expect(XHR.instances[3].fileNames()).toEqual(["f2.pdf"]);
  XHR.instances[3].respond(200, { accepted: ["f2.pdf"], rejected: [] });

  const result = await pending;
  expect(result.accepted).toEqual(["f1.pdf", "f2.pdf"]);
  expect(result.rejected).toHaveLength(1);
  expect(result.rejected[0]).toContain("f0.pdf");
  expect(result.rejected[0]).toContain("batch exceeds limit");
});

test("cancel aborts active XHR, stops remaining chunks, and returns partial accepted files", async () => {
  const XHR = stubFakeXhr();
  const controller = new AbortController();
  const files = Array.from({ length: 4 }, (_, i) => sizedFile(`f${i}.pdf`, 100));

  const pending = uploadDocuments(files, {
    chunkMaxFiles: 1,
    retryDelayMs: 0,
    signal: controller.signal,
  });
  XHR.instances[0].respond(200, { accepted: ["f0.pdf"], rejected: [] });
  await vi.waitFor(() => expect(XHR.instances).toHaveLength(2));

  controller.abort();
  const result = await pending;

  expect(XHR.instances).toHaveLength(2);
  expect(XHR.instances[1].aborted).toBe(true);
  expect(result).toEqual({ accepted: ["f0.pdf"], rejected: [], aborted: true });
});

test("cancel during retry delay does not send the retry request", async () => {
  const XHR = stubFakeXhr();
  const controller = new AbortController();

  const pending = uploadDocuments([sizedFile("only.pdf", 10)], {
    retryDelayMs: 50,
    signal: controller.signal,
  });
  XHR.instances[0].failNetwork();
  await Promise.resolve();
  controller.abort();

  const result = await pending;
  expect(XHR.instances).toHaveLength(1);
  expect(result.aborted).toBe(true);
  expect(result.accepted).toEqual([]);
});
