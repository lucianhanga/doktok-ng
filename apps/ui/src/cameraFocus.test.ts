import { afterEach, describe, expect, it, vi } from "vitest";

import {
  DEFAULT_SOURCE_MAX_EDGE,
  SLIDER_MAX,
  SLIDER_MIN,
  applyFocusConstraint,
  captureStillOrPreview,
  distanceToSlider,
  mapViewfinderTapToPointOfInterest,
  readFocusCapabilities,
  sliderToDistance,
  type FocusDistanceRange,
} from "./cameraFocus";

function fakeTrack(props: Record<string, unknown>): MediaStreamTrack {
  return props as unknown as MediaStreamTrack;
}

function fakeVideo(w = 1920, h = 1080): HTMLVideoElement {
  const v = document.createElement("video");
  Object.defineProperty(v, "videoWidth", { value: w, configurable: true });
  Object.defineProperty(v, "videoHeight", { value: h, configurable: true });
  return v;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("readFocusCapabilities", () => {
  it("returns unsupported summary for null/undefined or missing getCapabilities", () => {
    expect(readFocusCapabilities(null)).toEqual({
      supportsContinuousAf: false,
      supportsSingleShot: false,
      supportsManualFocus: false,
      supportsPointsOfInterest: false,
      distanceRange: null,
      rawFocusModes: [],
    });
    expect(readFocusCapabilities(undefined).supportsContinuousAf).toBe(false);
    expect(readFocusCapabilities(fakeTrack({})).distanceRange).toBeNull();
  });

  it("handles throwing getCapabilities and non-array focusMode safely", () => {
    const throwing = fakeTrack({
      getCapabilities: () => {
        throw new Error("not supported");
      },
    });
    expect(readFocusCapabilities(throwing).supportsManualFocus).toBe(false);

    const badModes = fakeTrack({ getCapabilities: () => ({ focusMode: "continuous" }) });
    const r = readFocusCapabilities(badModes);
    expect(r.supportsContinuousAf).toBe(false);
    expect(r.rawFocusModes).toEqual([]);
  });

  it("parses full manual + continuous + point-of-interest capabilities", () => {
    const track = fakeTrack({
      getCapabilities: () => ({
        focusMode: ["continuous", "single-shot", "manual"],
        focusDistance: { min: 0.12, max: 8.4, step: 0.03 },
        pointsOfInterest: true,
      }),
    });
    expect(readFocusCapabilities(track)).toEqual({
      supportsContinuousAf: true,
      supportsSingleShot: true,
      supportsManualFocus: true,
      supportsPointsOfInterest: true,
      distanceRange: { min: 0.12, max: 8.4, step: 0.03 },
      rawFocusModes: ["continuous", "single-shot", "manual"],
    });
  });

  it("rejects distanceRange when manual mode or valid range is absent", () => {
    const validRange = { min: 0, max: 1, step: 0.05 };
    const noManualMode = fakeTrack({
      getCapabilities: () => ({ focusMode: ["continuous"], focusDistance: validRange }),
    });
    const r1 = readFocusCapabilities(noManualMode);
    expect(r1.supportsManualFocus).toBe(false);
    expect(r1.distanceRange).toBeNull();
    expect(r1.supportsContinuousAf).toBe(true);

    const invalidRanges = [
      { min: 0.2, max: 0.1, step: 0.01 },
      { min: 0, max: 0, step: 0.05 },
      { min: 0, max: 1, step: 0 },
      { min: 0, max: 1, step: -0.05 },
      { min: Number.NaN, max: 1, step: 0.05 },
      { min: 0, max: Number.POSITIVE_INFINITY, step: 0.05 },
      { min: 0, max: 1 },
    ];
    for (const focusDistance of invalidRanges) {
      const t = fakeTrack({ getCapabilities: () => ({ focusMode: ["manual"], focusDistance }) });
      const r = readFocusCapabilities(t);
      expect(r.distanceRange).toBeNull();
      expect(r.supportsManualFocus).toBe(false);
    }
  });

  it("handles pointsOfInterest boolean, array and object shapes", () => {
    for (const p of [true, ["center"], { max: 1 }]) {
      const t = fakeTrack({ getCapabilities: () => ({ pointsOfInterest: p }) });
      expect(readFocusCapabilities(t).supportsPointsOfInterest).toBe(true);
    }
    for (const p of [false, [], {}, undefined, null, 0]) {
      const t = fakeTrack({ getCapabilities: () => ({ pointsOfInterest: p }) });
      expect(readFocusCapabilities(t).supportsPointsOfInterest).toBe(false);
    }
  });

  it("recognizes iOS-WebKit-like continuous-only tracks without manual controls", () => {
    const ios = fakeTrack({ getCapabilities: () => ({ focusMode: ["continuous"] }) });
    const r = readFocusCapabilities(ios);
    expect(r.supportsContinuousAf).toBe(true);
    expect(r.supportsManualFocus).toBe(false);
    expect(r.distanceRange).toBeNull();
    expect(r.supportsPointsOfInterest).toBe(false);
  });
});

describe("applyFocusConstraint", () => {
  it("returns false for null track or missing applyConstraints", async () => {
    expect(await applyFocusConstraint(null, { focusMode: "continuous" })).toBe(false);
    expect(await applyFocusConstraint(fakeTrack({}), { focusMode: "continuous" })).toBe(false);
  });

  it("passes the constraint directly and returns true on resolve", async () => {
    const applyConstraints = vi.fn(async () => {});
    const track = fakeTrack({ applyConstraints });
    const constraint = { focusMode: "manual", focusDistance: 2.5 };
    expect(await applyFocusConstraint(track, constraint)).toBe(true);
    expect(applyConstraints).toHaveBeenCalledWith(constraint);
  });

  it("returns false on async rejection or sync throw without throwing", async () => {
    const rejecting = fakeTrack({ applyConstraints: vi.fn(() => Promise.reject(new Error("nope"))) });
    await expect(applyFocusConstraint(rejecting, { focusMode: "continuous" })).resolves.toBe(false);

    const throwing = fakeTrack({
      applyConstraints: () => {
        throw new Error("sync fail");
      },
    });
    await expect(applyFocusConstraint(throwing, { focusMode: "manual", focusDistance: 1 })).resolves.toBe(
      false,
    );
  });
});

describe("distanceToSlider and sliderToDistance", () => {
  it("maps endpoints and midpoints for non-zero min and fractional step", () => {
    const range: FocusDistanceRange = { min: 0.12, max: 8.4, step: 0.03 };
    expect(sliderToDistance(SLIDER_MIN, range)).toBe(0.12);
    const mid = sliderToDistance(500, range);
    expect(mid).toBe(4.26);
    expect(String(mid)).not.toContain("000000");
    const maxV = sliderToDistance(SLIDER_MAX, range);
    expect(maxV).toBeLessThanOrEqual(range.max);
    expect(maxV).toBeGreaterThanOrEqual(range.min);
  });

  it("snaps values to min + k*step with step precision and clamps bounds", () => {
    const range: FocusDistanceRange = { min: 0.1, max: 0.3, step: 0.05 };
    for (let pos = 0; pos <= 1000; pos += 37) {
      const v = sliderToDistance(pos, range);
      expect(v).toBeGreaterThanOrEqual(range.min);
      expect(v).toBeLessThanOrEqual(range.max);
      const k = (v - range.min) / range.step;
      expect(Math.abs(k - Math.round(k))).toBeLessThan(1e-9);
      expect(String(v).replace(/^-?\d+(\.\d+)?$/, "ok")).toBe("ok");
    }
    expect(sliderToDistance(-100, range)).toBe(range.min);
    expect(sliderToDistance(5000, range)).toBe(range.max);
  });

  it("handles millimeter-scale ranges and inverse mapping", () => {
    const range: FocusDistanceRange = { min: 100, max: 1000, step: 10 };
    expect(sliderToDistance(0, range)).toBe(100);
    expect(sliderToDistance(500, range)).toBe(550);
    expect(sliderToDistance(1000, range)).toBe(1000);
    expect(distanceToSlider(100, range)).toBe(0);
    expect(distanceToSlider(550, range)).toBe(500);
    expect(distanceToSlider(1000, range)).toBe(1000);
    expect(distanceToSlider(-20, range)).toBe(0);
    expect(distanceToSlider(5000, range)).toBe(1000);
    const halfStepInSliderUnits = ((range.step / (range.max - range.min)) * (SLIDER_MAX - SLIDER_MIN)) / 2 + 1;
    for (const pos of [0, 125, 250, 500, 777, 1000]) {
      const roundTrip = distanceToSlider(sliderToDistance(pos, range), range);
      expect(Math.abs(roundTrip - pos)).toBeLessThanOrEqual(halfStepInSliderUnits);
    }
  });
});

describe("mapViewfinderTapToPointOfInterest", () => {
  it("maps exact-fit boxes with center and corners", () => {
    expect(mapViewfinderTapToPointOfInterest(200, 200, 400, 400, 400, 400)).toEqual({ x: 0.5, y: 0.5 });
    expect(mapViewfinderTapToPointOfInterest(0, 0, 400, 400, 400, 400)).toEqual({ x: 0, y: 0 });
    expect(mapViewfinderTapToPointOfInterest(400, 400, 400, 400, 400, 400)).toEqual({ x: 1, y: 1 });
  });

  it("maps letterboxed coordinates and returns null for top/bottom bars", () => {
    // Container 400x600, video 400x200 -> displayed 400x200 at offY=200.
    expect(mapViewfinderTapToPointOfInterest(100, 250, 400, 600, 400, 200)).toEqual({ x: 0.25, y: 0.25 });
    expect(mapViewfinderTapToPointOfInterest(200, 300, 400, 600, 400, 200)).toEqual({ x: 0.5, y: 0.5 });
    expect(mapViewfinderTapToPointOfInterest(200, 150, 400, 600, 400, 200)).toBeNull();
    expect(mapViewfinderTapToPointOfInterest(200, 450, 400, 600, 400, 200)).toBeNull();
  });

  it("maps pillarboxed coordinates and returns null for side bars", () => {
    // Container 600x300, video 300x300 -> displayed 300x300 at offX=150.
    expect(mapViewfinderTapToPointOfInterest(225, 150, 600, 300, 300, 300)).toEqual({ x: 0.25, y: 0.5 });
    expect(mapViewfinderTapToPointOfInterest(300, 150, 600, 300, 300, 300)).toEqual({ x: 0.5, y: 0.5 });
    expect(mapViewfinderTapToPointOfInterest(100, 150, 600, 300, 300, 300)).toBeNull();
    expect(mapViewfinderTapToPointOfInterest(500, 150, 600, 300, 300, 300)).toBeNull();
  });

  it("returns null for degenerate or non-finite dimensions", () => {
    expect(mapViewfinderTapToPointOfInterest(10, 10, 0, 400, 400, 400)).toBeNull();
    expect(mapViewfinderTapToPointOfInterest(10, 10, 400, -5, 400, 400)).toBeNull();
    expect(mapViewfinderTapToPointOfInterest(10, 10, 400, 400, 0, 400)).toBeNull();
    expect(mapViewfinderTapToPointOfInterest(10, 10, 400, 400, 400, Number.NaN)).toBeNull();
    expect(mapViewfinderTapToPointOfInterest(Number.NaN, 10, 400, 400, 400, 400)).toBeNull();
  });
});

describe("captureStillOrPreview", () => {
  function mock2d() {
    const drawImage = vi.fn();
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
      drawImage,
    } as unknown as CanvasRenderingContext2D);
    return drawImage;
  }

  it("uses takePhoto blob decoded image scaled down to SOURCE_MAX_EDGE when supported", async () => {
    const drawImage = mock2d();
    const blob = new Blob(["jpeg"], { type: "image/jpeg" });
    const takePhoto = vi.fn(async () => blob);
    const createImageCapture = vi.fn(() => ({ takePhoto }));
    const loadImage = vi.fn(async () => ({
      naturalWidth: 4000,
      naturalHeight: 3000,
      width: 4000,
      height: 3000,
    })) as unknown as (b: Blob) => Promise<HTMLImageElement>;
    const drawVideoFrame = vi.fn(() => document.createElement("canvas"));
    const track = fakeTrack({});

    const canvas = await captureStillOrPreview(track, fakeVideo(1280, 720), {
      createImageCapture,
      loadImage,
      drawVideoFrame,
    });

    expect(takePhoto).toHaveBeenCalledTimes(1);
    expect(loadImage).toHaveBeenCalledWith(blob);
    expect(canvas.width).toBe(DEFAULT_SOURCE_MAX_EDGE);
    expect(canvas.height).toBe(1800);
    expect(drawImage).toHaveBeenCalledWith(expect.anything(), 0, 0, 2400, 1800);
    expect(drawVideoFrame).not.toHaveBeenCalled();
  });

  it("uses globalThis.ImageCapture constructor when defined and does not upscale small stills", async () => {
    mock2d();
    const blob = new Blob(["jpeg"], { type: "image/jpeg" });
    const takePhoto = vi.fn(async () => blob);
    const Ctor = vi.fn(function (this: { takePhoto: typeof takePhoto }) {
      this.takePhoto = takePhoto;
    });
    vi.stubGlobal("ImageCapture", Ctor);
    const loadImage = vi.fn(async () => ({
      naturalWidth: 800,
      naturalHeight: 600,
      width: 800,
      height: 600,
    })) as unknown as (b: Blob) => Promise<HTMLImageElement>;

    const track = fakeTrack({});
    const canvas = await captureStillOrPreview(track, fakeVideo(), { loadImage });
    expect(Ctor).toHaveBeenCalledWith(track);
    expect(canvas.width).toBe(800);
    expect(canvas.height).toBe(600);
  });

  it("falls back to preview frame canvas when globalThis.ImageCapture is undefined", async () => {
    mock2d();
    vi.stubGlobal("ImageCapture", undefined);
    const video = fakeVideo(1920, 1080);
    const canvas = await captureStillOrPreview(fakeTrack({}), video);
    expect(canvas.width).toBe(1920);
    expect(canvas.height).toBe(1080);
  });

  it("falls back to preview frame when takePhoto rejects, decode fails or ctor throws", async () => {
    mock2d();
    const drawVideoFrame = vi.fn(() => {
      const c = document.createElement("canvas");
      c.width = 640;
      c.height = 480;
      return c;
    });

    const rejectCapture = { createImageCapture: () => ({ takePhoto: vi.fn(() => Promise.reject(new Error("busy"))) }) };
    const r1 = await captureStillOrPreview(fakeTrack({}), fakeVideo(), { ...rejectCapture, drawVideoFrame });
    expect(r1.width).toBe(640);
    expect(r1.height).toBe(480);

    const decodeFail = {
      createImageCapture: () => ({ takePhoto: async () => new Blob(["x"]) }),
      loadImage: async () => {
        throw new Error("bad decode");
      },
    };
    const r2 = await captureStillOrPreview(fakeTrack({}), fakeVideo(), { ...decodeFail, drawVideoFrame });
    expect(r2.width).toBe(640);

    const ctorThrow = {
      createImageCapture: () => {
        throw new Error("ctor fail");
      },
    };
    const r3 = await captureStillOrPreview(fakeTrack({}), fakeVideo(), { ...ctorThrow, drawVideoFrame });
    expect(r3.width).toBe(640);

    expect(drawVideoFrame).toHaveBeenCalledTimes(3);
  });

  it("falls back to preview frame when ImageCapture lacks takePhoto, track is null, or still 2d ctx is null", async () => {
    const drawVideoFrame = vi.fn(() => document.createElement("canvas"));
    const noTakePhoto = await captureStillOrPreview(fakeTrack({}), fakeVideo(), {
      createImageCapture: () => ({}) as unknown as { takePhoto: () => Promise<Blob> },
      drawVideoFrame,
    });
    expect(noTakePhoto).toBeDefined();

    const nullTrack = await captureStillOrPreview(null, fakeVideo(), { drawVideoFrame });
    expect(nullTrack).toBeDefined();
    expect(drawVideoFrame).toHaveBeenCalledTimes(2);

    // getContext returns null everywhere -> drawVideoFrameToCanvas also tolerates null ctx and returns canvas.
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    const r = await captureStillOrPreview(fakeTrack({}), fakeVideo(4000, 2000), {
      createImageCapture: () => ({ takePhoto: async () => new Blob(["x"]) }),
      loadImage: async () =>
        ({ naturalWidth: 4000, naturalHeight: 2000, width: 4000, height: 2000 }) as HTMLImageElement,
    });
    expect(r.width).toBe(2400);
    expect(r.height).toBe(1200);
  });
});
