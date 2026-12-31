import { useCallback, useEffect, useRef, useState } from "react";
import type {
  ChangeEvent,
  KeyboardEvent as ReactKeyboardEvent,
  MouseEvent as ReactMouseEvent,
  PointerEvent as ReactPointerEvent,
} from "react";

import {
  applyFocusConstraint,
  captureStillOrPreview,
  distanceToSlider,
  mapViewfinderTapToPointOfInterest,
  readFocusCapabilities,
  SLIDER_MAX,
  SLIDER_MIN,
  sliderToDistance,
  type FocusCapabilitiesSummary,
  type FocusConstraintInput,
} from "./cameraFocus";
import {
  canvasToThumbnail,
  defaultCorners,
  detectCorners,
  extractScan,
  extractScanFallback,
  lerpCorners,
  loadImageFromFile,
  loadOpenCv,
  measurePageSharpness,
  nextFocusSharpness,
  nextStability,
  rotateCanvas90,
  scaleCorners,
  SHARPNESS_BLUR_THRESHOLD,
  type Corners,
  type CvFactory,
  type FocusSharpnessState,
  type Point,
  type ScanFilter,
} from "./documentScan";
import { buildPdfFile, defaultScanFilename } from "./scanPdf";

const SOURCE_MAX_EDGE = 2400;
const PDF_MAX_LONG_EDGE = 1800;
const UPLOAD_MAX_BYTES = 40 * 1024 * 1024;

interface ScanPage {
  id: string;
  source: HTMLCanvasElement;
  corners: Corners;
  filter: ScanFilter;
  rotation: number; // 0 | 90 | 180 | 270 clockwise, applied after perspective warp
  autoFound: boolean | null;
}

type Screen = "capture" | "review" | "pages";
type FocusStatus = "unsupported" | "auto" | "focusing" | "manual" | "tap" | "error";
type CornerKey = keyof Corners;

const CORNER_KEYS: CornerKey[] = ["topLeft", "topRight", "bottomRight", "bottomLeft"];
const CORNER_LABELS: Record<CornerKey, string> = {
  topLeft: "Top left",
  topRight: "Top right",
  bottomRight: "Bottom right",
  bottomLeft: "Bottom left",
};

let nextPageId = 1;
function makePageId(): string {
  nextPageId += 1;
  return `scan-page-${Date.now().toString(36)}-${nextPageId}`;
}

function imageToSourceCanvas(img: HTMLImageElement): HTMLCanvasElement {
  const w = img.naturalWidth || img.width;
  const h = img.naturalHeight || img.height;
  const scale = Math.min(1, SOURCE_MAX_EDGE / Math.max(w, h, 1));
  const c = document.createElement("canvas");
  c.width = Math.max(1, Math.round(w * scale));
  c.height = Math.max(1, Math.round(h * scale));
  const ctx = c.getContext("2d");
  if (ctx) ctx.drawImage(img, 0, 0, c.width, c.height);
  return c;
}

function renderProcessed(
  page: ScanPage,
  cv: CvFactory | null,
  maxLongEdge: number,
): HTMLCanvasElement {
  let out = cv
    ? extractScan(cv, page.source, page.corners, page.filter, maxLongEdge)
    : extractScanFallback(page.source, page.corners, page.filter, maxLongEdge);
  const turns = (((page.rotation % 360) + 360) % 360) / 90;
  for (let i = 0; i < turns; i++) out = rotateCanvas90(out);
  return out;
}

const dataUrlCache = new WeakMap<HTMLCanvasElement, string>();
function cachedDataUrl(canvas: HTMLCanvasElement): string {
  let url = dataUrlCache.get(canvas);
  if (!url) {
    url = canvas.toDataURL("image/jpeg", 0.82);
    dataUrlCache.set(canvas, url);
  }
  return url;
}

function renderCached(
  cache: Map<string, HTMLCanvasElement>,
  page: ScanPage,
  cv: CvFactory | null,
  maxLongEdge: number,
): HTMLCanvasElement {
  const key = `${maxLongEdge}|${page.id}|${JSON.stringify(page.corners)}|${page.filter}|${page.rotation}`;
  const hit = cache.get(key);
  if (hit) return hit;
  const out = renderProcessed(page, cv, maxLongEdge);
  cache.set(key, out);
  return out;
}

const FILTERS: { id: ScanFilter; label: string }[] = [
  { id: "original", label: "Original" },
  { id: "enhanced", label: "Enhanced" },
  { id: "bw", label: "B&W" },
];

