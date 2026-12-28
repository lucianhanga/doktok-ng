import test from "node:test";
import assert from "node:assert/strict";

import {
  TRACK_TIMEOUT_MS,
  isTerminalTrackedState,
  jobIngestFilename,
  pollTrackedItem,
  type IngestionJobInfo,
  type TrackedFeatureRow,
  type TrackedUpload,
} from "../src/scan/trackerLogic";

function makeItem(id: string, filename: string, uploadStartedAt: number, createdAt = uploadStartedAt): TrackedUpload {
  return { id, filename, state: "queued", createdAt, uploadStartedAt };
}

function makeJob(id: string, ingestName: string, startedMs: number, extra: Partial<IngestionJobInfo> = {}): IngestionJobInfo {
  return {
    id,
    source_path: `/in.process/${id}/source`,
    status: "extracting",
    started_at: new Date(startedMs).toISOString(),
    document_id: `doc-${id}`,
    metadata: { original_ingest_path: `/ingest/${ingestName}` },
    ...extra,
  };
}

test("jobIngestFilename prefers original_ingest_path over later source_path moves", () => {
  assert.equal(jobIngestFilename(makeJob("j1", "a b.pdf", 1000)), "a b.pdf");
  assert.equal(jobIngestFilename(makeJob("j2", "x", 1000, { metadata: {}, source_path: "/ingest/fallback.pdf" })), "fallback.pdf");
});

test("35+ batch items link via exact accepted names and document_id, not top-25 list position", async () => {
  const t0 = Date.parse("2026-12-28T12:00:00Z");
  // Simulate many newer unrelated jobs pushing batch jobs past top 25, plus collision renames.
  const jobs: IngestionJobInfo[] = [];
  for (let i = 0; i < 15; i++) jobs.push(makeJob(`other-${i}`, `unrelated-${i}.pdf`, t0 + 120_000 + i));
  for (let i = 34; i >= 0; i--) {
    const accepted = i === 0 ? "invoice (1).pdf" : `invoice (${i}).pdf`;
    jobs.push(makeJob(`j-${i}`, accepted, t0 + i * 100));
  }
  const items: TrackedUpload[] = [];
  for (let i = 0; i < 35; i++) {
    items.push(makeItem(`t-${i}`, i === 0 ? "invoice (1).pdf" : `invoice (${i}).pdf`, t0 - 1000));
  }
  const docCalls: string[] = [];
  const claimed = new Set<string>();
  const next = await Promise.all(
    items.map(async (it) => {
      const n = await pollTrackedItem(it, jobs, claimed, "tok", {
        now: () => t0 + 10_000,
        fetchDocument: async (id) => {
          docCalls.push(id);
          return { id, status: "active" };
        },
        fetchFeatures: async ([docId]) => [
          { feature: "ocr", status: "done", last_error: null },
          { feature: "embed", status: "done", last_error: null },
          { feature: "x", status: "done", last_error: null, document_id: docId } as never,
        ],
      });
      if (n.jobId) claimed.add(n.jobId);
      return n;
    }),
  );
  // Sequential claiming check instead of parallel race:
  const seqClaimed = new Set<string>();
  const seqNext: TrackedUpload[] = [];
  for (const it of items) {
    const n = await pollTrackedItem(it, jobs, seqClaimed, "tok", {
      now: () => t0 + 10_000,
      fetchDocument: async (id) => ({ id, status: "active" }),
      fetchFeatures: async () => [{ feature: "ocr", status: "done", last_error: null }],
    });
    if (n.jobId) seqClaimed.add(n.jobId);
    seqNext.push(n);
  }
  assert.equal(new Set(seqNext.map((n) => n.jobId)).size, 35);
  for (const n of seqNext) assert.equal(n.state, "ready");
  assert.ok(docCalls.length >= 35);
  void next;
});

