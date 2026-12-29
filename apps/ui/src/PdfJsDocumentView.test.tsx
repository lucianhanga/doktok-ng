import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const mocks = vi.hoisted(() => {
  const calls = {
    renderPages: [] as number[],
    getPages: [] as number[],
    textLayers: 0,
    cancelledTextLayers: 0,
    cancelledRenderTasks: 0,
  };
  let currentPageNo = 1;
  const fakePage = {
    getViewport: ({ scale }: { scale: number }) => ({ width: 400 * scale, height: 800 * scale }),
    render: () => ({
      promise: Promise.resolve(),
      cancel: () => {
        calls.cancelledRenderTasks += 1;
      },
    }),
    streamTextContent: () => ({}),
  };
  const fakeDoc = {
    numPages: 3,
    getPage: async (n: number) => {
      currentPageNo = n;
      calls.getPages.push(n);
      return { ...fakePage, pageNo: currentPageNo, render: () => {
        calls.renderPages.push(n);
        return { promise: Promise.resolve(), cancel: () => { calls.cancelledRenderTasks += 1; } };
      } };
    },
    destroy: async () => {},
  };
  const loadingTask = {
    promise: Promise.resolve(fakeDoc),
    destroy: async () => {},
  };
  const getDocumentCalls: unknown[] = [];
  function getDocument(params: unknown) {
    getDocumentCalls.push(params);
    return loadingTask;
  }
  class FakeTextLayer {
    opts: { container: HTMLElement };
    constructor(opts: { container: HTMLElement }) {
      this.opts = opts;
      calls.textLayers += 1;
    }
    render() {
      return Promise.resolve();
    }
    cancel() {
      calls.cancelledTextLayers += 1;
    }
  }
  return {
    GlobalWorkerOptions: { workerSrc: "" },
    getDocument,
    FakeTextLayer,
    calls,
    getDocumentCalls,
  };
});

vi.mock("pdfjs-dist", () => ({
  GlobalWorkerOptions: mocks.GlobalWorkerOptions,
  getDocument: mocks.getDocument,
  TextLayer: mocks.FakeTextLayer,
}));

import PdfJsDocumentView, { computeFitScale } from "./PdfJsDocumentView";

beforeEach(() => {
  mocks.calls.renderPages.length = 0;
  mocks.calls.getPages.length = 0;
  mocks.calls.textLayers = 0;
  mocks.getDocumentCalls.length = 0;
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as unknown as CanvasRenderingContext2D);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("computeFitScale fits page width to stage minus padding times zoom", () => {
  expect(computeFitScale(400, 428, 100)).toBeCloseTo(1);
  expect(computeFitScale(400, 428, 200)).toBeCloseTo(2);
  expect(computeFitScale(400, 100, 100)).toBeCloseTo(120 / 400);
});

test("fetches PDF bytes, loads via getDocument with isEvalSupported=false, renders canvas + TextLayer, reacts to page/zoom", async () => {
  const fetchMock = vi.fn(async () => new Response(new ArrayBuffer(16), { status: 200 }));
  vi.stubGlobal("fetch", fetchMock);
  const onReady = vi.fn();
  const onError = vi.fn();

  const { rerender } = render(
    <PdfJsDocumentView url="/api/v1/documents/d1/file" pageNumber={1} zoomPct={100} onReady={onReady} onError={onError} />,
  );

  await waitFor(() => expect(onReady).toHaveBeenCalled());
  expect(fetchMock).toHaveBeenCalledWith("/api/v1/documents/d1/file", expect.objectContaining({ signal: expect.anything() }));
  expect(mocks.getDocumentCalls).toHaveLength(1);
  expect(mocks.getDocumentCalls[0]).toMatchObject({ isEvalSupported: false });
  expect(mocks.calls.getPages).toContain(1);
  expect(mocks.calls.textLayers).toBeGreaterThanOrEqual(1);
  expect(screen.getByLabelText("Page 1")).toBeInTheDocument();
  expect(onError).not.toHaveBeenCalled();

  rerender(<PdfJsDocumentView url="/api/v1/documents/d1/file" pageNumber={2} zoomPct={150} onReady={onReady} onError={onError} />);
  await waitFor(() => expect(mocks.calls.getPages).toContain(2));
  await waitFor(() => expect(mocks.calls.textLayers).toBeGreaterThanOrEqual(2));
});

test("reports onError when PDF fetch fails", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("missing", { status: 404 })));
  const onError = vi.fn();
  render(<PdfJsDocumentView url="/api/v1/documents/d1/file" pageNumber={1} zoomPct={100} onReady={vi.fn()} onError={onError} />);
  await waitFor(() => expect(onError).toHaveBeenCalledTimes(1));
});
