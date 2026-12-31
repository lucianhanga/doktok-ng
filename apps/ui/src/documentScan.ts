// Document boundary detection, perspective crop ("scanning mode"), scan filters and rotation
// for the phone multi-page scanner (#1047). Uses OpenCV WASM lazily via a self-hosted script
// (no CDN dependency, loaded only when the scanner is opened). Every OpenCV Mat allocated is
// registered and deleted in finally so multi-page scanning never leaks WASM heap.

import opencvScriptUrl from "@techstark/opencv-js/dist/opencv.js?url";

export type Point = { x: number; y: number };

export interface Corners {
  topLeft: Point;
  topRight: Point;
  bottomLeft: Point;
  bottomRight: Point;
}

export type ScanFilter = "original" | "enhanced" | "bw";

interface CvMat {
  rows: number;
  data32S?: Int32Array;
  data?: Uint8Array;
  delete: () => void;
}

interface CvContourVector {
  size: () => number;
  get: (i: number) => CvMat;
  delete: () => void;
}

interface CvScalarLike {
  x: number;
  y: number;
  width: number;
  height: number;
}

export type CvFactory = {
  imread: (src: HTMLCanvasElement | HTMLImageElement) => CvMat;
  imshow: (dst: HTMLCanvasElement, mat: CvMat) => void;
  cvtColor: (src: CvMat, dst: CvMat, code: number) => void;
  GaussianBlur: (src: CvMat, dst: CvMat, ksize: { width: number; height: number }, sx: number, sy: number, border: number) => void;
  Canny: (src: CvMat, dst: CvMat, t1: number, t2: number) => void;
  threshold: (src: CvMat, dst: CvMat, t: number, max: number, type: number) => number;
  getStructuringElement: (shape: number, size: { width: number; height: number }) => CvMat;
  morphologyEx: (src: CvMat, dst: CvMat, op: number, kernel: CvMat) => void;
  findContours: (src: CvMat, contours: CvContourVector, hier: CvMat, mode: number, method: number) => void;
  approxPolyDP: (src: CvMat, dst: CvMat, eps: number, closed: boolean) => void;
  isContourConvex: (contour: CvMat) => boolean;
  contourArea: (contour: CvMat) => number;
  arcLength: (contour: CvMat, closed: boolean) => number;
  minAreaRect: (contour: CvMat) => { center: CvScalarLike; size: { width: number; height: number }; angle: number };
  getPerspectiveTransform: (src: CvMat, dst: CvMat) => CvMat;
  warpPerspective: (src: CvMat, dst: CvMat, M: CvMat, size: { width: number; height: number }, flags: number, borderMode: number, borderVal: { r: number; g: number; b: number; a: number } | unknown) => void;
  matFromArray: (rows: number, cols: number, type: number, data: number[]) => CvMat;
  Size: new (w: number, h: number) => { width: number; height: number };
  Scalar: new (r: number, g?: number, b?: number, a?: number) => unknown;
  Mat: new () => CvMat;
  MatVector: new () => CvContourVector;
  COLOR_RGBA2GRAY: number;
  MORPH_RECT: number;
  MORPH_CLOSE: number;
  BORDER_DEFAULT: number;
  THRESH_BINARY: number;
  THRESH_OTSU: number;
  RETR_EXTERNAL: number;
  CHAIN_APPROX_SIMPLE: number;
  CV_32FC2: number;
  INTER_LINEAR: number;
  BORDER_CONSTANT: number;
};

let cvPromise: Promise<CvFactory> | null = null;

/** Lazily load self-hosted OpenCV WASM script once and resolve the ready cv module. */
export function loadOpenCv(): Promise<CvFactory> {
  if (cvPromise) return cvPromise;
  cvPromise = new Promise<CvFactory>((resolve, reject) => {
    const win = window as unknown as {
      cv?: Promise<CvFactory> | CvFactory & { Mat?: unknown; onRuntimeInitialized?: () => void };
    };
    function afterScript() {
      const raw = win.cv;
      if (!raw) {
        reject(new Error("OpenCV script loaded but window.cv missing"));
        return;
      }
      if (typeof (raw as Promise<CvFactory>).then === "function") {
        (raw as Promise<CvFactory>).then(resolve, reject);
        return;
      }
      const obj = raw as CvFactory & { Mat?: unknown; onRuntimeInitialized?: () => void };
      if (obj.Mat) {
        resolve(obj);
      } else {
        obj.onRuntimeInitialized = () => resolve(obj);
      }
    }

    const existing = document.querySelector<HTMLScriptElement>("script[data-doktok-opencv]");
    if (existing) {
      if (win.cv) afterScript();
      else {
        existing.addEventListener("load", afterScript, { once: true });
        existing.addEventListener("error", () => reject(new Error("OpenCV failed to load")), { once: true });
      }
      return;
    }
    const s = document.createElement("script");
    s.src = opencvScriptUrl;
    s.async = true;
    s.dataset.doktokOpencv = "1";
    s.onload = afterScript;
    s.onerror = () => {
      cvPromise = null;
      reject(new Error("Could not load OpenCV scan engine"));
    };
    document.head.appendChild(s);
  });
  return cvPromise;
}