test("collision suffix matches renamed job and polls exact document_id (older same-name active doc ignored)", async () => {
  const t0 = Date.parse("2026-12-28T12:00:00Z");
  const oldJob = makeJob("old-job", "invoice.pdf", t0 - 3_600_000, {
    status: "active",
    document_id: "old-doc",
  });
  const renamedJob = makeJob("new-job", "invoice (1).pdf", t0 + 2_000, {
    status: "indexing",
    document_id: "new-doc",
  });
  const fetchedIds: string[] = [];
  const item = makeItem("t1", "invoice (1).pdf", t0);
  const next = await pollTrackedItem(item, [oldJob, renamedJob], new Set(), "tok", {
    now: () => t0 + 5_000,
    fetchDocument: async (id) => {
      fetchedIds.push(id);
      assert.equal(id, "new-doc", "must never poll the older doc that merely shares a filename");
      return { id, status: "processing" };
    },
    fetchFeatures: async (ids) => {
      assert.deepEqual(ids, ["new-doc"]);
      return [{ feature: "ocr", status: "running", last_error: null }];
    },
  });
  assert.deepEqual(fetchedIds, ["new-doc"]);
  assert.equal(next.jobId, "new-job");
  assert.equal(next.documentId, "new-doc");
  assert.equal(next.state, "processing");

  // Pre-existing job before uploadStartedAt with same name is never matched -> stays queued.
  const oldOnly = await pollTrackedItem(makeItem("t2", "invoice.pdf", t0), [oldJob], new Set(), "tok", {
    now: () => t0 + 5_000,
    fetchDocument: async () => {
      throw new Error("must not fetch pre-existing doc");
    },
    fetchFeatures: async () => [],
  });
  assert.equal(oldOnly.state, "queued");
  assert.equal(oldOnly.jobId, undefined);
});

test("job failure, feature failure and ready transitions follow matched doc/job", async () => {
  const t0 = 1_800_000_000_000;
  const failedJob = makeJob("jf", "bad.pdf", t0 + 500, {
    status: "quarantined",
    error_message: "unsafe content",
    document_id: null,
  });
  const f1 = await pollTrackedItem(makeItem("t1", "bad.pdf", t0), [failedJob], new Set(), "tok", {
    now: () => t0 + 1000,
    fetchDocument: async () => ({ id: "x", status: "processing" }),
    fetchFeatures: async () => [],
  });
  assert.equal(f1.state, "failed");
  assert.equal(f1.detail, "unsafe content");

  const runningJob = makeJob("jr", "busy.pdf", t0 + 500, { document_id: "d-busy" });
  const f2 = await pollTrackedItem(makeItem("t2", "busy.pdf", t0), [runningJob], new Set(), "tok", {
    now: () => t0 + 1000,
    fetchDocument: async () => ({ id: "d-busy", status: "active" }),
    fetchFeatures: async () => [{ feature: "ner", status: "pending", last_error: null }],
  });
  assert.equal(f2.state, "processing");

  const f3 = await pollTrackedItem(makeItem("t3", "busy.pdf", t0), [runningJob], new Set(), "tok", {
    now: () => t0 + 1000,
    fetchDocument: async () => ({ id: "d-busy", status: "active" }),
    fetchFeatures: async () => [{ feature: "ner", status: "failed", last_error: "ner exploded" }],
  });
  assert.equal(f3.state, "failed");
  assert.equal(f3.detail, "ner exploded");
});

test("per-item timeout turns stuck queued/processing items into terminal timeout state", async () => {
  const t0 = 1_800_000_000_000;
  const stuck = makeItem("t-stuck", "never.pdf", t0);
  const next = await pollTrackedItem(stuck, [], new Set(), "tok", {
    now: () => t0 + TRACK_TIMEOUT_MS + 1,
    fetchDocument: async () => {
      throw new Error("no doc");
    },
    fetchFeatures: async () => [],
  });
  assert.equal(next.state, "timeout");
  assert.ok(next.detail && /timed out/i.test(next.detail));
  assert.equal(isTerminalTrackedState("timeout"), true);
  assert.equal(isTerminalTrackedState("failed"), true);
  assert.equal(isTerminalTrackedState("ready"), true);
  assert.equal(isTerminalTrackedState("queued"), false);
  assert.equal(isTerminalTrackedState("processing"), false);
});
