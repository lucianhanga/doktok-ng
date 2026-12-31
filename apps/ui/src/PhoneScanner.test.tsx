import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  detectCorners,
  extractScan,
  loadImageFromFile,
  loadOpenCv,
  measurePageSharpness,
} from "./documentScan";
import { sliderToDistance } from "./cameraFocus";
import { buildPdfFile } from "./scanPdf";
import { PhoneScanner } from "./PhoneScanner";

vi.mock("./documentScan", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./documentScan")>()),
  loadOpenCv: vi.fn(async () => ({ Mat: class {} })),
  measurePageSharpness: vi.fn(() => null),
  detectCorners: vi.fn(() => ({
    topLeft: { x: 48, y: 64 },
    topRight: { x: 912, y: 64 },
    bottomLeft: { x: 48, y: 1216 },
    bottomRight: { x: 912, y: 1216 },
  })),
  extractScan: vi.fn(() => {
    const c = document.createElement("canvas");
    c.width = 800;
    c.height = 1100;
    return c;
  }),
  extractScanFallback: vi.fn(() => {
    const c = document.createElement("canvas");
    c.width = 800;
    c.height = 1100;
    return c;
  }),
  rotateCanvas90: vi.fn((src: HTMLCanvasElement) => {
    const c = document.createElement("canvas");
    c.width = src.height;
    c.height = src.width;
    return c;
  }),
  canvasToThumbnail: vi.fn(() => "data:image/jpeg;base64,thumb"),
  loadImageFromFile: vi.fn(async () => ({
    naturalWidth: 800,
    naturalHeight: 1100,
    width: 800,
    height: 1100,
  })),
}));

vi.mock("./scanPdf", () => ({
  defaultScanFilename: vi.fn(() => "scan-20261227-120000.pdf"),
  buildPdfFile: vi.fn(async (_pages: unknown[], filename: string) => {
    const name = filename.toLowerCase().endsWith(".pdf") ? filename : `${filename}.pdf`;
    return new File(["%PDF-1.4 mock"], name, { type: "application/pdf" });
  }),
}));