function hypot(ax: number, ay: number, bx: number, by: number): number {
  return Math.hypot(bx - ax, by - ay);
}

/** Order any 4 quad points into TL, TR, BR, BL robustly for rotated/skewed pages. */
export function orderCorners(points: Point[]): Corners {
  if (points.length !== 4) throw new Error("orderCorners expects exactly 4 points");
  const cx = points.reduce((s, p) => s + p.x, 0) / 4;
  const cy = points.reduce((s, p) => s + p.y, 0) / 4;
  // Sort by polar angle around centroid (screen coords: increasing angle is clockwise).
  const sorted = [...points].sort((a, b) => Math.atan2(a.y - cy, a.x - cx) - Math.atan2(b.y - cy, b.x - cx));
  // Rotate so TL (minimum x + y sum, tie-break smaller y) comes first.
  let startIdx = 0;
  let bestVal = Infinity;
  sorted.forEach((p, i) => {
    const v = p.x + p.y + Math.abs(p.y - p.x) * 0.001;
    if (v < bestVal) {
      bestVal = v;
      startIdx = i;
    }
  });
  const rot = [0, 1, 2, 3].map((k) => sorted[(startIdx + k) % 4]);
  // Ensure TL -> TR -> BR -> BL order (signed area cross product in screen coords is positive for clockwise).
  const cross = (rot[1].x - rot[0].x) * (rot[2].y - rot[1].y) - (rot[1].y - rot[0].y) * (rot[2].x - rot[1].x);
  const ordered = cross > 0 ? rot : [rot[0], rot[3], rot[2], rot[1]];
  return {
    topLeft: ordered[0],
    topRight: ordered[1],
    bottomLeft: ordered[3],
    bottomRight: ordered[2],
  };
}

function matPoints(m: CvMat): Point[] {
  const data = m.data32S;
  if (!data) return [];
  const out: Point[] = [];
  for (let i = 0; i + 1 < data.length; i += 2) out.push({ x: data[i], y: data[i + 1] });
  return out;
}

function defaultCorners(w: number, h: number, inset = 0.04): Corners {
  const dx = w * inset;
  const dy = h * inset;
  return {
    topLeft: { x: dx, y: dy },
    topRight: { x: w - dx, y: dy },
    bottomLeft: { x: dx, y: h - dy },
    bottomRight: { x: w - dx, y: h - dy },
  };
}

export { defaultCorners };

function shoelaceArea(pts: Point[]): number {
  let sum = 0;
  for (let i = 0; i < pts.length; i++) {
    const a = pts[i];
    const b = pts[(i + 1) % pts.length];
    sum += a.x * b.y - b.x * a.y;
  }
  return Math.abs(sum) / 2;
}

/** Validate a candidate quad: non-sliver convex shape with sane corners and enough frame coverage. */
export function isReasonableQuad(
  points: Point[],
  frameWidth: number,
  frameHeight: number,
  minAreaFrac = 0.1,
): boolean {
  if (points.length !== 4) return false;
  const area = shoelaceArea(points);
  if (area < minAreaFrac * frameWidth * frameHeight) return false;
  const minEdge = Math.min(frameWidth, frameHeight) * 0.12;
  let posCount = 0;
  let negCount = 0;
  for (let i = 0; i < 4; i++) {
    const prev = points[(i + 3) % 4];
    const cur = points[i];
    const next = points[(i + 1) % 4];
    const ax = cur.x - prev.x;
    const ay = cur.y - prev.y;
    const bx = next.x - cur.x;
    const by = next.y - cur.y;
    if (hypot(0, 0, ax, ay) < minEdge) return false;
    const cross = ax * by - ay * bx;
    if (cross > 0) posCount++;
    else if (cross < 0) negCount++;
    const la = Math.hypot(ax, ay);
    const lb = Math.hypot(bx, by);
    const cosAngle = -(ax * bx + ay * by) / Math.max(1, la * lb);
    // Reject corners sharper than 22 deg or flatter than 158 deg.
    if (Math.abs(cosAngle) > 0.927) return false;
  }
  return posCount === 0 || negCount === 0;
}

