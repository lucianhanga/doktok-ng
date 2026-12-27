import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  detectCorners,
  extractScan,
  loadImageFromFile,
  loadOpenCv,
} from "./documentScan";
import { buildPdfFile } from "./scanPdf";
import { PhoneScanner } from "./PhoneScanner";

vi.mock("./documentScan", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./documentScan")>()),
  loadOpenCv: vi.fn(async () => ({ Mat: class {} })),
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
  vi.mocked(loadImageFromFile).mockResolvedValue({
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
