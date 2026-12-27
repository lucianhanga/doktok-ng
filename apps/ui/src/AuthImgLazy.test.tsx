import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { AuthImg } from "./AuthImg";
import {
  acquireThumbnail,
  clearThumbnailBlobCache,
  releaseThumbnail,
  THUMBNAIL_CACHE_LIMIT,
} from "./authMedia";

const PNG = new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" });

type ObserverInstance = {
  callback: IntersectionObserverCallback;
  options?: IntersectionObserverInit;
  observe: ReturnType<typeof vi.fn>;
  disconnect: ReturnType<typeof vi.fn>;
  unobserve: ReturnType<typeof vi.fn>;
  trigger: (isIntersecting: boolean) => void;
};

let observers: ObserverInstance[] = [];

class MockIntersectionObserver implements IntersectionObserver {
  root: Element | Document | null = null;
  rootMargin: string;
  thresholds: ReadonlyArray<number> = [0];
  private inst: ObserverInstance;
  constructor(callback: IntersectionObserverCallback, options?: IntersectionObserverInit) {
    this.rootMargin = options?.rootMargin ?? "0px";
    this.inst = {
      callback,
      options,
      observe: vi.fn(),
      disconnect: vi.fn(),
      unobserve: vi.fn(),
      trigger: (isIntersecting: boolean) => {
        this.inst.callback(
          [{ isIntersecting, intersectionRatio: isIntersecting ? 1 : 0, target: this.inst.observe.mock.calls[0]?.[0] } as IntersectionObserverEntry],
          this,
        );
      },
    };
    observers.push(this.inst);
  }
  observe(el: Element) { this.inst.observe(el); }
  disconnect() { this.inst.disconnect(); }
  unobserve(el: Element) { this.inst.unobserve(el); }
  takeRecords(): IntersectionObserverEntry[] { return []; }
}

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  observers = [];
  vi.stubGlobal("IntersectionObserver", MockIntersectionObserver);
  fetchMock = vi.fn(async () => new Response(PNG, { status: 200 }));
  vi.stubGlobal("fetch", fetchMock);
  let seq = 0;
  vi.stubGlobal("URL", {
    ...URL,
    createObjectURL: vi.fn(() => `blob:lazy-${++seq}`),
    revokeObjectURL: vi.fn(),
  });
});

afterEach(() => {
  vi.useRealTimers();
  cleanup();
  clearThumbnailBlobCache();
  vi.unstubAllGlobals();
});

test("lazy AuthImg does not fetch until the IntersectionObserver reports near-viewport, then loads once (#899)", async () => {
  render(<AuthImg lazy src="/api/v1/documents/offscreen/thumbnail" alt="Offscreen preview" />);

  expect(fetchMock).not.toHaveBeenCalled();
  expect(observers).toHaveLength(1);
  expect(observers[0].options?.rootMargin).toMatch(/350px/);
  expect(document.querySelector(".auth-img-placeholder")).not.toBeNull();

  await act(async () => {
    observers[0].trigger(true);
  });

  const img = await screen.findByAltText("Offscreen preview");
  expect(img.getAttribute("src")).toMatch(/^blob:lazy-/);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(observers[0].disconnect).toHaveBeenCalled();

  // Re-rendering (like a 4s poll) does not refetch.
  fetchMock.mockClear();
  await act(async () => {
    observers[0]?.trigger(true);
  });
  expect(fetchMock).not.toHaveBeenCalled();
});

test("lazy AuthImg unmounting before intersection disconnects and never fetches (#899)", () => {
  const { unmount } = render(<AuthImg lazy src="/api/v1/documents/never/thumbnail" alt="Never" />);
  unmount();
  expect(fetchMock).not.toHaveBeenCalled();
  expect(observers[0].disconnect).toHaveBeenCalled();
});

test("lazy AuthImg aborts an in-flight fetch shortly after genuine unmount and ignores late resolution (#899)", async () => {
  let resolveFetch!: (res: Response) => void;
  let capturedSignal: AbortSignal | undefined;
  fetchMock.mockImplementation((_url: string, init?: RequestInit) => {
    capturedSignal = init?.signal as AbortSignal | undefined;
    return new Promise<Response>((done) => { resolveFetch = done; });
  });

  render(<AuthImg lazy src="/api/v1/documents/slow/thumbnail" alt="Slow" />);
  await act(async () => { observers[0].trigger(true); });
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
  expect(capturedSignal).toBeDefined();

  vi.useFakeTimers();
  cleanup();
  act(() => { vi.advanceTimersByTime(2000); });
  vi.useRealTimers();
  expect(capturedSignal?.aborted).toBe(true);

  await act(async () => {
    resolveFetch(new Response(PNG, { status: 200 }));
  });
  expect(URL.createObjectURL).not.toHaveBeenCalled();
  expect(screen.queryByAltText("Slow")).not.toBeInTheDocument();
});