export function lerpCorners(prev: Corners, next: Corners, alpha: number): Corners {
  const mix = (a: Point, b: Point): Point => ({
    x: a.x + (b.x - a.x) * alpha,
    y: a.y + (b.y - a.y) * alpha,
  });
  return {
    topLeft: mix(prev.topLeft, next.topLeft),
    topRight: mix(prev.topRight, next.topRight),
    bottomLeft: mix(prev.bottomLeft, next.bottomLeft),
    bottomRight: mix(prev.bottomRight, next.bottomRight),
  };
}

/** Mean corner drift normalized by quad diagonal (0 = identical). */
export function cornerDriftRatio(a: Corners, b: Corners): number {
  const pairs: [Point, Point][] = [
    [a.topLeft, b.topLeft],
    [a.topRight, b.topRight],
    [a.bottomLeft, b.bottomLeft],
    [a.bottomRight, b.bottomRight],
  ];
  const meanDist = pairs.reduce((s, [p, q]) => s + hypot(p.x, p.y, q.x, q.y), 0) / 4;
  const diag = Math.hypot(
    Math.max(a.topRight.x, b.topRight.x) - Math.min(a.topLeft.x, b.topLeft.x),
    Math.max(a.bottomLeft.y, b.bottomLeft.y) - Math.min(a.topRight.y, b.topRight.y),
  );
  return meanDist / Math.max(1, diag);
}

export function scaleCorners(c: Corners, sx: number, sy: number): Corners {
  const s = (p: Point): Point => ({ x: p.x * sx, y: p.y * sy });
  return {
    topLeft: s(c.topLeft),
    topRight: s(c.topRight),
    bottomLeft: s(c.bottomLeft),
    bottomRight: s(c.bottomRight),
  };
}

/**
 * Pure auto-capture stability state machine: corners must remain still (normalized drift <= 3.5%)
 * for `holdMs` outside the post-shot cooldown window before `capture` fires.
 */
export function nextStability(
  rawCorners: Corners | null,
  prevRaw: Corners | null,
  prevStableSince: number | null,
  nowMs: number,
  cooldownUntilMs: number,
  holdMs = 900,
): { stableSince: number | null; progress: number; capture: boolean } {
  const drift = rawCorners && prevRaw ? cornerDriftRatio(prevRaw, rawCorners) : 0;
  if (!rawCorners) return { stableSince: null, progress: 0, capture: false };
  if (!prevRaw || drift > 0.035) {
    return { stableSince: nowMs, progress: nowMs >= cooldownUntilMs ? 0.05 : 0, capture: false };
  }
  const since = prevStableSince ?? nowMs;
  if (nowMs < cooldownUntilMs) {
    return { stableSince: since, progress: 0, capture: false };
  }
  const progress = Math.min(1, Math.max(0.05, (nowMs - since) / holdMs));
  return { stableSince: since, progress, capture: progress >= 1 };
}

/** Laplacian variance floor for sharp-enough text on 0–255 luminance at ~200px interior ROI. */
export const SHARPNESS_MIN_SCORE = 100;

/** Blur-hint threshold for review-screen warning (>= SHARPNESS_MIN_SCORE, below sharp floor margin). */
export const SHARPNESS_BLUR_THRESHOLD = 120;

/** Maximum relative peak-to-peak sharpness spread over the trailing window for convergence. */
export const SHARPNESS_REL_TOL = 0.08;

/** Minimum trailing window duration in milliseconds for sharpness convergence. */
export const SHARPNESS_WINDOW_MS = 500;

/** Maximum settle window in milliseconds after corners become stable before disarming auto-focus. */
export const SETTLE_WINDOW_MS = 3000;

export interface FocusSharpnessSample {
  v: number;
  t: number;
}

export interface FocusSharpnessState {
  samples: FocusSharpnessSample[];
  converged: boolean;
  progress: number;
  cornerStableSinceMs: number | null;
  settleTimedOut: boolean;
}