beforeEach(() => {
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/jpeg;base64,stub");
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  vi.mocked(measurePageSharpness).mockReset().mockReturnValue(null);
  vi.mocked(extractScan).mockClear();
  vi.mocked(loadImageFromFile).mockReset().mockResolvedValue({
    naturalWidth: 800,
    naturalHeight: 1100,
    width: 800,
    height: 1100,
  } as HTMLImageElement);
  vi.mocked(buildPdfFile).mockImplementation(async (_pages, filename) => {
    const name = filename.toLowerCase().endsWith(".pdf") ? filename : `${filename}.pdf`;
    return new File(["%PDF-1.4 mock"], name, { type: "application/pdf" });
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function photo(name: string): File {
  return new File(["img"], name, { type: "image/jpeg" });
}

async function shoot(name = "p1.jpg") {
  const input = screen.getByLabelText("Camera photo input") as HTMLInputElement;
  fireEvent.change(input, { target: { files: [photo(name)] } });
  await screen.findByText(/^Review page \d+$/);
}

describe("PhoneScanner", () => {
  it("scans multiple pages, reviews filters, manages pages and uploads ONE pdf", async () => {
    const onUpload = vi.fn();
    const onCancel = vi.fn();
    render(<PhoneScanner onCancel={onCancel} onUpload={onUpload} />);

    await waitFor(() => expect(loadOpenCv).toHaveBeenCalled());
    expect(screen.getByText("Scan pages")).toBeInTheDocument();

    // Page 1: capture -> review -> filter -> keep & next
    await shoot("page1.jpg");
    expect(detectCorners).toHaveBeenCalled();
    await screen.findByAltText("Scanned page preview");
    const bwBtn = screen.getByRole("button", { name: "B&W" });
    fireEvent.click(bwBtn);
    expect(bwBtn).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: /Rotate/ }));
    fireEvent.click(screen.getByRole("button", { name: "Keep & next page" }));

    // Back on capture for page 2
    expect(screen.getByRole("button", { name: "Take next photo (page 2)" })).toBeInTheDocument();

    // Page 1 kept (1) + 2 from gallery multi-pick -> 3 pages in manager
    const gallery = screen.getByLabelText("Gallery photo input") as HTMLInputElement;
    fireEvent.change(gallery, { target: { files: [photo("a.jpg"), photo("b.jpg")] } });
    await screen.findByRole("heading", { name: "Pages (3)" });
    expect(screen.getByRole("button", { name: "Create PDF & upload (3 pages)" })).toBeInTheDocument();

    // Reorder buttons behave at boundaries
    expect(screen.getByRole("button", { name: "Move page 1 earlier" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Move page 3 later" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Move page 3 earlier" }));

    // Rotate page 1 in list
    fireEvent.click(screen.getByRole("button", { name: "Rotate page 1" }));

    // Delete page 1 -> 2 pages left
    fireEvent.click(screen.getByRole("button", { name: "Delete page 1" }));
    expect(screen.getByRole("heading", { name: "Pages (2)" })).toBeInTheDocument();

    // Add a page from camera -> review -> pages pill commits into manager
    fireEvent.click(screen.getByRole("button", { name: "+ Camera" }));
    await shoot("page3.jpg");
    fireEvent.click(screen.getByRole("button", { name: "Pages (3)" }));
    await screen.findByRole("heading", { name: "Pages (3)" });

    // Edit page 1 (corners mode + keyboard nudge + save)
    fireEvent.click(screen.getByRole("button", { name: "Edit page 1" }));
    await screen.findByRole("heading", { name: "Edit page 1" });
    fireEvent.click(screen.getByRole("button", { name: "Edit corners" }));
    const tlHandle = screen.getByRole("button", { name: "Top left corner" });
    fireEvent.keyDown(tlHandle, { key: "ArrowRight" });
    fireEvent.keyDown(tlHandle, { key: "ArrowDown", shiftKey: true });
    fireEvent.click(screen.getByRole("button", { name: "Done adjusting" }));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByRole("heading", { name: "Pages (3)" });

    // Filename + submit -> exactly one PDF File passed to onUpload
    const nameInput = screen.getByLabelText("PDF file name") as HTMLInputElement;
    fireEvent.change(nameInput, { target: { value: "Meine Belege" } });
    expect(buildPdfFile).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Create PDF & upload (3 pages)" }));

    await waitFor(() => expect(onUpload).toHaveBeenCalledTimes(1));
    expect(buildPdfFile).toHaveBeenCalledTimes(1);
    expect(vi.mocked(buildPdfFile).mock.calls[0][0]).toHaveLength(3);
    expect(vi.mocked(buildPdfFile).mock.calls[0][1]).toBe("Meine Belege");
    const files = onUpload.mock.calls[0][0] as File[];
    expect(files).toHaveLength(1);
    expect(files[0].type).toBe("application/pdf");
    expect(files[0].name).toBe("Meine Belege.pdf");
    expect(onCancel).not.toHaveBeenCalled();
  });

  it("enforces 40 MB upload limit with a visible error and keeps pages editable", async () => {
    const onUpload = vi.fn();
    vi.mocked(buildPdfFile).mockResolvedValueOnce(
      new File([new Uint8Array(41 * 1024 * 1024)], "big.pdf", { type: "application/pdf" }),
    );
    render(<PhoneScanner onCancel={() => {}} onUpload={onUpload} />);
    await shoot();
    fireEvent.click(screen.getByRole("button", { name: "Pages (1)" }));
    await screen.findByRole("heading", { name: "Pages (1)" });
    fireEvent.click(screen.getByRole("button", { name: "Create PDF & upload (1 page)" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/40 MB upload limit/);
    expect(onUpload).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Create PDF & upload (1 page)" })).toBeEnabled();
  });

  it("close button calls onCancel without uploading", () => {
    const onCancel = vi.fn();
    const onUpload = vi.fn();
    const { container } = render(<PhoneScanner onCancel={onCancel} onUpload={onUpload} />);
    const dialog = container.querySelector("dialog")!;
    expect(dialog.open).toBe(true);
    expect(within(dialog).getByRole("button", { name: "Close scanner" })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Close scanner" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onUpload).not.toHaveBeenCalled();
  });

  it("runs extractScan on review preview once OpenCV is loaded", async () => {
    render(<PhoneScanner onCancel={() => {}} onUpload={() => {}} />);
    await shoot();
    await waitFor(() => expect(extractScan).toHaveBeenCalled());
  });
});

describe("PhoneScanner live viewfinder overlay and auto-capture", () => {
  it("draws live boundary overlay and auto-captures after stable hold, then respects Auto: Off", async () => {
    vi.useFakeTimers();
    const origSecure = Object.getOwnPropertyDescriptor(window, "isSecureContext");
    const origMedia = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");
    Object.defineProperty(window, "isSecureContext", { value: true, configurable: true });
    const fakeTrack = { stop: vi.fn() };
    Object.defineProperty(navigator, "mediaDevices", {
      value: { getUserMedia: vi.fn(async () => ({ getTracks: () => [fakeTrack] })) },
      configurable: true,
    });
    const rwDesc = Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, "readyState");
    const vwDesc = Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, "videoWidth");
    const vhDesc = Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, "videoHeight");
    Object.defineProperty(HTMLVideoElement.prototype, "readyState", { get: () => 2, configurable: true });
    Object.defineProperty(HTMLVideoElement.prototype, "videoWidth", { get: () => 1280, configurable: true });
    Object.defineProperty(HTMLVideoElement.prototype, "videoHeight", { get: () => 960, configurable: true });

    try {
      render(<PhoneScanner onCancel={() => {}} onUpload={() => {}} />);
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(600);
      });

      // Overlay polygon is drawn for detected live corners
      expect(document.querySelector(".scan-live-svg polygon")).not.toBeNull();
      expect(screen.getByTestId("live-status").textContent).toMatch(/Page found/);
      expect(screen.getByRole("button", { name: "Auto: On" })).toHaveAttribute("aria-pressed", "true");

      // Advance past 2.5s cooldown + 0.9s stability hold -> auto-captures into Review with pre-crop
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3500);
      });
      expect(screen.getByRole("heading", { name: "Review page 1" })).toBeInTheDocument();
      expect(fakeTrack.stop).toHaveBeenCalled();

      // Keep page and return to capture; turn Auto off -> never auto-captures even after 10s
      fireEvent.click(screen.getByRole("button", { name: "Keep & next page" }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
      fireEvent.click(screen.getByRole("button", { name: "Auto: On" }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(screen.getByText("Scan pages")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Auto: Off" })).toBeInTheDocument();
      // Manual shutter still captures using live-smoothed corners
      fireEvent.click(screen.getByRole("button", { name: "Take photo" }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
      expect(screen.getByRole("heading", { name: "Review page 2" })).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
      if (origSecure) Object.defineProperty(window, "isSecureContext", origSecure);
      else delete (window as unknown as Record<string, unknown>).isSecureContext;
      if (origMedia) Object.defineProperty(navigator, "mediaDevices", origMedia);
      else delete (navigator as unknown as Record<string, unknown>).mediaDevices;
      if (rwDesc) Object.defineProperty(HTMLVideoElement.prototype, "readyState", rwDesc);
      if (vwDesc) Object.defineProperty(HTMLVideoElement.prototype, "videoWidth", vwDesc);
      else delete (HTMLVideoElement.prototype as unknown as Record<string, unknown>).videoWidth;
      if (vhDesc) Object.defineProperty(HTMLVideoElement.prototype, "videoHeight", vhDesc);
      else delete (HTMLVideoElement.prototype as unknown as Record<string, unknown>).videoHeight;
    }
  });
});

interface LiveHarnessOptions {
  vw?: number;
  vh?: number;
  caps?: Record<string, unknown>;
  applyImpl?: (c: unknown) => Promise<void>;
}

function setupLiveHarness(opts: LiveHarnessOptions = {}) {
  const origSecure = Object.getOwnPropertyDescriptor(window, "isSecureContext");
  const origMedia = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");
  const rwDesc = Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, "readyState");
  const vwDesc = Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, "videoWidth");
  const vhDesc = Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, "videoHeight");

  let vw = opts.vw ?? 1280;
  let vh = opts.vh ?? 960;
  Object.defineProperty(window, "isSecureContext", { value: true, configurable: true });
  const caps = opts.caps ?? {};
  const applyConstraints = vi.fn(opts.applyImpl ?? (async () => undefined));
  const track = {
    stop: vi.fn(),
    getCapabilities: vi.fn(() => caps),
    getSettings: vi.fn(() => ({})),
    applyConstraints,
  };
  const stream = {
    getVideoTracks: () => [track],
    getTracks: () => [track],
  };
  const getUserMedia = vi.fn<(constraints?: unknown) => Promise<typeof stream>>(async () => stream);
  Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia }, configurable: true });
  Object.defineProperty(HTMLVideoElement.prototype, "readyState", { get: () => 2, configurable: true });
  Object.defineProperty(HTMLVideoElement.prototype, "videoWidth", { get: () => vw, configurable: true });
  Object.defineProperty(HTMLVideoElement.prototype, "videoHeight", { get: () => vh, configurable: true });

  return {
    track,
    stream,
    getUserMedia,
    setVideoSize(w: number, h: number) {
      vw = w;
      vh = h;
    },
    cleanup() {
      if (origSecure) Object.defineProperty(window, "isSecureContext", origSecure);
      else delete (window as unknown as Record<string, unknown>).isSecureContext;
      if (origMedia) Object.defineProperty(navigator, "mediaDevices", origMedia);
      else delete (navigator as unknown as Record<string, unknown>).mediaDevices;
      if (rwDesc) Object.defineProperty(HTMLVideoElement.prototype, "readyState", rwDesc);
      if (vwDesc) Object.defineProperty(HTMLVideoElement.prototype, "videoWidth", vwDesc);
      else delete (HTMLVideoElement.prototype as unknown as Record<string, unknown>).videoWidth;
      if (vhDesc) Object.defineProperty(HTMLVideoElement.prototype, "videoHeight", vhDesc);
      else delete (HTMLVideoElement.prototype as unknown as Record<string, unknown>).videoHeight;
    },
  };
}