export function PhoneScanner({
  onCancel,
  onUpload,
}: {
  onCancel: () => void;
  onUpload: (files: File[]) => void;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const cameraInputRef = useRef<HTMLInputElement>(null);
  const galleryInputRef = useRef<HTMLInputElement>(null);
  const managerGalleryInputRef = useRef<HTMLInputElement>(null);
  const cropSvgRef = useRef<SVGSVGElement>(null);
  const dragCornerRef = useRef<CornerKey | null>(null);
  const draftTouchedCornersRef = useRef(false);

  const [cv, setCv] = useState<CvFactory | null>(null);
  const [cvFailed, setCvFailed] = useState(false);
  const [screen, setScreen] = useState<Screen>("capture");
  const [pages, setPages] = useState<ScanPage[]>([]);
  const [draft, setDraft] = useState<ScanPage | null>(null);
  const [editingIndex, setEditingIndex] = useState<number | null>(null);
  const [editCornersMode, setEditCornersMode] = useState(false);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [thumbs, setThumbs] = useState<Record<string, string>>({});
  const [filename, setFilename] = useState(() => defaultScanFilename());
  const [error, setError] = useState<string | null>(null);
  const [building, setBuilding] = useState(false);
  const [liveMode, setLiveMode] = useState(true);
  const [liveError, setLiveError] = useState<string | null>(null);
  const [liveCorners, setLiveCorners] = useState<Corners | null>(null);
  const [videoBox, setVideoBox] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const [stableFrac, setStableFrac] = useState(0);
  const [autoCapture, setAutoCapture] = useState(true);
  const [focusCaps, setFocusCaps] = useState<FocusCapabilitiesSummary | null>(null);
  const [manualFocus, setManualFocus] = useState(false);
  const [focusStatus, setFocusStatus] = useState<FocusStatus>("unsupported");
  const [focusPos, setFocusPos] = useState(Math.round(SLIDER_MAX / 2));
  const [reviewLowSharpness, setReviewLowSharpness] = useState(false);
  const streamRef = useRef<MediaStream | null>(null);
  const renderCacheRef = useRef<Map<string, HTMLCanvasElement>>(new Map());
  const smoothedLiveRef = useRef<Corners | null>(null);
  const prevRawLiveRef = useRef<Corners | null>(null);
  const lastSeenLiveMsRef = useRef(0);
  const stableSinceRef = useRef<number | null>(null);
  const sharpRef = useRef<FocusSharpnessState | null>(null);
  const cooldownUntilRef = useRef(0);
  const capturingRef = useRef(false);
  const focusTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const focusSeqRef = useRef(0);

  const canLiveCamera =
    typeof window !== "undefined" &&
    window.isSecureContext &&
    typeof navigator !== "undefined" &&
    Boolean(navigator.mediaDevices?.getUserMedia);

  const stopStream = useCallback((onlyStream?: MediaStream) => {
    const s = onlyStream ?? streamRef.current;
    if (s) {
      for (const t of s.getTracks()) t.stop();
      if (streamRef.current === s) streamRef.current = null;
    }
    const v = videoRef.current;
    if (v && (!s || v.srcObject === s || !onlyStream)) {
      try {
        v.srcObject = null;
      } catch {
        // ignore
      }
    }
  }, []);

  const clearFocusTimer = useCallback(() => {
    if (focusTimerRef.current !== null) {
      clearTimeout(focusTimerRef.current);
      focusTimerRef.current = null;
    }
  }, []);

  const resetFocusState = useCallback(() => {
    clearFocusTimer();
    focusSeqRef.current += 1;
    setFocusCaps(null);
    setManualFocus(false);
    setFocusStatus("unsupported");
    setFocusPos(Math.round(SLIDER_MAX / 2));
  }, [clearFocusTimer]);

  useEffect(() => clearFocusTimer, [clearFocusTimer]);

  useEffect(() => {
    const d = dialogRef.current;
    if (d && !d.open) {
      if (typeof d.showModal === "function") {
        try {
          d.showModal();
        } catch {
          d.setAttribute("open", "");
        }
      } else {
        d.setAttribute("open", "");
      }
    }
    return () => stopStream();
  }, [stopStream]);

  useEffect(() => {
    let cancelled = false;
    loadOpenCv()
      .then((mod) => {
        if (!cancelled) setCv(mod);
      })
      .catch(() => {
        if (!cancelled) setCvFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Live viewfinder stream (secure context / HTTPS only); native camera capture handles HTTP.
  useEffect(() => {
    if (screen !== "capture" || !liveMode || !canLiveCamera) {
      stopStream();
      resetFocusState();
      return;
    }
    let cancelled = false;
    let localStream: MediaStream | null = null;
    navigator.mediaDevices
      .getUserMedia({
        video: {
          facingMode: { ideal: "environment" },
          width: { ideal: 2560 },
          height: { ideal: 1920 },
        },
        audio: false,
      })
      .then((s) => {
        if (cancelled) {
          for (const t of s.getTracks()) t.stop();
          return;
        }
        localStream = s;
        streamRef.current = s;
        setLiveError(null);
        try {
          if (videoRef.current) videoRef.current.srcObject = s;
        } catch {
          // jsdom without srcObject setter
        }
        const track =
          (typeof s.getVideoTracks === "function" ? s.getVideoTracks()[0] : undefined) ??
          s.getTracks()[0] ??
          null;
        if (!track) {
          resetFocusState();
          return;
        }
        const caps = readFocusCapabilities(track);
        const supportsFocusControl =
          caps.supportsContinuousAf ||
          caps.supportsSingleShot ||
          caps.supportsManualFocus ||
          caps.rawFocusModes.length > 0;
        setFocusCaps(caps);
        setManualFocus(false);
        setFocusStatus(supportsFocusControl ? "auto" : "unsupported");
        let initialPos = Math.round(SLIDER_MAX / 2);
        if (caps.distanceRange && typeof track.getSettings === "function") {
          try {
            const fd = Number(
              (track.getSettings() as { focusDistance?: unknown } | undefined)?.focusDistance,
            );
            if (Number.isFinite(fd)) initialPos = distanceToSlider(fd, caps.distanceRange);
          } catch {
            // keep midpoint
          }
        }
        setFocusPos(initialPos);
        if (caps.supportsContinuousAf) {
          void applyFocusConstraint(track, { focusMode: "continuous" }).then((ok) => {
            if (!cancelled) setFocusStatus(ok ? "auto" : "error");
          });
        }
      })
      .catch(() => {
        if (!cancelled) {
          setLiveError("Live camera unavailable here — use the camera app button instead.");
          setLiveMode(false);
        }
      });
    return () => {
      cancelled = true;
      resetFocusState();
      stopStream(localStream ?? undefined);
      if (localStream && videoRef.current?.srcObject === localStream) {
        try {
          videoRef.current.srcObject = null;
        } catch {
          // ignore
        }
      }
    };
  }, [screen, liveMode, canLiveCamera, stopStream, resetFocusState]);

  const startReviewWithSource = useCallback(
    (source: HTMLCanvasElement, index: number | null, existing?: ScanPage, preCorners?: Corners | null) => {
      draftTouchedCornersRef.current = false;
      setReviewLowSharpness(false);
      if (existing) {
        setDraft({
          ...existing,
          corners: {
            topLeft: { ...existing.corners.topLeft },
            topRight: { ...existing.corners.topRight },
            bottomLeft: { ...existing.corners.bottomLeft },
            bottomRight: { ...existing.corners.bottomRight },
          },
        });
      } else {
        let corners = defaultCorners(source.width, source.height);
        let autoFound: boolean | null = null;
        if (preCorners) {
          corners = preCorners;
          autoFound = true;
        } else if (cv) {
          const detected = detectCorners(cv, source, source.width, source.height);
          if (detected) corners = detected;
          autoFound = detected !== null;
        }
        setDraft({
          id: makePageId(),
          source,
          corners,
          filter: "enhanced",
          rotation: 0,
          autoFound,
        });
      }
      setEditingIndex(index);
      setEditCornersMode(false);
      setError(null);
      setScreen("review");
    },
    [cv],
  );

  // If OpenCV finishes loading after a photo was taken, auto-detect corners once (unless user edited).
  useEffect(() => {
    if (!cv || !draft || draft.autoFound !== null) return;
    if (draftTouchedCornersRef.current) {
      setDraft((d) => (d && d.autoFound === null ? { ...d, autoFound: false } : d));
      return;
    }
    const detected = detectCorners(cv, draft.source, draft.source.width, draft.source.height);
    setDraft((d) => {
      if (!d || d.autoFound !== null) return d;
      if (detected && !draftTouchedCornersRef.current) return { ...d, corners: detected, autoFound: true };
      return { ...d, autoFound: detected !== null };
    });
  }, [cv, draft]);

  // Review preview (warped scan result) — debounced while dragging corners.
  useEffect(() => {
    if (screen !== "review" || !draft || editCornersMode) return;
    const timer = setTimeout(() => {
      try {
        const out = renderCached(renderCacheRef.current, draft, cv, 1200);
        setPreviewUrl(out.toDataURL("image/jpeg", 0.85));
      } catch {
        setPreviewUrl(null);
      }
    }, 80);
    return () => clearTimeout(timer);
  }, [screen, draft, cv, editCornersMode]);

  // Page manager thumbnails — render cache avoids re-warping unchanged pages on reorder.
  useEffect(() => {
    if (screen !== "pages") return;
    let cancelled = false;
    const timer = setTimeout(() => {
      if (cancelled) return;
      const next: Record<string, string> = {};
      for (const p of pages) {
        try {
          next[p.id] = canvasToThumbnail(renderCached(renderCacheRef.current, p, cv, 520), 260);
        } catch {
          // keep card text-only if a thumbnail fails
        }
      }
      setThumbs(next);
    }, 60);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [screen, pages, cv]);

  async function onCameraFile(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setReviewLowSharpness(false);
    try {
      const img = await loadImageFromFile(file);
      startReviewWithSource(imageToSourceCanvas(img), null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not read photo");
    }
  }

  async function ingestGalleryFiles(files: File[]) {
    if (!files.length) return;
    setReviewLowSharpness(false);
    const sources: HTMLCanvasElement[] = [];
    for (const f of files) {
      const img = await loadImageFromFile(f);
      sources.push(imageToSourceCanvas(img));
    }
    if (sources.length === 1 && screen === "capture") {
      startReviewWithSource(sources[0], null);
      return;
    }
    const added: ScanPage[] = sources.map((source) => {
      let corners = defaultCorners(source.width, source.height);
      let autoFound: boolean | null = null;
      if (cv) {
        const detected = detectCorners(cv, source, source.width, source.height);
        if (detected) corners = detected;
        autoFound = detected !== null;
      }
      return { id: makePageId(), source, corners, filter: "enhanced", rotation: 0, autoFound };
    });
    setPages((prev) => [...prev, ...added]);
    setScreen("pages");
  }

  async function onGalleryFile(e: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files ?? []);
    e.target.value = "";
    if (!files.length) return;
    try {
      await ingestGalleryFiles(files);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not import photos");
    }
  }

  function activeVideoTrack(): MediaStreamTrack | null {
    const s = streamRef.current;
    if (!s) return null;
    return (
      (typeof s.getVideoTracks === "function" ? s.getVideoTracks()[0] : undefined) ??
      s.getTracks()[0] ??
      null
    );
  }

  async function captureFromVideo(preCorners: Corners | null, fromAuto = false) {
    const video = videoRef.current;
    if (!video || !video.videoWidth || capturingRef.current) return;
    capturingRef.current = true;
    try {
      const source = await captureStillOrPreview(activeVideoTrack(), video, {
        maxLongEdge: SOURCE_MAX_EDGE,
      });
      const vw = video.videoWidth;
      const vh = video.videoHeight || 1;
      const vidAspect = vw / vh;
      const srcAspect = source.width / (source.height || 1);
      const aspectMismatch = Math.abs(srcAspect - vidAspect) / vidAspect > 0.02;
      let scaledPreCorners: Corners | null = null;
      if (preCorners && !aspectMismatch) {
        const sx = source.width / vw;
        const sy = source.height / (video.videoHeight || source.height);
        const scaled = scaleCorners(preCorners, sx, sy);
        for (const key of CORNER_KEYS) {
          scaled[key] = {
            x: Math.max(0, Math.min(source.width, scaled[key].x)),
            y: Math.max(0, Math.min(source.height, scaled[key].y)),
          };
        }
        scaledPreCorners = scaled;
      }
      cooldownUntilRef.current = Date.now() + 3500;
      stableSinceRef.current = null;
      prevRawLiveRef.current = null;
      smoothedLiveRef.current = null;
      sharpRef.current = null;
      setStableFrac(0);
      setLiveCorners(null);
      const measureForHint = !fromAuto || editingIndex === null;
      let lowSharpness = false;
      if (measureForHint && editingIndex === null) {
        const sharpCorners =
          scaledPreCorners ??
          (cv ? detectCorners(cv, source, source.width, source.height) : null) ??
          defaultCorners(source.width, source.height);
        const sharp = measurePageSharpness(source, sharpCorners);
        lowSharpness = sharp !== null && sharp < SHARPNESS_BLUR_THRESHOLD;
      }
      startReviewWithSource(source, null, undefined, scaledPreCorners);
      setReviewLowSharpness(lowSharpness);
    } finally {
      capturingRef.current = false;
    }
  }

  function onShutter() {
    void captureFromVideo(smoothedLiveRef.current, false);
  }

  function onToggleFocusMode() {
    const range = focusCaps?.distanceRange;
    const track = activeVideoTrack();
    if (!range || !track) return;
    clearFocusTimer();
    const seq = ++focusSeqRef.current;
    if (!manualFocus) {
      setManualFocus(true);
      setFocusStatus("manual");
      void applyFocusConstraint(track, {
        focusMode: "manual",
        focusDistance: sliderToDistance(focusPos, range),
      }).then((ok) => {
        if (!ok && seq === focusSeqRef.current) setFocusStatus("error");
      });
    } else {
      setManualFocus(false);
      setFocusStatus("auto");
      const mode = focusCaps?.supportsContinuousAf
        ? "continuous"
        : focusCaps?.supportsSingleShot
          ? "single-shot"
          : "continuous";
      void applyFocusConstraint(track, { focusMode: mode }).then((ok) => {
        if (!ok && seq === focusSeqRef.current) setFocusStatus("error");
      });
    }
  }

  function onFocusSliderChange(e: ChangeEvent<HTMLInputElement>) {
    const pos = Number(e.currentTarget.value);
    setFocusPos(pos);
    const range = focusCaps?.distanceRange;
    const track = activeVideoTrack();
    if (!range || !track) return;
    clearFocusTimer();
    setManualFocus(true);
    setFocusStatus("manual");
    const seq = ++focusSeqRef.current;
    void applyFocusConstraint(track, {
      focusMode: "manual",
      focusDistance: sliderToDistance(pos, range),
    }).then((ok) => {
      if (!ok && seq === focusSeqRef.current) setFocusStatus("error");
    });
  }

  function onViewfinderTap(e: ReactMouseEvent<HTMLDivElement>) {
    const button = typeof e.nativeEvent.button === "number" ? e.nativeEvent.button : 0;
    if (button !== 0) return;
    if (capturingRef.current || screen !== "capture") return;
    if (
      !focusCaps ||
      (!focusCaps.supportsContinuousAf &&
        !focusCaps.supportsSingleShot &&
        !focusCaps.supportsManualFocus &&
        !focusCaps.supportsPointsOfInterest)
    ) {
      return;
    }
    const track = activeVideoTrack();
    if (!track) return;
    const video = videoRef.current;
    const rect = (video ?? e.currentTarget).getBoundingClientRect();
    const point = mapViewfinderTapToPointOfInterest(
      e.clientX - rect.left,
      e.clientY - rect.top,
      rect.width,
      rect.height,
      video?.videoWidth || rect.width,
      video?.videoHeight || rect.height,
    );
    if (!point) return;

    let request: Promise<boolean> | null = null;
    if (focusCaps.supportsPointsOfInterest) {
      const constraint: FocusConstraintInput = {
        pointsOfInterest: [{ x: point.x, y: point.y }],
      };
      if (focusCaps.supportsContinuousAf) constraint.focusMode = "continuous";
      else if (focusCaps.supportsSingleShot) constraint.focusMode = "single-shot";
      request = applyFocusConstraint(track, constraint);
    } else if (
      focusCaps.supportsSingleShot ||
      focusCaps.rawFocusModes.includes("single-shot")
    ) {
      request = applyFocusConstraint(track, { focusMode: "single-shot" });
    } else if (focusCaps.supportsContinuousAf) {
      request = applyFocusConstraint(track, { focusMode: "continuous" });
    }
    if (!request) return;

    clearFocusTimer();
    if (!manualFocus) setFocusStatus("tap");
    void request.then((ok) => {
      if (!ok) setFocusStatus("error");
    });
    focusTimerRef.current = setTimeout(() => {
      focusTimerRef.current = null;
      setFocusStatus((s) => (s === "tap" || s === "focusing" ? (manualFocus ? "manual" : "auto") : s));
    }, 900);
  }

  // Live page-boundary detection on viewfinder frames (~5 Hz at 480px), EMA smoothing + stability auto-capture.
  useEffect(() => {
    if (screen !== "capture" || !liveMode || !canLiveCamera) return;
    cooldownUntilRef.current = Date.now() + 2500;
    stableSinceRef.current = null;
    prevRawLiveRef.current = null;
    smoothedLiveRef.current = null;
    sharpRef.current = null;
    if (!cv) return;
    let busy = false;
    const timer = setInterval(() => {
      if (busy || capturingRef.current) return;
      const video = videoRef.current;
      if (!video || video.readyState < 2 || video.videoWidth < 64 || video.videoHeight < 64) return;
      busy = true;
      try {
        const vw = video.videoWidth;
        const vh = video.videoHeight || 1;
        setVideoBox((prev) => (prev.w === vw && prev.h === vh ? prev : { w: vw, h: vh }));
        const now = Date.now();
        const raw = detectCorners(cv, video, vw, vh, 480);
        if (raw) {
          lastSeenLiveMsRef.current = now;
          smoothedLiveRef.current = smoothedLiveRef.current
            ? lerpCorners(smoothedLiveRef.current, raw, 0.4)
            : raw;
          setLiveCorners(smoothedLiveRef.current);
        } else if (now - lastSeenLiveMsRef.current > 450) {
          smoothedLiveRef.current = null;
          setLiveCorners(null);
        }
        const st = nextStability(raw, prevRawLiveRef.current, stableSinceRef.current, now, cooldownUntilRef.current);
        prevRawLiveRef.current = raw;
        stableSinceRef.current = st.stableSince;
        if (!raw) {
          sharpRef.current = null;
        } else {
          const sharpSample = measurePageSharpness(video, smoothedLiveRef.current ?? raw, 200);
          sharpRef.current = nextFocusSharpness(sharpRef.current, sharpSample, now, st.stableSince);
        }
        const sharpConverged = raw ? (sharpRef.current?.converged ?? false) : false;
        const sharpProgress = raw ? (sharpRef.current?.progress ?? 0) : 0;
        setStableFrac(st.capture && sharpConverged ? 0 : Math.min(st.progress, sharpProgress));
        if (autoCapture && st.capture && sharpConverged) {
          void captureFromVideo(smoothedLiveRef.current ?? raw, true);
        }
      } catch {
        // ignore transient frame/detect failure
      } finally {
        busy = false;
      }
    }, 180);
    return () => {
      clearInterval(timer);
      smoothedLiveRef.current = null;
      sharpRef.current = null;
    };
  }, [screen, liveMode, canLiveCamera, cv, autoCapture]);

  function commitDraft(): ScanPage | null {
    if (!draft) return null;
    if (editingIndex !== null) {
      setPages((prev) => prev.map((p, i) => (i === editingIndex ? draft : p)));
    } else {
      setPages((prev) => [...prev, draft]);
    }
    return draft;
  }

  function keepAndNext() {
    commitDraft();
    setDraft(null);
    setEditingIndex(null);
    setError(null);
    setReviewLowSharpness(false);
    setScreen("capture");
  }

  function finishDraftToPages() {
    commitDraft();
    setDraft(null);
    setEditingIndex(null);
    setReviewLowSharpness(false);
    setScreen("pages");
  }

  function saveDraftToPages() {
    commitDraft();
    setDraft(null);
    setEditingIndex(null);
    setReviewLowSharpness(false);
    setScreen("pages");
  }

  function updateCorner(key: CornerKey, point: Point) {
    draftTouchedCornersRef.current = true;
    setDraft((d) => (d ? { ...d, corners: { ...d.corners, [key]: point }, autoFound: false } : d));
  }

  function pointFromClient(clientX: number, clientY: number): Point | null {
    if (!draft) return null;
    const svg = cropSvgRef.current;
    if (!svg) return null;
    const r = svg.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    const x = Math.max(0, Math.min(draft.source.width, ((clientX - r.left) / r.width) * draft.source.width));
    const y = Math.max(0, Math.min(draft.source.height, ((clientY - r.top) / r.height) * draft.source.height));
    return { x: Math.round(x), y: Math.round(y) };
  }

  function onHandlePointerDown(e: ReactPointerEvent<SVGCircleElement>, key: CornerKey) {
    e.preventDefault();
    e.stopPropagation();
    dragCornerRef.current = key;
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // jsdom or synthetic pointer event without active capture
    }
  }

  function onHandlePointerMove(e: ReactPointerEvent<SVGCircleElement>) {
    const key = dragCornerRef.current;
    if (!key) return;
    const pt = pointFromClient(e.clientX, e.clientY);
    if (pt) updateCorner(key, pt);
  }

  function onHandlePointerEnd(e: ReactPointerEvent<SVGCircleElement>) {
    dragCornerRef.current = null;
    try {
      if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      // ignore
    }
  }

  function onHandleKeyDown(e: ReactKeyboardEvent<SVGCircleElement>, key: CornerKey) {
    if (!draft) return;
    const step = (e.shiftKey ? 0.003 : 0.012) * Math.max(draft.source.width, draft.source.height);
    const delta: Record<string, Point> = {
      ArrowLeft: { x: -step, y: 0 },
      ArrowRight: { x: step, y: 0 },
      ArrowUp: { x: 0, y: -step },
      ArrowDown: { x: 0, y: step },
    };
    const d = delta[e.key];
    if (!d) return;
    e.preventDefault();
    const cur = draft.corners[key];
    updateCorner(key, {
      x: Math.round(Math.max(0, Math.min(draft.source.width, cur.x + d.x))),
      y: Math.round(Math.max(0, Math.min(draft.source.height, cur.y + d.y))),
    });
  }

  function autoDetectDraft() {
    if (!draft || !cv) return;
    const detected = detectCorners(cv, draft.source, draft.source.width, draft.source.height);
    if (detected) {
      setDraft({ ...draft, corners: detected, autoFound: true });
    } else {
      setDraft({ ...draft, autoFound: false });
    }
  }

  function movePage(index: number, delta: number) {
    setPages((prev) => {
      const target = index + delta;
      if (target < 0 || target >= prev.length) return prev;
      const next = [...prev];
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  }

  function rotatePageInList(index: number) {
    setPages((prev) => prev.map((p, i) => (i === index ? { ...p, rotation: (p.rotation + 90) % 360 } : p)));
  }

  function deletePage(index: number) {
    setPages((prev) => prev.filter((_, i) => i !== index));
  }

  async function onCreatePdf() {
    if (pages.length === 0 || building) return;
    setBuilding(true);
    setError(null);
    try {
      let engine = cv;
      if (!engine && !cvFailed) {
        try {
          engine = await loadOpenCv();
          setCv(engine);
        } catch {
          engine = null;
        }
      }
      const items = pages.map((p) => ({
        canvas: renderProcessed(p, engine, PDF_MAX_LONG_EDGE),
        filter: p.filter,
      }));
      const file = await buildPdfFile(items, filename);
      if (file.size > UPLOAD_MAX_BYTES) {
        const mb = (file.size / (1024 * 1024)).toFixed(1);
        setError(
          `PDF is ${mb} MB, over the 40 MB upload limit. Switch pages to B&W or remove some pages.`,
        );
        setBuilding(false);
        return;
      }
      stopStream();
      onUpload([file]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create PDF");
      setBuilding(false);
    }
  }

  const sourceW = draft?.source.width ?? 1;
  const sourceH = draft?.source.height ?? 1;
  const handleR = Math.max(10, Math.max(sourceW, sourceH) * 0.016);
  const hitR = handleR * 2.2;
  const sourceUrl = draft ? cachedDataUrl(draft.source) : "";
  const focusChipSupported = Boolean(
    focusCaps &&
      (focusCaps.supportsContinuousAf ||
        focusCaps.supportsSingleShot ||
        focusCaps.supportsManualFocus ||
        focusCaps.rawFocusModes.length > 0),
  );
  const focusChipState =
    focusStatus === "error"
      ? "focusing"
      : manualFocus || focusStatus === "manual"
        ? "manual"
        : focusStatus === "focusing" || focusStatus === "tap"
          ? "focusing"
          : "focused";
  const focusChipLabel =
    focusStatus === "error"
      ? "Focus error"
      : focusChipState === "manual"
        ? "Manual"
        : focusChipState === "focusing"
          ? "Focus…"
          : "Sharp";

  return (
    <dialog
      ref={dialogRef}
      className="scan-dialog"
      aria-labelledby="scan-dialog-title"
      onCancel={(e) => {
        e.preventDefault();
        onCancel();
      }}
    >
      <input
        ref={cameraInputRef}
        type="file"
        accept="image/*"
        capture="environment"
        hidden
        aria-label="Camera photo input"
        onChange={(e) => void onCameraFile(e)}
      />
      <input
        ref={galleryInputRef}
        type="file"
        accept="image/*"
        multiple
        hidden
        aria-label="Gallery photo input"
        onChange={(e) => void onGalleryFile(e)}
      />
      <input
        ref={managerGalleryInputRef}
        type="file"
        accept="image/*"
        multiple
        hidden
        aria-label="Add gallery photos input"
        onChange={(e) => void onGalleryFile(e)}
      />

      {screen === "capture" && (
        <>
          <div className="scan-topbar">
            <button
              type="button"
              className="scan-icon-btn"
              aria-label="Close scanner"
              onClick={onCancel}
            >
              ✕
            </button>
            <h2 id="scan-dialog-title" className="scan-title">Scan pages</h2>
            <button
              type="button"
              className="scan-pill-btn"
              disabled={pages.length === 0}
              onClick={() => {
                stopStream();
                setScreen("pages");
              }}
            >
              Pages ({pages.length})
            </button>
          </div>

          <div className="scan-body scan-capture-body">
            {canLiveCamera && liveMode ? (
              <div className="scan-viewfinder">
                <div className="scan-vf-media" onClick={onViewfinderTap}>
                  <video ref={videoRef} autoPlay playsInline muted aria-label="Camera viewfinder" />
                  <svg
                    className="scan-live-svg"
                    viewBox={videoBox.w && videoBox.h ? `0 0 ${videoBox.w} ${videoBox.h}` : "0 0 4 3"}
                    preserveAspectRatio="xMidYMid meet"
                    aria-hidden="true"
                  >
                    {liveCorners && (
                      <>
                        <polygon
                          points={[
                            liveCorners.topLeft,
                            liveCorners.topRight,
                            liveCorners.bottomRight,
                            liveCorners.bottomLeft,
                          ]
                            .map((p) => `${p.x},${p.y}`)
                            .join(" ")}
                          fill="rgba(74,144,217,0.14)"
                          stroke="var(--accent)"
                          strokeWidth={Math.max(2, (videoBox.w || 640) * 0.004)}
                        />
                        {[liveCorners.topLeft, liveCorners.topRight, liveCorners.bottomRight, liveCorners.bottomLeft].map(
                          (pt, i) => (
                            <circle
                              key={i}
                              cx={pt.x}
                              cy={pt.y}
                              r={Math.max(5, (videoBox.w || 640) * 0.011)}
                              className="scan-live-dot"
                            />
                          ),
                        )}
                      </>
                    )}
                  </svg>
                </div>
                <div className="scan-live-progress" aria-hidden="true">
                  <span style={{ width: `${Math.round(stableFrac * 100)}%` }} />
                </div>
                <div className="scan-vf-foot foot-compact">
                  <span className="scan-vf-status" data-testid="live-status">
                    <span
                      className={`ov-dot ${liveCorners ? "ov-dot-ok" : "ov-dot-warn"}`}
                      aria-hidden="true"
                    />
                    <span className="st-txt">
                      {liveCorners
                        ? autoCapture
                          ? stableFrac > 0.2
                            ? "Hold steady — auto-scanning…"
                            : "Page found — auto-scan armed"
                          : "Page found — press shutter"
                        : "Looking for page edges…"}
                    </span>
                  </span>
                  <div className="foot-right">
                    {focusChipSupported && (
                      <span
                        className="fs-chip"
                        data-testid="focus-status"
                        data-state={focusChipState}
                      >
                        {focusChipLabel}
                      </span>
                    )}
                    {focusCaps?.distanceRange && (
                      <button
                        type="button"
                        className="scan-mini-toggle pill-afmf"
                        aria-pressed={manualFocus}
                        title={manualFocus ? "Switch to autofocus (AF)" : "Switch to manual focus (MF)"}
                        onClick={onToggleFocusMode}
                      >
                        {manualFocus ? "MF" : "AF"}
                      </button>
                    )}
                    <button
                      type="button"
                      className="scan-mini-toggle pill-auto-compact"
                      aria-pressed={autoCapture}
                      onClick={() => setAutoCapture((v) => !v)}
                    >
                      Auto: {autoCapture ? "On" : "Off"}
                    </button>
                  </div>
                </div>
                {manualFocus && focusCaps?.distanceRange && (
                  <div className="mf-row-below">
                    <span className="mf-lbl">Focus dist</span>
                    <input
                      type="range"
                      min={SLIDER_MIN}
                      max={SLIDER_MAX}
                      step={1}
                      value={focusPos}
                      aria-label="Focus distance"
                      className="mf-range"
                      onChange={onFocusSliderChange}
                    />
                    <span className="mf-val">{(focusPos / SLIDER_MAX).toFixed(2)}</span>
                  </div>
                )}
              </div>
            ) : (
              <div className="scan-native-hero">
                <div className="scan-native-icon" aria-hidden="true">▭</div>
                <h3>Multi-page document scan</h3>
                <p className="muted">
                  {pages.length === 0
                    ? "Take a photo of page 1. You will crop borders and can keep adding pages before creating one PDF."
                    : `${pages.length} page${pages.length === 1 ? "" : "s"} ready. Take the next page to continue.`}
                </p>
                {liveError && <p className="scan-note muted">{liveError}</p>}
                <button
                  type="button"
                  className="scan-btn scan-btn-primary scan-hero-btn"
                  onClick={() => cameraInputRef.current?.click()}
                >
                  {pages.length === 0 ? "Take photo (page 1)" : `Take next photo (page ${pages.length + 1})`}
                </button>
                {canLiveCamera && (
                  <button type="button" className="scan-btn" onClick={() => setLiveMode(true)}>
                    Use in-app live camera
                  </button>
                )}
                <p className="scan-note muted">
                  {!canLiveCamera &&
                    "Note: live in-app viewfinder needs HTTPS; over HTTP the phone's camera app is used."}
                </p>
              </div>
            )}
            {error && <p role="alert" className="scan-error">{error}</p>}
          </div>

          <div className="scan-bottombar scan-capture-bar">
            {canLiveCamera && liveMode ? (
              <>
                <button type="button" className="scan-btn" onClick={() => setLiveMode(false)}>
                  Camera app
                </button>
                <button type="button" className="scan-shutter" aria-label="Take photo" onClick={onShutter}>
                  <span />
                </button>
                <button type="button" className="scan-btn" onClick={() => galleryInputRef.current?.click()}>
                  Gallery
                </button>
              </>
            ) : (
              <>
                <button type="button" className="scan-btn" onClick={() => galleryInputRef.current?.click()}>
                  + Gallery
                </button>
                {pages.length > 0 && (
                  <button type="button" className="scan-btn" onClick={() => setScreen("pages")}>
                    Done ({pages.length})
                  </button>
                )}
              </>
            )}
          </div>
        </>
      )}

      {screen === "review" && draft && (
        <>
          <div className="scan-topbar">
            <button
              type="button"
              className="scan-icon-btn"
              aria-label={editingIndex !== null ? "Back to pages" : "Discard photo"}
              onClick={() => {
                if (editingIndex !== null) {
                  setDraft(null);
                  setEditingIndex(null);
                  setReviewLowSharpness(false);
                  setScreen("pages");
                } else {
                  setDraft(null);
                  setReviewLowSharpness(false);
                  setScreen("capture");
                }
              }}
            >
              ‹
            </button>
            <h2 id="scan-dialog-title" className="scan-title">
              {editingIndex !== null
                ? `Edit page ${editingIndex + 1}`
                : `Review page ${pages.length + 1}`}
            </h2>
            <button type="button" className="scan-pill-btn" onClick={finishDraftToPages}>
              Pages ({editingIndex !== null ? pages.length : pages.length + 1})
            </button>
          </div>

          <div className="scan-body scan-review-body">
            {reviewLowSharpness && editingIndex === null && !editCornersMode && (
              <p role="status" className="scan-note scan-blur-hint">
                Photo may be out of focus — retake for sharper text or keep it.
              </p>
            )}
            {editCornersMode ? (
              <>
                <p className="scan-note muted">Drag the 4 corners onto the paper corners (or focus + arrow keys).</p>
                <div className="scan-crop-stage">
                  <img
                    src={sourceUrl}
                    alt="Original photo for corner adjustment"
                    draggable={false}
                  />
                  <svg
                    ref={cropSvgRef}
                    className="scan-crop-svg"
                    viewBox={`0 0 ${sourceW} ${sourceH}`}
                    preserveAspectRatio="none"
                  >
                    <polygon
                      points={[
                        draft.corners.topLeft,
                        draft.corners.topRight,
                        draft.corners.bottomRight,
                        draft.corners.bottomLeft,
                      ]
                        .map((p) => `${p.x},${p.y}`)
                        .join(" ")}
                      fill="rgba(74,144,217,0.16)"
                      stroke="var(--accent)"
                      strokeWidth={Math.max(2, Math.max(sourceW, sourceH) * 0.004)}
                    />
                    {CORNER_KEYS.map((key) => (
                      <g key={key}>
                        <circle
                          cx={draft.corners[key].x}
                          cy={draft.corners[key].y}
                          r={hitR}
                          fill="transparent"
                          className="scan-handle-hit"
                        />
                        <circle
                          cx={draft.corners[key].x}
                          cy={draft.corners[key].y}
                          r={handleR}
                          className="scan-handle"
                          role="button"
                          tabIndex={0}
                          aria-label={`${CORNER_LABELS[key]} corner`}
                          onPointerDown={(e) => onHandlePointerDown(e, key)}
                          onPointerMove={onHandlePointerMove}
                          onPointerUp={onHandlePointerEnd}
                          onPointerCancel={onHandlePointerEnd}
                          onKeyDown={(e) => onHandleKeyDown(e, key)}
                        />
                      </g>
                    ))}
                  </svg>
                </div>
                <div className="scan-chip-row">
                  <button type="button" className="scan-btn" onClick={autoDetectDraft} disabled={!cv}>
                    Auto borders
                  </button>
                  <button
                    type="button"
                    className="scan-btn"
                    onClick={() => setDraft({ ...draft, corners: defaultCorners(sourceW, sourceH) })}
                  >
                    Reset
                  </button>
                  <button type="button" className="scan-btn" onClick={() => setEditCornersMode(false)}>
                    Done adjusting
                  </button>
                </div>
                {draft.autoFound === false && (
                  <p className="scan-note muted">Auto border not found — adjust the corners manually.</p>
                )}
              </>
            ) : (
              <>
                <div className="scan-preview-stage">
                  {previewUrl ? (
                    <img src={previewUrl} alt="Scanned page preview" className="scan-preview-img" />
                  ) : (
                    <p className="muted">Preparing preview…</p>
                  )}
                </div>
                <div className="scan-chip-row" role="group" aria-label="Scan filter">
                  {FILTERS.map((f) => (
                    <button
                      key={f.id}
                      type="button"
                      className={`scan-chip${draft.filter === f.id ? " is-active" : ""}`}
                      aria-pressed={draft.filter === f.id}
                      onClick={() => setDraft({ ...draft, filter: f.id })}
                    >
                      {f.label}
                    </button>
                  ))}
                  <button
                    type="button"
                    className="scan-chip"
                    onClick={() => setDraft({ ...draft, rotation: (draft.rotation + 90) % 360 })}
                  >
                    ↻ Rotate
                  </button>
                </div>
                <div className="scan-chip-row">
                  <button type="button" className="scan-btn" onClick={() => setEditCornersMode(true)}>
                    Edit corners
                  </button>
                  <button type="button" className="scan-btn" onClick={autoDetectDraft} disabled={!cv}>
                    Auto borders
                  </button>
                </div>
                {!editCornersMode && draft.autoFound === null && !cvFailed && (
                  <p className="scan-note muted">Border detection is loading — preview may update automatically.</p>
                )}
                {cvFailed && (
                  <p className="scan-note muted">Auto border detection unavailable — adjust corners manually.</p>
                )}
              </>
            )}
            {error && <p role="alert" className="scan-error">{error}</p>}
          </div>

          <div className="scan-bottombar scan-review-bar">
            {editingIndex !== null ? (
              <>
                <button
                  type="button"
                  className="scan-btn"
                  onClick={() => {
                    setDraft(null);
                    setEditingIndex(null);
                    setScreen("pages");
                  }}
                >
                  Cancel edit
                </button>
                <button type="button" className="scan-btn scan-btn-primary" onClick={saveDraftToPages}>
                  Save changes
                </button>
              </>
            ) : (
              <>
                <button
                  type="button"
                  className="scan-btn"
                  onClick={() => {
                    setDraft(null);
                    setReviewLowSharpness(false);
                    setManualFocus(false);
                    setScreen("capture");
                  }}
                >
                  Retake
                </button>
                <button type="button" className="scan-btn scan-btn-primary" onClick={keepAndNext}>
                  Keep &amp; next page
                </button>
              </>
            )}
          </div>
        </>
      )}

      {screen === "pages" && (
        <>
          <div className="scan-topbar">
            <button
              type="button"
              className="scan-icon-btn"
              aria-label="Back to camera"
              onClick={() => setScreen("capture")}
            >
              ‹
            </button>
            <h2 id="scan-dialog-title" className="scan-title">Pages ({pages.length})</h2>
            <button
              type="button"
              className="scan-icon-btn"
              aria-label="Close scanner"
              onClick={onCancel}
            >
              ✕
            </button>
          </div>

          <div className="scan-body scan-pages-body">
            <div className="scan-add-row">
              <button type="button" className="scan-btn" onClick={() => setScreen("capture")}>
                + Camera
              </button>
              <button
                type="button"
                className="scan-btn"
                onClick={() => managerGalleryInputRef.current?.click()}
              >
                + Gallery
              </button>
            </div>
            {pages.length === 0 ? (
              <div className="scan-empty-pages">
                <p className="muted">No pages yet. Add pages from the camera or gallery.</p>
                <button type="button" className="scan-btn scan-btn-primary" onClick={() => setScreen("capture")}>
                  Take photos
                </button>
              </div>
            ) : (
              <div className="scan-page-grid">
                {pages.map((p, i) => (
                  <div key={p.id} className="scan-page-card" data-testid={`scan-card-${i + 1}`}>
                    <div className="scan-thumb-wrap">
                      {thumbs[p.id] ? (
                        <img src={thumbs[p.id]} alt={`Page ${i + 1} preview`} />
                      ) : (
                        <div className="scan-thumb-placeholder" aria-hidden="true" />
                      )}
                      <span className="scan-page-badge">{i + 1}</span>
                    </div>
                    <div className="scan-card-actions">
                      <button
                        type="button"
                        aria-label={`Move page ${i + 1} earlier`}
                        disabled={i === 0}
                        onClick={() => movePage(i, -1)}
                      >
                        ←
                      </button>
                      <button
                        type="button"
                        aria-label={`Move page ${i + 1} later`}
                        disabled={i === pages.length - 1}
                        onClick={() => movePage(i, 1)}
                      >
                        →
                      </button>
                      <button
                        type="button"
                        aria-label={`Rotate page ${i + 1}`}
                        onClick={() => rotatePageInList(i)}
                      >
                        ↻
                      </button>
                    </div>
                    <div className="scan-card-actions">
                      <button
                        type="button"
                        className="scan-card-text-btn"
                        aria-label={`Edit page ${i + 1}`}
                        onClick={() => startReviewWithSource(p.source, i, p)}
                      >
                        Crop
                      </button>
                      <button
                        type="button"
                        className="scan-card-text-btn is-danger"
                        aria-label={`Delete page ${i + 1}`}
                        onClick={() => deletePage(i)}
                      >
                        Delete
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {error && <p role="alert" className="scan-error">{error}</p>}
          </div>

          <div className="scan-bottombar scan-pages-footer">
            <label className="scan-filename-label">
              <span className="muted">File name</span>
              <input
                type="text"
                value={filename}
                aria-label="PDF file name"
                onChange={(e) => setFilename(e.target.value)}
              />
            </label>
            <button
              type="button"
              className="scan-btn scan-btn-primary scan-upload-btn"
              disabled={pages.length === 0 || building}
              onClick={() => void onCreatePdf()}
            >
              {building
                ? "Creating PDF…"
                : `Create PDF & upload (${pages.length} page${pages.length === 1 ? "" : "s"})`}
            </button>
          </div>
        </>
      )}
    </dialog>
  );
}