/**
 * Measures text-edge sharpness as 3x3 Laplacian variance of grayscale luminance inside an
 * interior quad ROI (vertices shrunk 18% toward the quad centroid so borders/shadows do not
 * dominate), rendered to a small offscreen canvas capped at maxSide (default 200 px, longest
 * side within the 160-240 px budget for page-sized ROIs). Uses pure typed-array scalar loops
 * and allocates ZERO OpenCV Mats. Accepts a still canvas/image or live video (using videoWidth/
 * videoHeight). Returns null when dimensions are degenerate, the 2D context is unavailable,
 * or drawImage/getImageData throws (e.g. jsdom or tainted canvas).
 */
export function measurePageSharpness(
  source: HTMLCanvasElement | HTMLImageElement | HTMLVideoElement,
  corners: Corners,
  maxSide = 200,
): number | null {
  const srcW =
    ("videoWidth" in source ? source.videoWidth : 0) ||
    ("naturalWidth" in source ? source.naturalWidth : 0) ||
    source.width ||
    0;
  const srcH =
    ("videoHeight" in source ? source.videoHeight : 0) ||
    ("naturalHeight" in source ? source.naturalHeight : 0) ||
    source.height ||
    0;
  if (srcW < 8 || srcH < 8) return null;

  const vertices: Point[] = [
    corners.topLeft,
    corners.topRight,
    corners.bottomLeft,
    corners.bottomRight,
  ];
  if (vertices.some((p) => !Number.isFinite(p.x) || !Number.isFinite(p.y))) return null;
  const cx = vertices.reduce((sum, p) => sum + p.x, 0) / 4;
  const cy = vertices.reduce((sum, p) => sum + p.y, 0) / 4;
  const inner = vertices.map((p) => ({ x: cx + 0.82 * (p.x - cx), y: cy + 0.82 * (p.y - cy) }));

  const minX = Math.max(0, Math.floor(Math.min(...inner.map((p) => p.x))));
  const maxX = Math.min(srcW, Math.ceil(Math.max(...inner.map((p) => p.x))));
  const minY = Math.max(0, Math.floor(Math.min(...inner.map((p) => p.y))));
  const maxY = Math.min(srcH, Math.ceil(Math.max(...inner.map((p) => p.y))));
  const sw = maxX - minX;
  const sh = maxY - minY;
  if (sw < 8 || sh < 8) return null;

  const cap = Number.isFinite(maxSide) && maxSide > 0 ? maxSide : 200;
  const s = Math.min(1, cap / Math.max(sw, sh));
  const dw = Math.max(1, Math.round(sw * s));
  const dh = Math.max(1, Math.round(sh * s));

  const canvas = document.createElement("canvas");
  canvas.width = dw;
  canvas.height = dh;
  let ctx: CanvasRenderingContext2D | null = null;
  try {
    ctx = canvas.getContext("2d");
  } catch {
    return null;
  }
  if (!ctx) return null;

  let pixels: Uint8ClampedArray;
  try {
    ctx.drawImage(source, minX, minY, sw, sh, 0, 0, dw, dh);
    const imageData = ctx.getImageData(0, 0, dw, dh);
    if (!imageData || !imageData.data) return null;
    pixels = imageData.data;
  } catch {
    return null;
  }

  const lum = new Float64Array(dw * dh);
  for (let i = 0, p = 0; p < lum.length && i + 3 < pixels.length; i += 4, p++) {
    lum[p] = 0.299 * pixels[i] + 0.587 * pixels[i + 1] + 0.114 * pixels[i + 2];
  }

  let sum = 0;
  let sumSq = 0;
  let count = 0;
  for (let y = 1; y < dh - 1; y++) {
    const row = y * dw;
    for (let x = 1; x < dw - 1; x++) {
      const i = row + x;
      const lap = 4 * lum[i] - lum[i - 1] - lum[i + 1] - lum[i - dw] - lum[i + dw];
      sum += lap;
      sumSq += lap * lap;
      count++;
    }
  }
  if (count === 0) return 0;
  const mean = sum / count;
  return Math.max(0, sumSq / count - mean * mean);
}

/**
 * Pure focus sharpness convergence state machine (no DOM/canvas inputs).
 * - sample === null (measurement unavailable) fails open as converged.
 * - cornerStableSinceMs === null (or changed anchor) resets the trailing sample window.
 * - Converges only when sample >= SHARPNESS_MIN_SCORE, the trailing window spans >=
 *   SHARPNESS_WINDOW_MS (bounded to the last 6 samples within 2x window span) and relative
 *   peak-to-peak spread <= SHARPNESS_REL_TOL.
 * - At/after SETTLE_WINDOW_MS past corner stability without convergence, latches disarmed
 *   (settleTimedOut) and never converges until a genuinely converged window forms or
 *   corner stability resets.
 */
