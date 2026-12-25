import type { TraceStep } from "./api";

export type NarrationSegment =
  | { kind: "step"; stepId: string }
  | { kind: "reasoning"; text: string };

export function legacyStepKey(step: TraceStep, index: number): string {
  return step.id && step.id.length > 0 ? step.id : `legacy-${index}`;
}

export function upsertLiveStep(
  steps: TraceStep[],
  incoming: TraceStep,
): { steps: TraceStep[]; key: string } {
  const id = incoming.id;
  if (id) {
    const idx = steps.findIndex((s) => s.id === id);
    if (idx >= 0) {
      return {
        steps: steps.map((s, i) => (i === idx ? { ...steps[i], ...incoming } : s)),
        key: id,
      };
    }
    return { steps: [...steps, incoming], key: id };
  }
  return { steps: [...steps, incoming], key: `legacy-${steps.length}` };
}

export function narrationWithStep(
  segments: NarrationSegment[],
  stepKey: string,
): NarrationSegment[] {
  if (segments.some((s) => s.kind === "step" && s.stepId === stepKey)) return segments;
  return [...segments, { kind: "step", stepId: stepKey }];
}

export function narrationWithReasoning(
  segments: NarrationSegment[],
  delta: string,
): NarrationSegment[] {
  if (!delta) return segments;
  const last = segments[segments.length - 1];
  if (last && last.kind === "reasoning") {
    const merged: NarrationSegment = { kind: "reasoning", text: last.text + delta };
    return [...segments.slice(0, -1), merged];
  }
  return [...segments, { kind: "reasoning", text: delta }];
}

export function narrationFromStored(
  steps: TraceStep[],
  reasoning?: string,
): NarrationSegment[] {
  const out: NarrationSegment[] = [];
  if (reasoning) out.push({ kind: "reasoning", text: reasoning });
  steps.forEach((s, i) => out.push({ kind: "step", stepId: legacyStepKey(s, i) }));
  return out;
}

export function resolveSegmentStep(
  steps: TraceStep[],
  stepId: string,
): TraceStep | null {
  for (let i = 0; i < steps.length; i++) {
    const s = steps[i];
    if (s && legacyStepKey(s, i) === stepId) return s;
  }
  return null;
}
