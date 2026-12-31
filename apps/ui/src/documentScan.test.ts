import { afterEach, describe, expect, it, vi } from "vitest";

import {
  SETTLE_WINDOW_MS,
  SHARPNESS_BLUR_THRESHOLD,
  SHARPNESS_MIN_SCORE,
  SHARPNESS_REL_TOL,
  SHARPNESS_WINDOW_MS,
  computeOutputSize,
  cornerDriftRatio,
  defaultCorners,
  isReasonableQuad,
  lerpCorners,
  measurePageSharpness,
  nextFocusSharpness,
  nextStability,
  orderCorners,
  scaleCorners,
  type Corners,
  type FocusSharpnessState,
  type Point,
} from "./documentScan";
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

describe("quad validation & live auto-capture helpers", () => {
  const frameQuad = [
    { x: 100, y: 100 },
    { x: 500, y: 110 },
    { x: 510, y: 700 },
    { x: 90, y: 690 },
  ];

  it("accepts a normal paper quad and rejects tiny or degenerate quads", () => {
    expect(isReasonableQuad(frameQuad, 600, 800)).toBe(true);
    expect(
      isReasonableQuad(
        [
          { x: 10, y: 10 },
          { x: 30, y: 10 },
          { x: 30, y: 30 },
          { x: 10, y: 30 },
        ],
        600,
        800,
      ),
    ).toBe(false);
    // Self-intersecting bow-tie fails consistent cross sign test
    expect(
      isReasonableQuad(
        [
          { x: 100, y: 100 },
          { x: 500, y: 700 },
          { x: 500, y: 100 },
          { x: 100, y: 700 },
        ],
        600,
        800,
      ),
    ).toBe(false);
  });

  it("lerpCorners and scaleCorners interpolate and scale per named corner", () => {
    const a = defaultCorners(100, 100, 0);
    const b = scaleCorners(a, 2, 3);
    const mid = lerpCorners(a, b, 0.5);
    expect(mid.topRight.x).toBeCloseTo(150);
    expect(mid.bottomLeft.y).toBeCloseTo(200);
    expect(cornerDriftRatio(a, a)).toBe(0);
  });

  it("nextStability only captures after hold time and respects cooldown", () => {
    let r = nextStability(frameQuad ? orderCorners(frameQuad) : null, null, null, 1000, 0, 900);
    expect(r.capture).toBe(false);
    const stable = orderCorners(frameQuad);
    r = nextStability(stable, stable, r.stableSince, 1600, 0, 900);
    expect(r.capture).toBe(false);
    r = nextStability(stable, stable, r.stableSince, 1900, 0, 900);
    expect(r.capture).toBe(true);

    // Cooldown blocks capture even after long stability
    r = nextStability(stable, stable, 1000, 2000, 5000, 900);
    expect(r.capture).toBe(false);
    expect(r.progress).toBe(0);

    // Moving quad resets stability timer
    const moved = orderCorners(frameQuad.map((p) => ({ x: p.x + 80, y: p.y + 60 })));
    r = nextStability(moved, stable, 1000, 2100, 0, 900);
    expect(r.stableSince).toBe(2100);
    expect(r.capture).toBe(false);

    // Null raw corners clears stability
    r = nextStability(null, stable, 1000, 2200, 0, 900);
    expect(r.stableSince).toBeNull();
  });
});

const fullQuad: Corners = {
  topLeft: { x: 0, y: 0 },
  topRight: { x: 800, y: 0 },
  bottomLeft: { x: 0, y: 600 },
  bottomRight: { x: 800, y: 600 },
};

function makeRgbaBuffer(w: number, h: number, pixel: (x: number, y: number) => number): Uint8ClampedArray {
  const data = new Uint8ClampedArray(w * h * 4);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const v = pixel(x, y);
      const i = (y * w + x) * 4;
      data[i] = v;
      data[i + 1] = v;
      data[i + 2] = v;
      data[i + 3] = 255;
    }
  }
  return data;
}

function mockCanvasPixels(width: number, height: number, data: Uint8ClampedArray | null) {
  const drawImage = vi.fn();
  const getImageData = vi.fn(() => {
    if (!data) throw new Error("tainted canvas");
    return { data, width, height } as unknown as ImageData;
  });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (
    this: HTMLCanvasElement,
  ) {
    // Report readback dimensions matching the requested canvas element.
    return {
      drawImage: (...args: unknown[]) => drawImage(...args),
      getImageData: () => {
        if (!data) return getImageData();
        const w = this.width;
        const h = this.height;
        if (w * h * 4 !== data.length) {
          // Regenerate matching size for non-default ROI dimensions.
          const scaled = new Uint8ClampedArray(w * h * 4);
          for (let i = 0; i < scaled.length; i += 4) {
            scaled[i] = data[i % data.length];
            scaled[i + 1] = scaled[i];
            scaled[i + 2] = scaled[i];
            scaled[i + 3] = 255;
          }
          return { data: scaled, width: w, height: h };
        }
        return { data, width: w, height: h };
      },
    } as unknown as CanvasRenderingContext2D;
  });
  return { drawImage, getImageData };
}