export function nextFocusSharpness(
  prev: FocusSharpnessState | null,
  sample: number | null,
  nowMs: number,
  cornerStableSinceMs: number | null,
): FocusSharpnessState {
  if (sample === null || !Number.isFinite(sample)) {
    return {
      samples: [],
      converged: true,
      progress: 1,
      cornerStableSinceMs,
      settleTimedOut: false,
    };
  }
  if (cornerStableSinceMs === null) {
    return {
      samples: [],
      converged: false,
      progress: 0,
      cornerStableSinceMs: null,
      settleTimedOut: false,
    };
  }

  const sameAnchor = prev !== null && prev.cornerStableSinceMs === cornerStableSinceMs;
  const prevSamples = sameAnchor ? prev.samples : [];
  const cutoff = nowMs - SHARPNESS_WINDOW_MS * 2;
  const samples = [...prevSamples.filter((s) => s.t >= cutoff), { v: sample, t: nowMs }].slice(-6);

  const oldest = samples[0];
  const spanMs = nowMs - oldest.t;
  let minV = sample;
  let maxV = sample;
  for (const s of samples) {
    if (s.v < minV) minV = s.v;
    if (s.v > maxV) maxV = s.v;
  }
  const relSpread = (maxV - minV) / Math.max(maxV, 1);
  const genuinelyConverged =
    sample >= SHARPNESS_MIN_SCORE &&
    spanMs >= SHARPNESS_WINDOW_MS &&
    relSpread <= SHARPNESS_REL_TOL;

  const timedOutNow = nowMs - cornerStableSinceMs >= SETTLE_WINDOW_MS;
  const wasDisarmed = sameAnchor && prev.settleTimedOut;
  const converged = genuinelyConverged;
  const settleTimedOut = genuinelyConverged ? false : wasDisarmed || timedOutNow;

  const sharpnessRatio = Math.min(1, Math.max(0, sample / SHARPNESS_MIN_SCORE));
  const timeFactor = Math.min(1, Math.max(0, spanMs / SHARPNESS_WINDOW_MS));
  const progress = converged ? 1 : Math.min(sharpnessRatio, timeFactor);

  return { samples, converged, progress, cornerStableSinceMs, settleTimedOut };
}

function minAreaRectPoints(rect: { center: CvScalarLike; size: { width: number; height: number }; angle: number }): Point[] {
  const { center, size } = rect;
  const w = size.width / 2;
  const h = size.height / 2;
  const rad = (rect.angle * Math.PI) / 180;
  const cos = Math.cos(rad);
  const sin = Math.sin(rad);
  // OpenCV RotatedRect angle rotates width axis relative to horizontal.
  const dx1 = w * cos;
  const dy1 = w * sin;
  const dx2 = -h * sin;
  const dy2 = h * cos;
  return [
    { x: center.x - dx1 - dx2, y: center.y - dy1 - dy2 },
    { x: center.x + dx1 - dx2, y: center.y + dy1 - dy2 },
    { x: center.x + dx1 + dx2, y: center.y + dy1 + dy2 },
    { x: center.x - dx1 + dx2, y: center.y - dy1 + dy2 },
  ];
}

function medianLuminance(mat: CvMat): number {
  const data = mat.data;
  if (!data || data.length === 0) return 128;
  const hist = new Uint32Array(256);
  let total = 0;
  for (let i = 0; i < data.length; i += 3) {
    hist[data[i]]++;
    total++;
  }
  if (total === 0) return 128;
  let acc = 0;
  const half = total / 2;
  for (let v = 0; v < 256; v++) {
    acc += hist[v];
    if (acc >= half) return v;
  }
  return 128;
}

/**
 * Detect the 4 corners of paper in FULL source pixel coordinates (works for video frames too);
 * returns null when no credible quad is found. `maxDim` bounds the internal detection resolution.
 */