function mockVideoBox(rect: { left: number; top: number; width: number; height: number }) {
  vi.spyOn(HTMLVideoElement.prototype, "getBoundingClientRect").mockReturnValue({
    ...rect,
    right: rect.left + rect.width,
    bottom: rect.top + rect.height,
    x: rect.left,
    y: rect.top,
    toJSON() {
      return {};
    },
  } as DOMRect);
}

function stubCanvas2d() {
  const drawImage = vi.fn();
  vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue({
    drawImage,
  } as unknown as CanvasRenderingContext2D);
  return drawImage;
}

async function flushAsyncWork() {
  await act(async () => {
    for (let i = 0; i < 6; i++) await Promise.resolve();
  });
}

async function renderLiveScanner(onCancel = vi.fn(), onUpload = vi.fn()) {
  const utils = render(<PhoneScanner onCancel={onCancel} onUpload={onUpload} />);
  await screen.findByRole("button", { name: "Take photo" });
  await flushAsyncWork();
  return { ...utils, onCancel, onUpload };
}

describe("PhoneScanner focus controls (tasks 3.4)", () => {
  let harness: ReturnType<typeof setupLiveHarness> | null = null;
  afterEach(() => {
    harness?.cleanup();
    harness = null;
  });

  it("applies continuous AF on open without getUserMedia focus fields, and skips AF on plain track", async () => {
    harness = setupLiveHarness({ caps: { focusMode: ["continuous"], pointsOfInterest: true } });
    const { unmount } = await renderLiveScanner();

    expect(harness.getUserMedia).toHaveBeenCalledTimes(1);
    const gumArg = harness.getUserMedia.mock.calls[0][0] as { video: Record<string, unknown> };
    expect(gumArg.video).not.toHaveProperty("focusMode");
    expect(gumArg.video).not.toHaveProperty("focusDistance");
    expect(harness.track.applyConstraints).toHaveBeenCalledWith({ focusMode: "continuous" });
    await waitFor(() =>
      expect(screen.getByTestId("focus-status")).toHaveTextContent("Sharp"),
    );
    expect(screen.getByTestId("focus-status")).toHaveAttribute("data-state", "focused");
    expect(screen.queryByRole("button", { name: "AF" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "MF" })).not.toBeInTheDocument();
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    expect(screen.getByTestId("live-status").textContent).toBeTruthy();
    unmount();
    expect(harness.track.stop).toHaveBeenCalled();
    harness.cleanup();
    harness = null;
  });

  it("omits focus chip and controls on tracks with no focus capabilities and does nothing on tap", async () => {
    harness = setupLiveHarness({ caps: {} });
    await renderLiveScanner();

    expect(screen.queryByTestId("focus-status")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "AF" })).not.toBeInTheDocument();
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();

    mockVideoBox({ left: 0, top: 0, width: 400, height: 300 });
    const media = document.querySelector(".scan-vf-media")!;
    harness.track.applyConstraints.mockClear();
    fireEvent.click(media, { clientX: 200, clientY: 150 });
    expect(harness.track.applyConstraints).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Take photo" }));
    await screen.findByRole("heading", { name: "Review page 1" });
  });

  it("maps letterboxed and pillarboxed taps to normalized POI coordinates and ignores bars/non-primary taps", async () => {
    harness = setupLiveHarness({
      vw: 200,
      vh: 200,
      caps: { focusMode: ["continuous", "single-shot"], pointsOfInterest: true },
    });
    await renderLiveScanner();
    mockVideoBox({ left: 0, top: 0, width: 400, height: 300 });
    const media = document.querySelector(".scan-vf-media")!;
    harness.track.applyConstraints.mockClear();

    // Pillarbox: visible rect x in [50, 350], width 300, y in [0, 300]. Tap (125, 240) -> (0.25, 0.8).
    fireEvent.click(media, { clientX: 125, clientY: 240, button: 0 });
    expect(harness.track.applyConstraints).toHaveBeenCalledTimes(1);
    expect(harness.track.applyConstraints).toHaveBeenLastCalledWith({
      focusMode: "continuous",
      pointsOfInterest: [{ x: 0.25, y: 0.8 }],
    });
    expect(screen.getByTestId("focus-status")).toHaveTextContent("Focus…");
    expect(screen.getByTestId("focus-status")).toHaveAttribute("data-state", "focusing");

    // Pillarbox bar tap (x=20 < offX=50) and non-primary click are ignored.
    fireEvent.click(media, { clientX: 20, clientY: 240, button: 0 });
    fireEvent.click(media, { clientX: 125, clientY: 240, button: 2 });
    expect(harness.track.applyConstraints).toHaveBeenCalledTimes(1);

    // Letterbox: video 800x400 in 400x300 -> dispW 400, dispH 200, offY 50. Tap (320, 170) -> (0.8, 0.6).
    harness.setVideoSize(800, 400);
    fireEvent.click(media, { clientX: 320, clientY: 170, button: 0 });
    expect(harness.track.applyConstraints).toHaveBeenLastCalledWith({
      focusMode: "continuous",
      pointsOfInterest: [{ x: 0.8, y: 0.6 }],
    });
    // Letterbox bar tap (y=10 < offY=50) ignored.
    fireEvent.click(media, { clientX: 320, clientY: 10, button: 0 });
    expect(harness.track.applyConstraints).toHaveBeenCalledTimes(2);
  });

  it("shows Focus… transient chip on tap and returns to steady Sharp state after timer", async () => {
    harness = setupLiveHarness({
      caps: { focusMode: ["continuous"], pointsOfInterest: true },
    });
    await renderLiveScanner();
    mockVideoBox({ left: 0, top: 0, width: 400, height: 300 });
    const chip = screen.getByTestId("focus-status");
    expect(chip).toHaveTextContent("Sharp");

    fireEvent.click(document.querySelector(".scan-vf-media")!, { clientX: 200, clientY: 150 });
    expect(chip).toHaveTextContent("Focus…");
    await waitFor(() => expect(chip).toHaveTextContent("Sharp"), { timeout: 2000 });
    expect(chip).toHaveAttribute("data-state", "focused");
  }, 5000);

  it("falls back to single-shot or continuous re-arm on tap when pointsOfInterest absent", async () => {
    harness = setupLiveHarness({
      caps: { focusMode: ["continuous", "single-shot"] },
    });
    await renderLiveScanner();
    mockVideoBox({ left: 0, top: 0, width: 400, height: 300 });
    const media = document.querySelector(".scan-vf-media")!;
    harness.track.applyConstraints.mockClear();

    fireEvent.click(media, { clientX: 200, clientY: 150 });
    expect(harness.track.applyConstraints).toHaveBeenLastCalledWith({ focusMode: "single-shot" });
    expect(harness.track.applyConstraints).toHaveBeenCalledTimes(1);
  });

  it("re-arms continuous focus on tap when only continuous is supported", async () => {
    harness = setupLiveHarness({ caps: { focusMode: ["continuous"] } });
    await renderLiveScanner();
    mockVideoBox({ left: 0, top: 0, width: 400, height: 300 });
    const media = document.querySelector(".scan-vf-media")!;
    harness.track.applyConstraints.mockClear();

    fireEvent.click(media, { clientX: 200, clientY: 150 });
    expect(harness.track.applyConstraints).toHaveBeenLastCalledWith({ focusMode: "continuous" });
  });

  it("hides AF/MF and slider on iOS-WebKit-like continuous-only track (even with partial focusDistance)", async () => {
    harness = setupLiveHarness({
      caps: { focusMode: ["continuous"], focusDistance: { min: 0, max: 1 } },
    });
    await renderLiveScanner();

    expect(screen.queryByRole("button", { name: "AF" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "MF" })).not.toBeInTheDocument();
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Auto: On" })).toBeInTheDocument();
  });

  it("toggles AF/MF, maps slider positions via capability min/max/step without stream restart, and releases on AF", async () => {
    const range = { min: 0.12, max: 8.4, step: 0.03 };
    harness = setupLiveHarness({
      caps: { focusMode: ["continuous", "manual"], focusDistance: range },
    });
    await renderLiveScanner();

    const afBtn = screen.getByRole("button", { name: "AF" });
    expect(afBtn).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    harness.track.applyConstraints.mockClear();

    fireEvent.click(afBtn);
    const mfBtn = screen.getByRole("button", { name: "MF" });
    expect(mfBtn).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("focus-status")).toHaveTextContent("Manual");
    expect(screen.getByTestId("focus-status")).toHaveAttribute("data-state", "manual");
    const slider = screen.getByRole("slider", { name: /focus distance/i });
    expect(slider).toHaveAttribute("min", "0");
    expect(slider).toHaveAttribute("max", "1000");
    expect(harness.track.applyConstraints).toHaveBeenLastCalledWith({
      focusMode: "manual",
      focusDistance: sliderToDistance(500, range),
    });

    fireEvent.change(slider, { target: { value: "750" } });
    expect(harness.track.applyConstraints).toHaveBeenLastCalledWith({
      focusMode: "manual",
      focusDistance: sliderToDistance(750, range),
    });
    expect((slider as HTMLInputElement).value).toBe("750");
    expect(harness.getUserMedia).toHaveBeenCalledTimes(1);
    expect(harness.track.stop).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "MF" }));
    expect(screen.getByRole("button", { name: "AF" })).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    expect(harness.track.applyConstraints).toHaveBeenLastCalledWith({ focusMode: "continuous" });
    expect(harness.track.applyConstraints).toHaveBeenLastCalledWith({
      focusMode: "continuous",
    });
  });

  it("handles applyConstraints rejections on open, tap and slider non-fatally with working shutter", async () => {
    const range = { min: 0, max: 1, step: 0.05 };
    harness = setupLiveHarness({
      caps: { focusMode: ["continuous", "manual"], focusDistance: range, pointsOfInterest: true },
      applyImpl: async () => {
        throw new Error("OverconstrainedError");
      },
    });
    await renderLiveScanner();
    await flushAsyncWork();

    mockVideoBox({ left: 0, top: 0, width: 400, height: 300 });
    fireEvent.click(document.querySelector(".scan-vf-media")!, { clientX: 200, clientY: 150 });
    fireEvent.click(screen.getByRole("button", { name: "AF" }));
    fireEvent.change(screen.getByRole("slider", { name: /focus distance/i }), {
      target: { value: "600" },
    });
    await waitFor(() => expect(screen.getByTestId("focus-status")).toHaveTextContent("Focus error"));
    expect(screen.getByRole("slider", { name: /focus distance/i })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Take photo" }));
    await screen.findByRole("heading", { name: "Review page 1" });
  });

  it("resets manual focus lock on capture into review and Retake and stops tracks on close/unmount", async () => {
    const range = { min: 0, max: 1, step: 0.05 };
    harness = setupLiveHarness({
      caps: { focusMode: ["continuous", "manual"], focusDistance: range },
    });
    const onCancel = vi.fn();
    const { unmount } = await renderLiveScanner(onCancel);

    fireEvent.click(screen.getByRole("button", { name: "AF" }));
    expect(screen.getByRole("slider", { name: /focus distance/i })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Take photo" }));
    await screen.findByRole("heading", { name: "Review page 1" });
    expect(harness.track.stop).toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Retake" }));
    await screen.findByRole("button", { name: "Take photo" });
    await flushAsyncWork();
    expect(screen.getByRole("button", { name: "AF" })).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "AF" }));
    expect(screen.getByRole("slider", { name: /focus distance/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Camera app" }));
    await screen.findByRole("button", { name: "Use in-app live camera" });
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Use in-app live camera" }));
    await screen.findByRole("button", { name: "Take photo" });
    await flushAsyncWork();
    expect(screen.getByRole("button", { name: "AF" })).toHaveAttribute("aria-pressed", "false");

    harness.track.stop.mockClear();
    fireEvent.click(screen.getByRole("button", { name: "Close scanner" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
    unmount();
    expect(harness.track.stop).toHaveBeenCalled();
  });
});

describe("PhoneScanner still capture, sharpness gate and blur hint (tasks 4.4)", () => {
  let harness: ReturnType<typeof setupLiveHarness> | null = null;
  afterEach(() => {
    vi.useRealTimers();
    harness?.cleanup();
    harness = null;
  });

  it("uses ImageCapture.takePhoto still as capture source for manual shutter when defined", async () => {
    const blob = new Blob(["still"], { type: "image/jpeg" });
    const takePhoto = vi.fn(async () => blob);
    class FakeImageCapture {
      takePhoto = takePhoto;
    }
    vi.stubGlobal("ImageCapture", FakeImageCapture);
    stubCanvas2d();
    vi.mocked(loadImageFromFile).mockResolvedValue({
      naturalWidth: 3000,
      naturalHeight: 2400,
      width: 3000,
      height: 2400,
    } as HTMLImageElement);
    harness = setupLiveHarness({ vw: 1280, vh: 960, caps: { focusMode: ["continuous"] } });
    await renderLiveScanner();

    fireEvent.click(screen.getByRole("button", { name: "Take photo" }));
    await screen.findByRole("heading", { name: "Review page 1" });
    expect(takePhoto).toHaveBeenCalledTimes(1);
    expect(vi.mocked(loadImageFromFile)).toHaveBeenCalledWith(blob);
    await waitFor(() => expect(vi.mocked(extractScan).mock.calls.length).toBeGreaterThan(0));
    const lastCall = vi.mocked(extractScan).mock.calls.at(-1)!;
    const source = lastCall[1] as HTMLCanvasElement;
    // 3000x2400 capped to SOURCE_MAX_EDGE 2400 -> 2400x1920.
    expect(source.width).toBe(2400);
    expect(source.height).toBe(1920);
  });

  it("uses ImageCapture.takePhoto for auto-capture when defined", async () => {
    vi.useFakeTimers();
    const blob = new Blob(["auto-still"], { type: "image/jpeg" });
    const takePhoto = vi.fn(async () => blob);
    class FakeImageCapture {
      takePhoto = takePhoto;
    }
    vi.stubGlobal("ImageCapture", FakeImageCapture);
    stubCanvas2d();
    vi.mocked(loadImageFromFile).mockResolvedValue({
      naturalWidth: 3000,
      naturalHeight: 2250,
      width: 3000,
      height: 2250,
    } as HTMLImageElement);
    harness = setupLiveHarness({ vw: 1280, vh: 960, caps: { focusMode: ["continuous"] } });
    render(<PhoneScanner onCancel={vi.fn()} onUpload={vi.fn()} />);
    await flushAsyncWork();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(4500);
    });
    await flushAsyncWork();
    expect(screen.getByRole("heading", { name: "Review page 1" })).toBeInTheDocument();
    expect(takePhoto).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000);
    });
    expect(takePhoto).toHaveBeenCalledTimes(1);
  });

  it("falls back to live preview canvas when ImageCapture undefined and when takePhoto rejects", async () => {
    stubCanvas2d();
    harness = setupLiveHarness({ vw: 1280, vh: 960, caps: { focusMode: ["continuous"] } });
    await renderLiveScanner();
    vi.mocked(loadImageFromFile).mockClear();

    // ImageCapture undefined -> preview fallback (video 1280x960 -> source 1280x960).
    fireEvent.click(screen.getByRole("button", { name: "Take photo" }));
    await screen.findByRole("heading", { name: "Review page 1" });
    expect(vi.mocked(loadImageFromFile)).not.toHaveBeenCalled();
    await waitFor(() => expect(vi.mocked(extractScan).mock.calls.length).toBeGreaterThan(0));
    expect((vi.mocked(extractScan).mock.calls.at(-1)![1] as HTMLCanvasElement).width).toBe(1280);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    // Retake and force ImageCapture.takePhoto rejection -> preview fallback still works.
    fireEvent.click(screen.getByRole("button", { name: "Retake" }));
    await screen.findByRole("button", { name: "Take photo" });
    const takePhoto = vi.fn(async () => {
      throw new Error("takePhoto failed");
    });
    class RejectingImageCapture {
      takePhoto = takePhoto;
    }
    vi.stubGlobal("ImageCapture", RejectingImageCapture);
    vi.mocked(extractScan).mockClear();
    vi.mocked(loadImageFromFile).mockClear();

    fireEvent.click(screen.getByRole("button", { name: "Take photo" }));
    await screen.findByRole("heading", { name: "Review page 1" });
    expect(takePhoto).toHaveBeenCalledTimes(1);
    expect(vi.mocked(loadImageFromFile)).not.toHaveBeenCalled();
    await waitFor(() => expect(vi.mocked(extractScan).mock.calls.length).toBeGreaterThan(0));
    expect((vi.mocked(extractScan).mock.calls.at(-1)![1] as HTMLCanvasElement).width).toBe(1280);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("holds auto-capture while sharpness unconverged past 3.5s and 3s settle window, then fires once when settled", async () => {
    vi.useFakeTimers();
    const takePhoto = vi.fn(async () => new Blob(["still"], { type: "image/jpeg" }));
    class FakeImageCapture {
      takePhoto = takePhoto;
    }
    vi.stubGlobal("ImageCapture", FakeImageCapture);
    stubCanvas2d();
    harness = setupLiveHarness({ caps: {} });
    render(<PhoneScanner onCancel={vi.fn()} onUpload={vi.fn()} />);
    await flushAsyncWork();

    // Unstable rising sharpness (all above floor 100, but spread > 8%) never converges.
    const rising = [110, 140, 170, 200, 230, 260];
    let idx = 0;
    vi.mocked(measurePageSharpness).mockImplementation(() => rising[idx++ % rising.length]);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(7000);
    });
    await flushAsyncWork();
    expect(screen.queryByRole("heading", { name: /Review page/ })).not.toBeInTheDocument();
    expect(screen.getByText("Scan pages")).toBeInTheDocument();
    expect(takePhoto).not.toHaveBeenCalled();

    // Settled sharp plateau converges after clean trailing window forms, fires exactly once.
    vi.mocked(measurePageSharpness).mockReturnValue(300);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    await flushAsyncWork();
    expect(screen.getByRole("heading", { name: "Review page 1" })).toBeInTheDocument();
    expect(takePhoto).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000);
    });
    await flushAsyncWork();
    expect(takePhoto).toHaveBeenCalledTimes(1);
    expect(screen.getAllByRole("heading", { name: "Review page 1" })).toHaveLength(1);
  });

  it("manual shutter fires immediately on blurry page with blur hint and working Retake / Keep & next page", async () => {
    vi.mocked(measurePageSharpness).mockReturnValue(40);
    harness = setupLiveHarness({ caps: { focusMode: ["continuous"] } });
    await renderLiveScanner();

    fireEvent.click(screen.getByRole("button", { name: "Take photo" }));
    await screen.findByRole("heading", { name: "Review page 1" });
    const hint = screen.getByRole("status");
    expect(hint).toHaveClass("scan-blur-hint");
    expect(hint).toHaveTextContent(/out of focus/i);

    // Exactly one Retake and one Keep & next page button (no duplicates from hint).
    expect(screen.getAllByRole("button", { name: "Retake" })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "Keep & next page" })).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: "Retake" }));
    await screen.findByRole("button", { name: "Take photo" });
    expect(screen.queryByText(/out of focus/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Take photo" }));
    await screen.findByRole("heading", { name: "Review page 1" });
    expect(screen.getByText(/out of focus/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Keep & next page" }));
    await screen.findByRole("button", { name: "Pages (1)" });
    expect(screen.queryByText(/out of focus/i)).not.toBeInTheDocument();
  });

  it("hides blur hint for sharp captures, null measurement, native camera/gallery imports and page edits", async () => {
    vi.mocked(measurePageSharpness).mockReturnValue(500);
    harness = setupLiveHarness({ caps: {} });
    await renderLiveScanner();

    // Sharp live capture: no hint.
    fireEvent.click(screen.getByRole("button", { name: "Take photo" }));
    await screen.findByRole("heading", { name: "Review page 1" });
    expect(screen.queryByText(/out of focus/i)).not.toBeInTheDocument();

    // Null measurement live capture: no hint.
    vi.mocked(measurePageSharpness).mockReturnValue(null);
    fireEvent.click(screen.getByRole("button", { name: "Retake" }));
    await screen.findByRole("button", { name: "Take photo" });
    fireEvent.click(screen.getByRole("button", { name: "Take photo" }));
    await screen.findByRole("heading", { name: "Review page 1" });
    expect(screen.queryByText(/out of focus/i)).not.toBeInTheDocument();

    // Keep page 1, then native camera file import: no hint even if sharpness mock is low.
    fireEvent.click(screen.getByRole("button", { name: "Keep & next page" }));
    await screen.findByRole("button", { name: "Pages (1)" });
    vi.mocked(measurePageSharpness).mockReturnValue(40);
    fireEvent.change(screen.getByLabelText("Camera photo input"), {
      target: { files: [photo("native-cam.jpg")] },
    });
    await screen.findByRole("heading", { name: "Review page 2" });
    expect(screen.queryByText(/out of focus/i)).not.toBeInTheDocument();

    // Keep native photo (2 pages), then import single gallery photo -> review without hint.
    fireEvent.click(screen.getByRole("button", { name: "Keep & next page" }));
    await screen.findByRole("button", { name: "Pages (2)" });
    fireEvent.change(screen.getByLabelText("Gallery photo input"), {
      target: { files: [photo("gal.jpg")] },
    });
    await screen.findByRole("heading", { name: "Review page 3" });
    expect(screen.queryByText(/out of focus/i)).not.toBeInTheDocument();

    // Commit and open page-manager edit of an existing page -> editingIndex set -> no hint.
    fireEvent.click(screen.getByRole("button", { name: "Keep & next page" }));
    await screen.findByRole("button", { name: "Pages (3)" });
    fireEvent.click(screen.getByRole("button", { name: "Pages (3)" }));
    await screen.findByRole("heading", { name: "Pages (3)" });
    fireEvent.click(screen.getByRole("button", { name: "Edit page 1" }));
    await screen.findByRole("heading", { name: "Edit page 1" });
    expect(screen.queryByText(/out of focus/i)).not.toBeInTheDocument();
  });
});