describe("sharpness constants and measurePageSharpness", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("exports documented sharpness constants", () => {
    expect(SHARPNESS_MIN_SCORE).toBe(100);
    expect(SHARPNESS_BLUR_THRESHOLD).toBeGreaterThanOrEqual(SHARPNESS_MIN_SCORE);
    expect(SHARPNESS_REL_TOL).toBe(0.08);
    expect(SHARPNESS_WINDOW_MS).toBe(500);
    expect(SETTLE_WINDOW_MS).toBe(3000);
  });

  it("computes high Laplacian variance for sharp edges and zero for flat regions", () => {
    const flat = new Uint8ClampedArray(200 * 200 * 4);
    for (let i = 0; i < flat.length; i += 4) {
      flat[i] = 200;
      flat[i + 1] = 200;
      flat[i + 2] = 200;
      flat[i + 3] = 255;
    }
    const flatCtx = mockCanvasPixels(200, 200, flat);
    const flatScore = measurePageSharpness(document.createElement("canvas"), fullQuad, 200);
    expect(flatScore).toBe(0);
    expect(flatCtx.drawImage).toHaveBeenCalledTimes(1);

    vi.restoreAllMocks();
    // Alternating vertical bars produce crisp step edges -> high variance.
    mockCanvasPixels(200, 200, makeRgbaBuffer(200, 200, (x) => (x % 2 === 0 ? 20 : 240)));
    const sharpScore = measurePageSharpness(document.createElement("canvas"), fullQuad, 200);
    expect(sharpScore).not.toBeNull();
    expect(sharpScore as number).toBeGreaterThan(SHARPNESS_MIN_SCORE);
    expect(sharpScore as number).toBeGreaterThan(10000);
  });

  it("draws only the 18% shrunk interior quad ROI clamped to source bounds", () => {
    const { drawImage } = mockCanvasPixels(200, 200, makeRgbaBuffer(200, 200, () => 128));
    const canvas = document.createElement("canvas");
    canvas.width = 1000;
    canvas.height = 800;
    // Quad extends beyond source top-left; interior shrink pulls it back in.
    const quad: Corners = {
      topLeft: { x: -200, y: -100 },
      topRight: { x: 1000, y: 0 },
      bottomLeft: { x: -100, y: 900 },
      bottomRight: { x: 1100, y: 800 },
    };
    measurePageSharpness(canvas, quad, 200);
    expect(drawImage).toHaveBeenCalledTimes(1);
    const args = drawImage.mock.calls[0].slice(1) as number[];
    const [sx, sy, sw, sh, dx, dy, dw, dh] = args;
    expect(sx).toBeGreaterThanOrEqual(0);
    expect(sy).toBeGreaterThanOrEqual(0);
    expect(sx + sw).toBeLessThanOrEqual(1000);
    expect(sy + sh).toBeLessThanOrEqual(800);
    expect(dx).toBe(0);
    expect(dy).toBe(0);
    expect(Math.max(dw, dh)).toBe(200);
    expect(dw).toBeGreaterThanOrEqual(160);
    expect(dh).toBeGreaterThanOrEqual(160);
  });

  it("returns null when 2d context, getImageData or ROI is unavailable", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    expect(measurePageSharpness(document.createElement("canvas"), fullQuad)).toBeNull();

    vi.restoreAllMocks();
    mockCanvasPixels(200, 200, null);
    expect(measurePageSharpness(document.createElement("canvas"), fullQuad)).toBeNull();

    vi.restoreAllMocks();
    const tinyQuad: Corners = {
      topLeft: { x: 10, y: 10 },
      topRight: { x: 12, y: 10 },
      bottomLeft: { x: 10, y: 12 },
      bottomRight: { x: 12, y: 12 },
    };
    expect(measurePageSharpness(document.createElement("canvas"), tinyQuad)).toBeNull();
  });

  it("uses videoWidth/videoHeight intrinsic size for live HTMLVideoElement sources", () => {
    const { drawImage } = mockCanvasPixels(200, 200, makeRgbaBuffer(200, 200, () => 128));
    const video = document.createElement("video");
    Object.defineProperty(video, "videoWidth", { value: 1280, configurable: true });
    Object.defineProperty(video, "videoHeight", { value: 960, configurable: true });
    const quad: Corners = {
      topLeft: { x: 64, y: 48 },
      topRight: { x: 1216, y: 48 },
      bottomLeft: { x: 64, y: 912 },
      bottomRight: { x: 1216, y: 912 },
    };
    expect(measurePageSharpness(video, quad, 200)).toBe(0);
    expect(drawImage).toHaveBeenCalledTimes(1);
    const [, sx, sy, sw, sh] = drawImage.mock.calls[0] as unknown as [unknown, number, number, number, number];
    expect(sx).toBeGreaterThanOrEqual(0);
    expect(sy).toBeGreaterThanOrEqual(0);
    expect(sx + sw).toBeLessThanOrEqual(1280);
    expect(sy + sh).toBeLessThanOrEqual(960);
  });
});