test("brief unmount+remount within grace window reuses the pending fetch without aborting (#899)", async () => {
  let resolveFetch!: (res: Response) => void;
  let capturedSignal: AbortSignal | undefined;
  fetchMock.mockImplementation((_url: string, init?: RequestInit) => {
    capturedSignal = init?.signal as AbortSignal | undefined;
    return new Promise<Response>((done) => { resolveFetch = done; });
  });

  const first = render(<AuthImg lazy src="/api/v1/documents/shared-inflight/thumbnail" alt="Shared flight" />);
  await act(async () => { observers[0].trigger(true); });
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
  vi.useFakeTimers();
  first.unmount();
  // Immediate remount before grace timer fires:
  render(<AuthImg lazy src="/api/v1/documents/shared-inflight/thumbnail" alt="Shared flight" />);
  await act(async () => { observers[1].trigger(true); });
  act(() => { vi.advanceTimersByTime(2000); });
  vi.useRealTimers();

  expect(capturedSignal?.aborted).toBe(false);
  expect(fetchMock).toHaveBeenCalledTimes(1);

  await act(async () => { resolveFetch(new Response(PNG, { status: 200 })); });
  await screen.findByAltText("Shared flight");
});

test("lazy AuthImg falls back to eager loading when IntersectionObserver is unavailable (#899)", async () => {
  vi.stubGlobal("IntersectionObserver", undefined);
  render(<AuthImg lazy src="/api/v1/documents/no-io/thumbnail" alt="No IO" />);
  await screen.findByAltText("No IO");
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

test("cached thumbnails are reused across unmount/remount (poll refresh) without refetch or revocation (#899)", async () => {
  const src = "/api/v1/documents/cached/thumbnail";
  const first = render(<AuthImg lazy src={src} alt="Cached" />);
  await act(async () => { observers[0].trigger(true); });
  const firstImg = await screen.findByAltText("Cached");
  const firstUrl = firstImg.getAttribute("src")!;
  expect(fetchMock).toHaveBeenCalledTimes(1);

  first.unmount();
  expect(URL.revokeObjectURL).not.toHaveBeenCalled();

  render(<AuthImg lazy src={src} alt="Cached" />);
  // Once observed in viewport again, the cached blob URL is applied immediately with no new fetch.
  expect(observers).toHaveLength(2);
  await act(async () => { observers[1].trigger(true); });
  const secondImg = screen.getByAltText("Cached");
  expect(secondImg.getAttribute("src")).toBe(firstUrl);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

test("two cards sharing a thumbnail deduplicate in-flight fetch and do not revoke while one still displays it (#899)", async () => {
  let resolveFetch!: (res: Response) => void;
  fetchMock.mockImplementation(() => new Promise<Response>((done) => { resolveFetch = done; }));
  const src = "/api/v1/documents/shared/thumbnail";

  const first = render(<AuthImg lazy src={src} alt="Shared A" />);
  render(<AuthImg lazy src={src} alt="Shared B" />);
  await act(async () => {
    observers.forEach((o) => o.trigger(true));
  });
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));

  await act(async () => {
    resolveFetch(new Response(PNG, { status: 200 }));
  });
  await screen.findByAltText("Shared A");
  expect(screen.getByAltText("Shared B")).toBeInTheDocument();

  first.unmount();
  expect(URL.revokeObjectURL).not.toHaveBeenCalled();
  cleanup();
  expect(URL.revokeObjectURL).not.toHaveBeenCalled();

  clearThumbnailBlobCache();
  expect(URL.revokeObjectURL).toHaveBeenCalledTimes(1);
});

test("bounded cache evicts only unreferenced entries and revokes each URL at most once (#899)", async () => {
  // Keep one pinned entry alive across many other acquisitions.
  const pinnedUrl = await acquireThumbnail("/api/v1/documents/pinned/thumbnail");
  expect(fetchMock).toHaveBeenCalledTimes(1);

  for (let i = 0; i < THUMBNAIL_CACHE_LIMIT + 8; i++) {
    const key = `/api/v1/documents/bulk-${i}/thumbnail`;
    await acquireThumbnail(key);
    releaseThumbnail(key);
  }

  expect(URL.revokeObjectURL).not.toHaveBeenCalledWith(pinnedUrl);
  // Pinned entry still cached: acquire again does not refetch.
  const again = await acquireThumbnail("/api/v1/documents/pinned/thumbnail");
  expect(again).toBe(pinnedUrl);
  releaseThumbnail("/api/v1/documents/pinned/thumbnail");

  // Oldest unpinned entry was evicted -> getCached via re-acquire refetches it.
  const fetchesBefore = fetchMock.mock.calls.length;
  await acquireThumbnail("/api/v1/documents/bulk-0/thumbnail");
  expect(fetchMock.mock.calls.length).toBe(fetchesBefore + 1);
  releaseThumbnail("/api/v1/documents/bulk-0/thumbnail");

  const calls = (URL.revokeObjectURL as ReturnType<typeof vi.fn>).mock.calls;
  const revokedUrls = calls.map(([u]) => u);
  expect(new Set(revokedUrls).size).toBe(revokedUrls.length);

  releaseThumbnail("/api/v1/documents/pinned/thumbnail"); // release second acquire ref
  clearThumbnailBlobCache();
  const afterClear = (URL.revokeObjectURL as ReturnType<typeof vi.fn>).mock.calls.map(([u]) => u);
  expect(new Set(afterClear).size).toBe(afterClear.length);
  expect(afterClear).toContain(pinnedUrl);
});

test("cached AuthImg loads immediately without IntersectionObserver and shares cache with lazy mode (#1085)", async () => {
  const src = "/api/v1/documents/cached-prop/thumbnail";
  const first = render(<AuthImg cached src={src} cacheKey="v1" alt="Immediate thumb" />);
  const firstImg = await screen.findByAltText("Immediate thumb");
  const firstUrl = firstImg.getAttribute("src")!;
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(observers).toHaveLength(0); // no IntersectionObserver created for cached mode

  first.unmount();
  render(<AuthImg lazy src={src} cacheKey="v1" alt="Lazy thumb" />);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  await act(async () => { observers[0].trigger(true); });
  expect(screen.getByAltText("Lazy thumb").getAttribute("src")).toBe(firstUrl);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

test("still-mounted consumer re-attaches after a shared abort instead of staying blank (#1085)", async () => {
  let firstCall = true;
  fetchMock.mockImplementation(() => {
    if (firstCall) {
      firstCall = false;
      return new Promise<Response>(() => {}); // hung in-flight request cleared by cache purge
    }
    return Promise.resolve(new Response(PNG, { status: 200 }));
  });

  render(<AuthImg cached src="/api/v1/documents/abort-survivor/thumbnail" alt="Survivor" />);
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));

  act(() => { clearThumbnailBlobCache(); });

  const img = await screen.findByAltText("Survivor");
  expect(img.getAttribute("src")).toMatch(/^blob:lazy-/);
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

test("transient failure retries inside the loader and updates the component without latching onError (#1085)", async () => {
  vi.useFakeTimers();
  fetchMock
    .mockResolvedValueOnce(new Response("busy", { status: 500 }))
    .mockResolvedValueOnce(new Response("busy", { status: 502 }))
    .mockResolvedValue(new Response(PNG, { status: 200 }));
  const onError = vi.fn();

  render(<AuthImg cached src="/api/v1/documents/flaky/thumbnail" alt="Flaky" onError={onError} />);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(onError).not.toHaveBeenCalled();

  await act(async () => { await vi.advanceTimersByTimeAsync(250); });
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(onError).not.toHaveBeenCalled();

  await act(async () => { await vi.advanceTimersByTimeAsync(750); });
  expect(fetchMock).toHaveBeenCalledTimes(3);
  expect(onError).not.toHaveBeenCalled();

  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(screen.getByAltText("Flaky").getAttribute("src")).toMatch(/^blob:lazy-/);
});

test("404 retries recover and render the thumbnail once generated on the server (#1085)", async () => {
  vi.useFakeTimers();
  let generated = false;
  fetchMock.mockImplementation(async () =>
    generated ? new Response(PNG, { status: 200 }) : new Response(null, { status: 404 }),
  );

  render(<AuthImg cached src="/api/v1/documents/eventually/thumbnail" alt="Eventually" />);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(fetchMock).toHaveBeenCalledTimes(1);

  generated = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(fetchMock).toHaveBeenCalledTimes(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(screen.getByAltText("Eventually").getAttribute("src")).toMatch(/^blob:lazy-/);
});
