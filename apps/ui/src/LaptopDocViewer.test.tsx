import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

if (typeof window.PointerEvent === "undefined") {
  window.PointerEvent = window.MouseEvent as unknown as typeof window.PointerEvent;
}

import {
  DEFAULT_INSPECTOR_WIDTH,
  INSPECTOR_STEP_PX,
  MIN_INSPECTOR_WIDTH,
  clampInspectorWidth,
  maxInspectorWidth,
  readInspectorWidth,
  saveInspectorWidth,
  InspectorResizeHandle,
} from "./LaptopDocViewer";

afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

beforeEach(() => {
  localStorage.clear();
});

test("inspector width clamp respects min and dynamic max and persists cleanly", () => {
  expect(maxInspectorWidth(1000)).toBe(650);
  expect(clampInspectorWidth(50, 1000)).toBe(MIN_INSPECTOR_WIDTH);
  expect(clampInspectorWidth(2000, 1000)).toBe(650);
  expect(clampInspectorWidth(Number.NaN, 1000)).toBe(DEFAULT_INSPECTOR_WIDTH);

  expect(readInspectorWidth()).toBe(DEFAULT_INSPECTOR_WIDTH);
  saveInspectorWidth(450);
  expect(readInspectorWidth()).toBe(450);
  localStorage.setItem("doktok.dv.inspectorWidth", "not-a-number");
  expect(readInspectorWidth()).toBe(DEFAULT_INSPECTOR_WIDTH);
});

test("separator keyboard Home/Arrows, double-click reset, and pointer drag semantics", () => {
  const onChange = vi.fn();
  render(<InspectorResizeHandle width={400} onChange={onChange} />);
  const sep = screen.getByRole("separator", { name: "Resize information panel" });
  expect(sep).toHaveAttribute("aria-orientation", "vertical");

  fireEvent.keyDown(sep, { key: "ArrowLeft" });
  expect(onChange).toHaveBeenLastCalledWith(400 + INSPECTOR_STEP_PX);
  fireEvent.keyDown(sep, { key: "ArrowRight" });
  expect(onChange).toHaveBeenLastCalledWith(400 - INSPECTOR_STEP_PX);
  fireEvent.keyDown(sep, { key: "Home" });
  expect(onChange).toHaveBeenLastCalledWith(DEFAULT_INSPECTOR_WIDTH);
  fireEvent.doubleClick(sep);
  expect(onChange).toHaveBeenLastCalledWith(DEFAULT_INSPECTOR_WIDTH);

  onChange.mockClear();
  fireEvent.pointerDown(sep, { clientX: 500 });
  fireEvent.pointerMove(window, { clientX: 420 }); // drag 80px left -> wider by 80
  expect(onChange).toHaveBeenLastCalledWith(480);
  fireEvent.pointerMove(window, { clientX: 560 }); // drag right of start -> narrower than start
  expect(onChange).toHaveBeenLastCalledWith(340);
  fireEvent.pointerUp(window);
  onChange.mockClear();
  fireEvent.pointerMove(window, { clientX: 100 });
  expect(onChange).not.toHaveBeenCalled();
});