describe("nextFocusSharpness", () => {
  function runSequence(
    values: Array<[number, number | null]>,
    stableSince: number | null,
  ): FocusSharpnessState {
    let state: FocusSharpnessState | null = null;
    for (const [now, sample] of values) {
      state = nextFocusSharpness(state, sample, now, stableSince);
    }
    if (!state) throw new Error("empty sequence");
    return state;
  }

  it("fails open on null sample even without corner stability", () => {
    const r = nextFocusSharpness(null, null, 1000, null);
    expect(r.converged).toBe(true);
    expect(r.progress).toBe(1);
    expect(r.samples).toEqual([]);
  });

  it("resets state when cornerStableSinceMs is null", () => {
    const converged = runSequence(
      [
        [1000, 150],
        [1600, 150],
      ],
      1000,
    );
    expect(converged.converged).toBe(true);
    const reset = nextFocusSharpness(converged, 150, 1700, null);
    expect(reset.converged).toBe(false);
    expect(reset.progress).toBe(0);
    expect(reset.samples).toEqual([]);
  });

  it("holds back rising/unconverged sharpness even after 500 ms window", () => {
    const r = runSequence(
      [
        [1000, 110],
        [1100, 140],
        [1200, 180],
        [1300, 230],
        [1400, 290],
        [1500, 360],
        [1600, 440],
      ],
      1000,
    );
    expect(r.converged).toBe(false);
    expect(r.progress).toBeLessThanOrEqual(1);
  });

  it("converges a settled sharp sequence only after window duration and floor are met", () => {
    let s: FocusSharpnessState | null = null;
    s = nextFocusSharpness(s, 160, 1000, 1000);
    s = nextFocusSharpness(s, 162, 1200, 1000);
    expect(s.converged).toBe(false);
    s = nextFocusSharpness(s, 161, 1499, 1000);
    expect(s.converged).toBe(false); // span 499 < 500
    s = nextFocusSharpness(s, 160, 1520, 1000);
    expect(s.converged).toBe(true);
    expect(s.progress).toBe(1);

    // Below sharpness floor never converges despite zero spread.
    let low: FocusSharpnessState | null = null;
    low = nextFocusSharpness(low, 40, 2000, 2000);
    low = nextFocusSharpness(low, 40, 3000, 2000);
    expect(low.converged).toBe(false);
  });

  it("never fires on 3 s settle timeout while blurry and disarms until genuinely converged window", () => {
    let s: FocusSharpnessState | null = null;
    // Sharpness plateau below floor over 3+ seconds: never converges.
    for (let t = 1000; t <= 6000; t += 180) {
      s = nextFocusSharpness(s, 70, t, 1000);
      expect(s.converged).toBe(false);
      if (t - 1000 >= SETTLE_WINDOW_MS) {
        expect(s.settleTimedOut).toBe(true);
      }
    }

    // Changing to a higher plateau just past timeout: window must become genuinely converged first.
    for (let t = 6200; t <= 6500; t += 100) {
      s = nextFocusSharpness(s, 180, t, 1000);
      expect(s.converged).toBe(false); // mixed old 70 samples still in window
    }
    // After old samples age out, a clean >=500ms settled window converges even after 3 s.
    for (let t = 6600; t <= 7000; t += 100) {
      s = nextFocusSharpness(s, 180, t, 1000);
    }
    const recovered = s as FocusSharpnessState;
    expect(recovered.converged).toBe(true);
    expect(recovered.settleTimedOut).toBe(false);
  });

  it("resets window on corner stability anchor change and bounds sample buffer length", () => {
    let s: FocusSharpnessState | null = null;
    for (let t = 1000; t <= 1600; t += 120) {
      s = nextFocusSharpness(s, 150, t, 1000);
    }
    expect(s?.converged).toBe(true);
    // Corner stability re-acquired at t=2000 -> anchor changes, window resets to current sample only.
    const reset = nextFocusSharpness(s, 150, 2000, 2000);
    expect(reset.converged).toBe(false);
    expect(reset.samples).toHaveLength(1);
    expect(reset.samples[0].t).toBe(2000);

    let bounded: FocusSharpnessState | null = null;
    for (let t = 2000; t <= 60000; t += 180) {
      bounded = nextFocusSharpness(bounded, 150, t, 2000);
      expect(bounded?.samples.length).toBeLessThanOrEqual(6);
    }
    expect(bounded?.converged).toBe(true);
  });
});
