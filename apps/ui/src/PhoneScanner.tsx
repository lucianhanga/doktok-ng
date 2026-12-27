import { useCallback, useEffect, useRef, useState } from "react";
import type { ChangeEvent, KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent } from "react";

import {
  canvasToThumbnail,
  defaultCorners,
  detectCorners,
  extractScan,
  extractScanFallback,
  lerpCorners,
  loadImageFromFile,
  loadOpenCv,
  nextStability,
  rotateCanvas90,
  scaleCorners,
  type Corners,
  type CvFactory,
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

function videoToSourceCanvas(video: HTMLVideoElement): HTMLCanvasElement {
  const w = video.videoWidth || 1280;
  const h = video.videoHeight || 960;
  const scale = Math.min(1, SOURCE_MAX_EDGE / Math.max(w, h, 1));
  const c = document.createElement("canvas");
  c.width = Math.max(1, Math.round(w * scale));
  c.height = Math.max(1, Math.round(h * scale));
  const ctx = c.getContext("2d");
  if (ctx) ctx.drawImage(video, 0, 0, c.width, c.height);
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
  const streamRef = useRef<MediaStream | null>(null);
  const renderCacheRef = useRef<Map<string, HTMLCanvasElement>>(new Map());
  const smoothedLiveRef = useRef<Corners | null>(null);
  const prevRawLiveRef = useRef<Corners | null>(null);
  const lastSeenLiveMsRef = useRef(0);
  const stableSinceRef = useRef<number | null>(null);
  const cooldownUntilRef = useRef(0);
  const capturingRef = useRef(false);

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
      })
      .catch(() => {
        if (!cancelled) {
          setLiveError("Live camera unavailable here — use the camera app button instead.");
          setLiveMode(false);
        }
      });
    return () => {
      cancelled = true;
      stopStream(localStream ?? undefined);
      if (localStream && videoRef.current?.srcObject === localStream) {
        try {
          videoRef.current.srcObject = null;
        } catch {
          // ignore
        }
      }
    };
  }, [screen, liveMode, canLiveCamera, stopStream]);

  const startReviewWithSource = useCallback(
    (source: HTMLCanvasElement, index: number | null, existing?: ScanPage, preCorners?: Corners | null) => {
      draftTouchedCornersRef.current = false;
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
    try {
      const img = await loadImageFromFile(file);
      startReviewWithSource(imageToSourceCanvas(img), null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not read photo");
    }
  }

  async function ingestGalleryFiles(files: File[]) {
    if (!files.length) return;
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

  function captureFromVideo(preCorners: Corners | null) {
    const video = videoRef.current;
    if (!video || !video.videoWidth || capturingRef.current) return;
    capturingRef.current = true;
    try {
      const source = videoToSourceCanvas(video);
      const sx = source.width / video.videoWidth;
      const sy = source.height / (video.videoHeight || source.height);
      cooldownUntilRef.current = Date.now() + 3500;
      stableSinceRef.current = null;
      prevRawLiveRef.current = null;
      smoothedLiveRef.current = null;
      setStableFrac(0);
      setLiveCorners(null);
      startReviewWithSource(source, null, undefined, preCorners ? scaleCorners(preCorners, sx, sy) : null);
    } finally {
      capturingRef.current = false;
    }
  }

  function onShutter() {
    captureFromVideo(smoothedLiveRef.current);
  }

  // Live page-boundary detection on viewfinder frames (~5 Hz at 480px), EMA smoothing + stability auto-capture.
  useEffect(() => {
    if (screen !== "capture" || !liveMode || !canLiveCamera) return;
    cooldownUntilRef.current = Date.now() + 2500;
    stableSinceRef.current = null;
    prevRawLiveRef.current = null;
    smoothedLiveRef.current = null;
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
        setStableFrac(st.capture ? 0 : st.progress);
        if (autoCapture && st.capture) {
          captureFromVideo(smoothedLiveRef.current ?? raw);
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
    setScreen("capture");
  }

  function finishDraftToPages() {
    commitDraft();
    setDraft(null);
    setEditingIndex(null);
    setScreen("pages");
  }

  function saveDraftToPages() {
    commitDraft();
    setDraft(null);
    setEditingIndex(null);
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
                <div className="scan-vf-media">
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
                <div className="scan-vf-foot">
                  <span className="scan-vf-status" data-testid="live-status">
                    <span
                      className={`ov-dot ${liveCorners ? "ov-dot-ok" : "ov-dot-warn"}`}
                      aria-hidden="true"
                    />
                    {liveCorners
                      ? autoCapture
                        ? stableFrac > 0.2
                          ? "Hold steady — auto-scanning…"
                          : "Page found — auto-scan armed"
                        : "Page found — press shutter"
                      : "Looking for page edges…"}
                  </span>
                  <button
                    type="button"
                    className="scan-mini-toggle"
                    aria-pressed={autoCapture}
                    onClick={() => setAutoCapture((v) => !v)}
                  >
                    Auto: {autoCapture ? "On" : "Off"}
                  </button>
                </div>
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
                  setScreen("pages");
                } else {
                  setDraft(null);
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
