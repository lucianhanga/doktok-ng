import { loadImageFromFile } from "./documentScan";

/** Device manual focus-distance capability range in device-specific units. */
export interface FocusDistanceRange {
  min: number;
  max: number;
  step: number;
}

/** Structural summary of camera focus capabilities reported by a MediaStreamTrack. */
export interface FocusCapabilitiesSummary {
  supportsContinuousAf: boolean;
  supportsSingleShot: boolean;
  supportsManualFocus: boolean;
  supportsPointsOfInterest: boolean;
  distanceRange: FocusDistanceRange | null;
  rawFocusModes: string[];
}

/** Structural focus constraint set passed to track.applyConstraints. */
export interface FocusConstraintInput {
  focusMode?: string;
  focusDistance?: number;
  pointsOfInterest?: { x: number; y: number }[];
}

/** Normalized integer bounds for the manual focus-distance range slider. */
export const SLIDER_MIN = 0;
export const SLIDER_MAX = 1000;

/** Default long-edge pixel cap for scan source canvases (matches PhoneScanner SOURCE_MAX_EDGE). */
export const DEFAULT_SOURCE_MAX_EDGE = 2400;

interface FocusCapabilitiesLike {
  focusMode?: unknown;
  focusDistance?: unknown;
  pointsOfInterest?: unknown;
}

interface ImageCaptureLike {
  takePhoto: () => Promise<Blob>;
}

/** Dependencies injectable for deterministic tests of captureStillOrPreview. */
export interface CaptureDeps {
  /** Maximum long-edge dimension in pixels of the returned canvas (default 2400). */
  maxLongEdge?: number;
  /** Factory creating an ImageCapture-like instance; defaults to globalThis.ImageCapture. */
  createImageCapture?: (track: MediaStreamTrack) => ImageCaptureLike | null;
  /** Decodes a photo Blob to an image; defaults to loadImageFromFile (which revokes its URL). */
  loadImage?: (blob: Blob) => Promise<HTMLImageElement>;
  /** Fallback renderer drawing a live video frame; defaults to drawVideoFrameToCanvas. */
  drawVideoFrame?: (video: HTMLVideoElement) => HTMLCanvasElement;
}