export function detectCorners(
  cv: CvFactory,
  source: CanvasImageSource,
  fullWidth: number,
  fullHeight: number,
  maxDim = 720,
): Corners | null {
  if (!fullWidth || !fullHeight) return null;
  const scale = Math.min(1, maxDim / Math.max(fullWidth, fullHeight));
  const dw = Math.max(64, Math.round(fullWidth * scale));
  const dh = Math.max(64, Math.round(fullHeight * scale));

  const small = document.createElement("canvas");
  small.width = dw;
  small.height = dh;
  const sctx = small.getContext("2d");
  if (!sctx) return null;
  sctx.drawImage(source, 0, 0, dw, dh);

  const mats: Array<{ delete: () => void }> = [];
  const track = <M extends { delete: () => void }>(m: M): M => {
    mats.push(m);
    return m;
  };
  try {
    const img = track(cv.imread(small));
    const gray = track(new cv.Mat());
    cv.cvtColor(img, gray, cv.COLOR_RGBA2GRAY);
    // Light 3x3 blur preserves crisp page corners while damping sensor noise.
    const blur = track(new cv.Mat());
    cv.GaussianBlur(gray, blur, new cv.Size(3, 3), 0, 0, cv.BORDER_DEFAULT);

    const med = medianLuminance(blur);
    const tLow = Math.max(20, Math.round(0.66 * med));
    const tHigh = Math.min(240, Math.max(tLow + 35, Math.round(1.33 * med)));

    const edges = track(new cv.Mat());
    cv.Canny(blur, edges, tLow, tHigh);
    const lowEdges = track(new cv.Mat());
    cv.Canny(blur, lowEdges, Math.max(15, Math.round(tLow * 0.55)), Math.max(40, Math.round(tHigh * 0.6)));

    const kernel = track(cv.getStructuringElement(cv.MORPH_RECT, new cv.Size(5, 5)));
    const closedEdges = track(new cv.Mat());
    cv.morphologyEx(edges, closedEdges, cv.MORPH_CLOSE, kernel);
    const closedLow = track(new cv.Mat());
    cv.morphologyEx(lowEdges, closedLow, cv.MORPH_CLOSE, kernel);

    const otsu = track(new cv.Mat());
    cv.threshold(blur, otsu, 0, 255, cv.THRESH_BINARY + cv.THRESH_OTSU);
    const closedOtsu = track(new cv.Mat());
    cv.morphologyEx(otsu, closedOtsu, cv.MORPH_CLOSE, kernel);

    let bestArea = 0.12 * dw * dh;
    let bestPts: Point[] | null = null;

    for (const bin of [closedEdges, closedOtsu, closedLow]) {
      const contours = track(new cv.MatVector());
      const hier = track(new cv.Mat());
      cv.findContours(bin, contours, hier, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE);
      for (let i = 0; i < contours.size(); i++) {
        const c = track(contours.get(i));
        const area = cv.contourArea(c);
        if (area <= bestArea) continue;
        const perim = cv.arcLength(c, true);
        if (perim < 40) continue;

        let candidate: Point[] | null = null;
        for (const epsFactor of [0.018, 0.028, 0.042]) {
          const approx = track(new cv.Mat());
          cv.approxPolyDP(c, approx, epsFactor * perim, true);
          if (approx.rows === 4) {
            if (!cv.isContourConvex || cv.isContourConvex(approx)) {
              const pts = matPoints(approx);
              if (isReasonableQuad(pts, dw, dh)) {
                candidate = pts;
                break;
              }
            }
          }
        }

        // Fallback for rounded/slightly occluded corners: rotated bounding rect of paper-like contour.
        if (!candidate) {
          const rr = cv.minAreaRect(c);
          const rrArea = Math.max(1, rr.size.width * rr.size.height);
          if (area / rrArea >= 0.82) {
            const pts = minAreaRectPoints(rr);
            if (isReasonableQuad(pts, dw, dh)) candidate = pts;
          }
        }

        if (candidate && area > bestArea) {
          bestArea = area;
          bestPts = candidate;
        }
      }
    }

    if (!bestPts || bestPts.length !== 4) return null;
    const corners = orderCorners(bestPts);
    const unscale = (p: Point): Point => ({ x: p.x / scale, y: p.y / scale });
    return {
      topLeft: unscale(corners.topLeft),
      topRight: unscale(corners.topRight),
      bottomLeft: unscale(corners.bottomLeft),
      bottomRight: unscale(corners.bottomRight),
    };
  } finally {
    for (let i = mats.length - 1; i >= 0; i--) {
      try {
        mats[i].delete();
      } catch {
        // ignore double-delete safety
      }
    }
  }
}

