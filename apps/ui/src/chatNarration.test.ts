import { expect, test } from "vitest";

import type { TraceStep } from "./api";
import {
  legacyStepKey,
  narrationFromStored,
  narrationWithReasoning,
  narrationWithStep,
  resolveSegmentStep,
  upsertLiveStep,
} from "./chatNarration";

test("upsertLiveStep replaces running step in place by id on completion and appends new steps", () => {
  const running: TraceStep = { id: "a1", kind: "draft", label: "Drafting", status: "running" };
  const r1 = upsertLiveStep([], running);
  expect(r1.steps).toHaveLength(1);
  expect(r1.key).toBe("a1");

  const other: TraceStep = { id: "a2", kind: "retrieve", label: "Searching", status: "running" };
  const r2 = upsertLiveStep(r1.steps, other);
  const done: TraceStep = { id: "a1", kind: "draft", label: "Draft 1", status: "done", duration_ms: 500 };
  const r3 = upsertLiveStep(r2.steps, done);

  expect(r3.key).toBe("a1");
  expect(r3.steps).toHaveLength(2);
  expect(r3.steps[0].label).toBe("Draft 1");
  expect(r3.steps[0].status).toBe("done");
  expect(r3.steps[0].duration_ms).toBe(500);
  expect(r3.steps[1].id).toBe("a2");
});

test("legacy steps without id get positional keys and never crash", () => {
  const legacy: TraceStep = { kind: "compose", label: "Legacy step" };
  const r = upsertLiveStep([], legacy);
  expect(r.steps).toHaveLength(1);
  expect(r.key).toBe("legacy-0");
  expect(legacyStepKey(legacy, 4)).toBe("legacy-4");
});

test("narration reducers interleave reasoning chunks and step cards in arrival order without duplicates", () => {
  let segs = narrationWithStep([], "s1");
  segs = narrationWithReasoning(segs, "Thinking ");
  segs = narrationWithReasoning(segs, "more");
  segs = narrationWithStep(segs, "s2");
  segs = narrationWithReasoning(segs, "Draft note");
  // Completion arrives later for s1: segment already present -> no duplicate card
  segs = narrationWithStep(segs, "s1");

  expect(segs).toEqual([
    { kind: "step", stepId: "s1" },
    { kind: "reasoning", text: "Thinking more" },
    { kind: "step", stepId: "s2" },
    { kind: "reasoning", text: "Draft note" },
  ]);
  expect(narrationWithReasoning(segs, "")).toBe(segs);
});

test("narrationFromStored and resolveSegmentStep rebuild persisted turns cleanly", () => {
  const steps: TraceStep[] = [
    { id: "p1", kind: "plan", label: "Plan", status: "done" },
    { kind: "compose", label: "Old compose", status: "done" },
  ];
  const segs = narrationFromStored(steps, "old reasoning");
  expect(segs[0]).toEqual({ kind: "reasoning", text: "old reasoning" });
  expect(segs[1]).toEqual({ kind: "step", stepId: "p1" });
  expect(segs[2]).toEqual({ kind: "step", stepId: "legacy-1" });
  expect(resolveSegmentStep(steps, "p1")?.label).toBe("Plan");
  expect(resolveSegmentStep(steps, "legacy-1")?.label).toBe("Old compose");
  expect(resolveSegmentStep(steps, "missing")).toBeNull();
});