function isFiniteNumber(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

function hasPointsOfInterestSupport(raw: unknown): boolean {
  if (raw === true) return true;
  if (Array.isArray(raw)) return raw.length > 0;
  if (typeof raw === "object" && raw !== null) return Object.keys(raw).length > 0;
  return false;
}

/**
 * Reads focus capabilities from a camera track safely. Never throws on missing/throwing
 * getCapabilities or malformed capability shapes. Manual focus and distanceRange require
 * "manual" in focusMode and finite min/max (max > min) plus positive finite step.
 */
export function readFocusCapabilities(
  track: MediaStreamTrack | null | undefined,
): FocusCapabilitiesSummary {
  const summary: FocusCapabilitiesSummary = {
    supportsContinuousAf: false,
    supportsSingleShot: false,
    supportsManualFocus: false,
    supportsPointsOfInterest: false,
    distanceRange: null,
    rawFocusModes: [],
  };
  if (!track) return summary;

  let caps: FocusCapabilitiesLike | null = null;
  try {
    const getter = (track as unknown as { getCapabilities?: () => unknown }).getCapabilities;
    if (typeof getter !== "function") return summary;
    const raw = getter.call(track);
    if (!raw || typeof raw !== "object") return summary;
    caps = raw as FocusCapabilitiesLike;
  } catch {
    return summary;
  }

  const modes = Array.isArray(caps.focusMode)
    ? caps.focusMode.filter((m): m is string => typeof m === "string")
    : [];
  summary.rawFocusModes = modes;
  summary.supportsContinuousAf = modes.includes("continuous");
  summary.supportsSingleShot = modes.includes("single-shot");
  summary.supportsPointsOfInterest = hasPointsOfInterestSupport(caps.pointsOfInterest);

  const fd = caps.focusDistance;
  if (modes.includes("manual") && fd && typeof fd === "object") {
    const { min, max, step } = fd as { min?: unknown; max?: unknown; step?: unknown };
    if (isFiniteNumber(min) && isFiniteNumber(max) && max > min && isFiniteNumber(step) && step > 0) {
      summary.distanceRange = { min, max, step };
    }
  }
  summary.supportsManualFocus = summary.distanceRange !== null;
  return summary;
}

/**
 * Applies a focus constraint set directly on the running video track.
 * Resolves to true on success and false on unsupported tracks, sync throws or rejections.
 */
export async function applyFocusConstraint(
  track: MediaStreamTrack | null | undefined,
  constraint: FocusConstraintInput,
): Promise<boolean> {
  if (!track) return false;
  const t = track as unknown as { applyConstraints?: (c: unknown) => Promise<void> };
  if (typeof t.applyConstraints !== "function") return false;
  try {
    await t.applyConstraints.call(track, constraint);
    return true;
  } catch {
    return false;
  }
}

function decimalPlaces(n: number): number {
  if (!Number.isFinite(n)) return 0;
  const s = n.toString();
  const expIdx = s.indexOf("e-");
  if (expIdx !== -1) {
    const exp = Number(s.slice(expIdx + 2));
    return Math.min(6, Number.isFinite(exp) && exp > 0 ? exp : 0);
  }
  const dot = s.indexOf(".");
  return dot === -1 ? 0 : Math.min(6, s.length - dot - 1);
}

/**
 * Maps a normalized integer slider position in [SLIDER_MIN, SLIDER_MAX] (0..1000) onto the
 * device focus-distance range, snapped to min + k * step with step-precision rounding and
 * clamped to [min, max]. Bind an <input type="range" min={0} max={1000}> straight to this.
 */
export function sliderToDistance(pos: number, range: FocusDistanceRange): number {
  if (!isFiniteNumber(range.step) || range.step <= 0 || range.max <= range.min) return range.min;
  const safePos = isFiniteNumber(pos) ? pos : SLIDER_MIN;
  const clampedPos = Math.min(SLIDER_MAX, Math.max(SLIDER_MIN, safePos));
  const span = range.max - range.min;
  const target = range.min + ((clampedPos - SLIDER_MIN) / (SLIDER_MAX - SLIDER_MIN)) * span;
  const k = Math.round((target - range.min) / range.step);
  const raw = range.min + k * range.step;
  const precision = Math.min(6, Math.max(decimalPlaces(range.step), decimalPlaces(range.min)));
  const rounded = Number(raw.toFixed(precision));
  return Math.min(range.max, Math.max(range.min, rounded));
}

/**
 * Inverse of sliderToDistance: maps a device focus-distance value to an integer slider
 * position in [SLIDER_MIN, SLIDER_MAX], clamping values outside [min, max].
 */
export function distanceToSlider(value: number, range: FocusDistanceRange): number {
  if (!isFiniteNumber(range.step) || range.step <= 0 || range.max <= range.min) return SLIDER_MIN;
  const safeValue = isFiniteNumber(value) ? value : range.min;
  const t = Math.min(1, Math.max(0, (safeValue - range.min) / (range.max - range.min)));
  return Math.round(SLIDER_MIN + t * (SLIDER_MAX - SLIDER_MIN));
}

/**
 * Converts a tap in viewfinder container coordinates into normalized [0, 1] point-of-interest
 * coordinates using object-fit: contain math. Returns null for degenerate dimensions or taps
 * landing in letterbox/pillarbox bars outside the visible video rectangle.
 */
export function mapViewfinderTapToPointOfInterest(
  tapX: number,
  tapY: number,
  boxWidth: number,
  boxHeight: number,
  videoWidth: number,
  videoHeight: number,
): { x: number; y: number } | null {
  if (
    !isFiniteNumber(tapX) ||
    !isFiniteNumber(tapY) ||
    !isFiniteNumber(boxWidth) ||
    !isFiniteNumber(boxHeight) ||
    !isFiniteNumber(videoWidth) ||
    !isFiniteNumber(videoHeight) ||
    boxWidth <= 0 ||
    boxHeight <= 0 ||
    videoWidth <= 0 ||
    videoHeight <= 0
  ) {
    return null;
  }
  const scale = Math.min(boxWidth / videoWidth, boxHeight / videoHeight);
  const dispW = videoWidth * scale;
  const dispH = videoHeight * scale;
  const offX = (boxWidth - dispW) / 2;
  const offY = (boxHeight - dispH) / 2;
  if (tapX < offX || tapX > offX + dispW || tapY < offY || tapY > offY + dispH) {
    return null;
  }
  return {
    x: Math.min(1, Math.max(0, (tapX - offX) / dispW)),
    y: Math.min(1, Math.max(0, (tapY - offY) / dispH)),
  };
}

/**
 * Draws the current video frame onto a new offscreen canvas capped at maxLongEdge, matching
 * PhoneScanner's videoToSourceCanvas sizing rule without importing PhoneScanner.
 */
export function drawVideoFrameToCanvas(
  video: HTMLVideoElement,
  maxLongEdge: number = DEFAULT_SOURCE_MAX_EDGE,
): HTMLCanvasElement {
  const w = video.videoWidth || video.width || 1280;
  const h = video.videoHeight || video.height || 960;
  const scale = Math.min(1, maxLongEdge / Math.max(w, h, 1));
  const c = document.createElement("canvas");
  c.width = Math.max(1, Math.round(w * scale));
  c.height = Math.max(1, Math.round(h * scale));
  const ctx = c.getContext("2d");
  if (ctx) ctx.drawImage(video, 0, 0, c.width, c.height);
  return c;
}

function defaultCreateImageCapture(track: MediaStreamTrack): ImageCaptureLike | null {
  const Ctor = (globalThis as {
    ImageCapture?: new (t: MediaStreamTrack) => unknown;
  }).ImageCapture;
  if (typeof Ctor !== "function") return null;
  try {
    const instance = new Ctor(track);
    if (!instance || typeof (instance as { takePhoto?: unknown }).takePhoto !== "function") {
      return null;
    }
    const capture = instance as { takePhoto: () => Promise<Blob> };
    return { takePhoto: () => capture.takePhoto.call(instance) };
  } catch {
    return null;
  }
}

/**
 * Captures a full-resolution still via ImageCapture.takePhoto scaled to maxLongEdge (default
 * SOURCE_MAX_EDGE 2400), or seamlessly falls back to the live video preview frame canvas when
 * ImageCapture is missing, construction/takePhoto/decoding fails, or 2D drawing is unavailable.
 */
export async function captureStillOrPreview(
  track: MediaStreamTrack | null | undefined,
  video: HTMLVideoElement,
  deps: CaptureDeps = {},
): Promise<HTMLCanvasElement> {
  const maxLongEdge =
    deps.maxLongEdge && Number.isFinite(deps.maxLongEdge) && deps.maxLongEdge > 0
      ? deps.maxLongEdge
      : DEFAULT_SOURCE_MAX_EDGE;
  const drawFallback = (): HTMLCanvasElement =>
    deps.drawVideoFrame ? deps.drawVideoFrame(video) : drawVideoFrameToCanvas(video, maxLongEdge);

  if (!track) return drawFallback();

  let capturer: ImageCaptureLike | null = null;
  try {
    capturer = deps.createImageCapture
      ? deps.createImageCapture(track)
      : defaultCreateImageCapture(track);
  } catch {
    capturer = null;
  }
  if (!capturer || typeof capturer.takePhoto !== "function") return drawFallback();

  try {
    const blob = await capturer.takePhoto();
    const load = deps.loadImage ?? ((b: Blob) => loadImageFromFile(b as File));
    const img = await load(blob);
    const w = img.naturalWidth || img.width;
    const h = img.naturalHeight || img.height;
    const scale = Math.min(1, maxLongEdge / Math.max(w, h, 1));
    const c = document.createElement("canvas");
    c.width = Math.max(1, Math.round(w * scale));
    c.height = Math.max(1, Math.round(h * scale));
    const ctx = c.getContext("2d");
    if (!ctx) return drawFallback();
    ctx.drawImage(img, 0, 0, c.width, c.height);
    return c;
  } catch {
    return drawFallback();
  }
}