/** Geometric output size in pixels from quad edge lengths, capped to maxLongEdge. */
export function computeOutputSize(corners: Corners, maxLongEdge = 1800): { width: number; height: number } {
  const { topLeft: tl, topRight: tr, bottomLeft: bl, bottomRight: br } = corners;
  const rawW = (hypot(tl.x, tl.y, tr.x, tr.y) + hypot(bl.x, bl.y, br.x, br.y)) / 2;
  const rawH = (hypot(tl.x, tl.y, bl.x, bl.y) + hypot(tr.x, tr.y, br.x, br.y)) / 2;
  const maxSide = Math.max(1, rawW, rawH);
  const scale = Math.min(1, maxLongEdge / maxSide);
  return {
    width: Math.max(16, Math.round(rawW * scale)),
    height: Math.max(16, Math.round(rawH * scale)),
  };
}

function applyFilterToCanvas(canvas: HTMLCanvasElement, filter: ScanFilter): void {
  if (filter === "original") return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const w = canvas.width;
  const h = canvas.height;
  const imageData = ctx.getImageData(0, 0, w, h);
  const d = imageData.data;

  if (filter === "bw") {
    // Integral image adaptive threshold (Sauvola-like local mean) -> crisp B&W document scan.
    const lum = new Uint8Array(w * h);
    for (let i = 0, p = 0; i < d.length; i += 4, p++) {
      lum[p] = Math.round(0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2]);
    }
    const stride = w + 1;
    const integral = new Uint32Array(stride * (h + 1));
    for (let y = 0; y < h; y++) {
      let rowSum = 0;
      for (let x = 0; x < w; x++) {
        rowSum += lum[y * w + x];
        integral[(y + 1) * stride + (x + 1)] = integral[y * stride + (x + 1)] + rowSum;
      }
    }
    const radius = Math.max(8, Math.round(Math.max(w, h) / 40));
    for (let y = 0; y < h; y++) {
      const y0 = Math.max(0, y - radius);
      const y1 = Math.min(h, y + radius + 1);
      for (let x = 0; x < w; x++) {
        const x0 = Math.max(0, x - radius);
        const x1 = Math.min(w, x + radius + 1);
        const sum =
          integral[y1 * stride + x1] -
          integral[y0 * stride + x1] -
          integral[y1 * stride + x0] +
          integral[y0 * stride + x0];
        const count = (y1 - y0) * (x1 - x0);
        const mean = sum / count;
        const val = lum[y * w + x];
        const out = val < mean * 0.86 ? 15 : 255;
        const idx = (y * w + x) * 4;
        d[idx] = out;
        d[idx + 1] = out;
        d[idx + 2] = out;
      }
    }
    ctx.putImageData(imageData, 0, 0);
    return;
  }

  // "enhanced": gray-world white balance + gentle contrast stretch (keeps color stamps readable).
  let sumR = 0;
  let sumG = 0;
  let sumB = 0;
  let n = 0;
  const step = Math.max(4, Math.floor((w * h) / 25000) * 4);
  for (let i = 0; i < d.length; i += step) {
    sumR += d[i];
    sumG += d[i + 1];
    sumB += d[i + 2];
    n++;
  }
  const meanR = sumR / n;
  const meanG = sumG / n;
  const meanB = sumB / n;
  const target = (meanR + meanG + meanB) / 3;
  const clampGain = (g: number) => Math.min(1.3, Math.max(0.78, g));
  const gR = clampGain(target / Math.max(1, meanR));
  const gG = clampGain(target / Math.max(1, meanG));
  const gB = clampGain(target / Math.max(1, meanB));
  const lut = new Uint8ClampedArray(256);
  for (let i = 0; i < 256; i++) {
    // Slight S-curve around mid-gray to whiten paper and darken ink:
    const t = i / 255;
    const s = t < 0.5 ? 2 * t * t : 1 - 2 * (1 - t) * (1 - t);
    lut[i] = Math.round((0.35 * t + 0.65 * s) * 255);
  }
  for (let i = 0; i < d.length; i += 4) {
    d[i] = lut[Math.min(255, Math.round(d[i] * gR))];
    d[i + 1] = lut[Math.min(255, Math.round(d[i + 1] * gG))];
    d[i + 2] = lut[Math.min(255, Math.round(d[i + 2] * gB))];
  }
  ctx.putImageData(imageData, 0, 0);
}

