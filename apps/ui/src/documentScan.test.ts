import { describe, expect, it } from "vitest";

import { computeOutputSize, defaultCorners, orderCorners, type Point } from "./documentScan";
import { defaultScanFilename, sanitizePdfFilename } from "./scanPdf";

describe("orderCorners", () => {
  it("orders an axis-aligned quad given in scrambled order", () => {
    const tl = { x: 10, y: 20 };
    const tr = { x: 110, y: 20 };
    const br = { x: 110, y: 220 };
    const bl = { x: 10, y: 220 };
    const c = orderCorners([br, tl, bl, tr]);
    expect(c).toEqual({ topLeft: tl, topRight: tr, bottomLeft: bl, bottomRight: br });
  });

  it("orders a skewed/rotated quad into TL, TR, BR, BL positions", () => {
    const tl = { x: 180, y: 110 };
    const tr = { x: 620, y: 150 };
    const br = { x: 680, y: 860 };
    const bl = { x: 110, y: 780 };
    for (const perm of [
      [tl, tr, br, bl],
      [tr, br, bl, tl],
      [bl, br, tr, tl],
      [br, bl, tl, tr],
    ]) {
      const c = orderCorners(perm);
      expect(c.topLeft).toEqual(tl);
      expect(c.topRight).toEqual(tr);
      expect(c.bottomRight).toEqual(br);
      expect(c.bottomLeft).toEqual(bl);
    }
  });

  it("keeps corners consistent for clockwise and counter-clockwise input", () => {
    const pts: Point[] = [
      { x: 50, y: 10 },
      { x: 240, y: 40 },
      { x: 200, y: 300 },
      { x: 20, y: 260 },
    ];
    const cw = orderCorners(pts);
    const ccw = orderCorners([...pts].reverse());
    expect(cw).toEqual(ccw);
  });

  it("throws on non-quad input", () => {
    expect(() => orderCorners([{ x: 0, y: 0 }])).toThrow();
  });
});

describe("computeOutputSize", () => {
  it("preserves landscape/portrait aspect and caps the long edge", () => {
    const portrait = computeOutputSize(
      {
        topLeft: { x: 0, y: 0 },
        topRight: { x: 1000, y: 0 },
        bottomLeft: { x: 0, y: 2000 },
        bottomRight: { x: 1000, y: 2000 },
      },
      1800,
    );
    expect(portrait).toEqual({ width: 900, height: 1800 });
    const landscape = computeOutputSize(
      {
        topLeft: { x: 0, y: 0 },
        topRight: { x: 2000, y: 0 },
        bottomLeft: { x: 0, y: 1000 },
        bottomRight: { x: 2000, y: 1000 },
      },
      1800,
    );
    expect(landscape).toEqual({ width: 1800, height: 900 });
  });

  it("does not upscale small quads and keeps minimum size positive", () => {
    const small = computeOutputSize(defaultCorners(200, 100, 0.05), 1800);
    expect(small.width).toBeGreaterThan(0);
    expect(small.width).toBeLessThanOrEqual(200);
    expect(small.height).toBeLessThanOrEqual(100);
  });
});

describe("scan filenames", () => {
  it("formats default timestamped pdf name", () => {
    expect(defaultScanFilename(new Date(2026, 11, 27, 9, 5, 3))).toBe("scan-20261227-090503.pdf");
  });

  it("sanitizes illegal filename characters and enforces .pdf", () => {
    expect(sanitizePdfFilename("Vertrag 2026")).toBe("Vertrag 2026.pdf");
    expect(sanitizePdfFilename("a/b:c*?.PDF")).toBe("a-b-c--.PDF");
    expect(sanitizePdfFilename("   ")).toMatch(/^scan-\d{8}-\d{6}\.pdf$/);
  });
});