/** Perspective-crop and filter `source` into a new canvas of adapted aspect ratio. */
export function extractScan(
  cv: CvFactory,
  source: HTMLCanvasElement | HTMLImageElement,
  corners: Corners,
  filter: ScanFilter = "enhanced",
  maxLongEdge = 1800,
): HTMLCanvasElement {
  const size = computeOutputSize(corners, maxLongEdge);
  const out = document.createElement("canvas");
  out.width = size.width;
  out.height = size.height;

  const mats: Array<{ delete: () => void }> = [];
  const track = <M extends { delete: () => void }>(m: M): M => {
    mats.push(m);
    return m;
  };
  try {
    const img = track(cv.imread(source));
    const warped = track(new cv.Mat());
    const { topLeft: tl, topRight: tr, bottomLeft: bl, bottomRight: br } = corners;
    const srcTri = track(
      cv.matFromArray(4, 1, cv.CV_32FC2, [
        tl.x, tl.y, tr.x, tr.y, bl.x, bl.y, br.x, br.y,
      ]),
    );
    // Note: destination corner order MUST match source ordering [TL, TR, BL, BR] -> [0,0], [W,0], [0,H], [W,H].
    const dstTri = track(
      cv.matFromArray(4, 1, cv.CV_32FC2, [
        0, 0, size.width, 0, 0, size.height, size.width, size.height,
      ]),
    );
    const M = track(cv.getPerspectiveTransform(srcTri, dstTri));
    cv.warpPerspective(
      img,
      warped,
      M,
      new cv.Size(size.width, size.height),
      cv.INTER_LINEAR,
      cv.BORDER_CONSTANT,
      new cv.Scalar(255, 255, 255, 255),
    );
    cv.imshow(out, warped);
  } finally {
    for (let i = mats.length - 1; i >= 0; i--) {
      try {
        mats[i].delete();
      } catch {
        // ignore
      }
    }
  }
  applyFilterToCanvas(out, filter);
  return out;
}

/** Fast 2D bounding-box crop used for previews until OpenCV WASM is ready (or if it fails). */
export function extractScanFallback(
  source: HTMLCanvasElement | HTMLImageElement,
  corners: Corners,
  filter: ScanFilter = "enhanced",
  maxLongEdge = 1800,
): HTMLCanvasElement {
  const pts = [corners.topLeft, corners.topRight, corners.bottomLeft, corners.bottomRight];
  const xs = pts.map((p) => p.x);
  const ys = pts.map((p) => p.y);
  const minX = Math.max(0, Math.min(...xs));
  const minY = Math.max(0, Math.min(...ys));
  const maxX = Math.min(source.width, Math.max(...xs));
  const maxY = Math.min(source.height, Math.max(...ys));
  const cw = Math.max(16, maxX - minX);
  const ch = Math.max(16, maxY - minY);
  const scale = Math.min(1, maxLongEdge / Math.max(cw, ch));
  const out = document.createElement("canvas");
  out.width = Math.max(16, Math.round(cw * scale));
  out.height = Math.max(16, Math.round(ch * scale));
  const ctx = out.getContext("2d");
  if (ctx) {
    ctx.drawImage(source, minX, minY, cw, ch, 0, 0, out.width, out.height);
  }
  applyFilterToCanvas(out, filter);
  return out;
}

export function rotateCanvas90(src: HTMLCanvasElement): HTMLCanvasElement {
  const out = document.createElement("canvas");
  out.width = src.height;
  out.height = src.width;
  const ctx = out.getContext("2d");
  if (ctx) {
    ctx.translate(out.width, 0);
    ctx.rotate(Math.PI / 2);
    ctx.drawImage(src, 0, 0);
  }
  return out;
}

export async function loadImageFromFile(file: File): Promise<HTMLImageElement> {
  const url = URL.createObjectURL(file);
  try {
    const img = new Image();
    img.decoding = "async";
    await new Promise<void>((resolve, reject) => {
      img.onload = () => resolve();
      img.onerror = () => reject(new Error(`Could not read image ${file.name}`));
      img.src = url;
    });
    return img;
  } finally {
    URL.revokeObjectURL(url);
  }
}

export function canvasToThumbnail(src: HTMLCanvasElement, maxDim = 220): string {
  const scale = Math.min(1, maxDim / Math.max(src.width, src.height));
  const c = document.createElement("canvas");
  c.width = Math.max(1, Math.round(src.width * scale));
  c.height = Math.max(1, Math.round(src.height * scale));
  const ctx = c.getContext("2d");
  if (ctx) ctx.drawImage(src, 0, 0, c.width, c.height);
  return c.toDataURL("image/jpeg", 0.8);
}
