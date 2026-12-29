import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { _resetBackLayersForTests } from "./backLayers";
import { QuickSearchPalette } from "./QuickSearchPalette";

const mocks = vi.hoisted(() => ({
  search: vi.fn(),
  fetchMyHistory: vi.fn(),
}));

vi.mock("./api", () => ({
  search: mocks.search,
}));

vi.mock("./historyApi", () => ({
  fetchMyHistory: mocks.fetchMyHistory,
}));

const RECENT = [
  {
    id: "s1",
    query: "recent alpha",
    filters: { category: "legal" },
    result_count: 3,
    created_at: "2026-12-20T10:00:00Z",
  },
  {
    id: "s2",
    query: "recent beta",
    filters: {},
    result_count: 1,
    created_at: "2026-12-19T10:00:00Z",
  },
];

const HITS = [
  {
    document_id: "doc-1",
    chunk_id: "c1",
    original_filename: "invoice-march.pdf",
    title: "March Invoice",
    page_start: 1,
    page_end: 1,
    snippet: "total 42",
    score: 0.9,
  },
  {
    document_id: "doc-2",
    chunk_id: "c2",
    original_filename: "contract.pdf",
    title: "Lease Contract",
    page_start: 1,
    page_end: 2,
    snippet: "renewal",
    score: 0.8,
  },
];

function renderPalette(overrides?: Partial<Parameters<typeof QuickSearchPalette>[0]>) {
  const props: Parameters<typeof QuickSearchPalette>[0] = {
    open: true,
    onClose: vi.fn(),
    onOpenDocument: vi.fn(),
    onRerunSavedSearch: vi.fn(),
    onNavigate: vi.fn(),
    ...overrides,
  };
  return { ...render(<QuickSearchPalette {...props} />), props };
}

beforeEach(() => {
  _resetBackLayersForTests();
  window.history.replaceState(null, "", "#/overview");
  mocks.search.mockReset();
  mocks.fetchMyHistory.mockReset();
  mocks.fetchMyHistory.mockResolvedValue({
    searches: RECENT,
    recent_documents: [],
    recent_threads: [],
  });
  mocks.search.mockResolvedValue(HITS);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  _resetBackLayersForTests();
  window.history.replaceState(null, "", "#/overview");
});

describe("QuickSearchPalette", () => {
  test("renders nothing when closed, dialog aria and lazy history only when opened", async () => {
    const props = renderPalette({ open: false });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(mocks.fetchMyHistory).not.toHaveBeenCalled();
    props.rerender(
      <QuickSearchPalette
        open={true}
        onClose={props.props.onClose}
        onOpenDocument={props.props.onOpenDocument}
        onRerunSavedSearch={props.props.onRerunSavedSearch}
        onNavigate={props.props.onNavigate}
      />,
    );
    const dialog = screen.getByRole("dialog", { name: "Quick search" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    const input = screen.getByRole("combobox");
    await waitFor(() => expect(input).toHaveFocus());
    expect(mocks.fetchMyHistory).toHaveBeenCalledTimes(1);
    expect(await screen.findByText("recent alpha")).toBeInTheDocument();
  });

  test("Esc closes, backdrop click closes, inside click does not, and focus returns on close", async () => {
    const trigger = document.createElement("button");
    trigger.textContent = "trigger";
    document.body.appendChild(trigger);
    trigger.focus();

    function Controlled() {
      const [open, setOpen] = React.useState(true);
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            reopen
          </button>
          <QuickSearchPalette
            open={open}
            onClose={() => setOpen(false)}
            onOpenDocument={vi.fn()}
            onRerunSavedSearch={vi.fn()}
            onNavigate={vi.fn()}
          />
        </>
      );
    }
    render(<Controlled />);
    const input = await screen.findByRole("combobox");
    await waitFor(() => expect(input).toHaveFocus());

    fireEvent.click(document.querySelector(".qs-panel") as HTMLElement);
    expect(screen.getByRole("dialog", { name: "Quick search" })).toBeInTheDocument();

    fireEvent.keyDown(input, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Quick search" })).toBeNull());
    expect(trigger).toHaveFocus();

    fireEvent.click(screen.getByRole("button", { name: "reopen" }));
    await screen.findByRole("dialog", { name: "Quick search" });
    fireEvent.click(document.querySelector(".qs-backdrop") as HTMLElement);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    trigger.remove();
  });

  test("useBackLayer hardware Back closes palette before navigation", async () => {
    function Controlled() {
      const [open, setOpen] = React.useState(true);
      return (
        <QuickSearchPalette
          open={open}
          onClose={() => setOpen(false)}
          onOpenDocument={vi.fn()}
          onRerunSavedSearch={vi.fn()}
          onNavigate={vi.fn()}
        />
      );
    }
    render(<Controlled />);
    await screen.findByRole("dialog", { name: "Quick search" });
    expect(window.history.state?.doktokLayer).toBeTruthy();
    window.history.back();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(window.location.hash).toBe("#/overview");
  });

  test("debounced search passes record:false, arrow keys and Enter open active doc", async () => {
    vi.useFakeTimers();
    const onOpenDocument = vi.fn();
    const onClose = vi.fn();
    renderPalette({ onOpenDocument, onClose });

    fireEvent.change(screen.getByRole("combobox"), { target: { value: "invoice" } });
    expect(mocks.search).not.toHaveBeenCalled();
    await act(async () => {
      vi.advanceTimersByTime(250);
      await Promise.resolve();
    });
    expect(mocks.search).toHaveBeenCalledTimes(1);
    expect(mocks.search.mock.calls[0][0]).toBe("invoice");
    expect(mocks.search.mock.calls[0][2]).toEqual({ record: false });
    expect(screen.getByText("March Invoice")).toBeInTheDocument();

    const input = screen.getByRole("combobox");
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(screen.getByRole("option", { name: /Lease Contract/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    fireEvent.keyDown(input, { key: "ArrowUp" });
    fireEvent.keyDown(input, { key: "ArrowUp" });
    expect(screen.getByRole("option", { name: /Lease Contract/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );

    fireEvent.keyDown(input, { key: "Enter" });
    expect(onOpenDocument).toHaveBeenCalledWith("doc-2");
    expect(onClose).toHaveBeenCalled();
  });

  test("unmount cancels pending debounce and ignores stale results", async () => {
    vi.useFakeTimers();
    const { unmount } = renderPalette();
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "pending" } });
    unmount();
    await act(async () => {
      vi.advanceTimersByTime(1000);
    });
    expect(mocks.search).not.toHaveBeenCalled();

    let resolveStale: (value: typeof HITS) => void = () => {};
    mocks.search.mockImplementationOnce(
      () => new Promise<typeof HITS>((r) => { resolveStale = r; }),
    );
    renderPalette();
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "first" } });
    await act(async () => {
      vi.advanceTimersByTime(250);
    });
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "second" } });
    resolveStale(HITS);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByText("March Invoice")).toBeNull();
  });

  test("mouse click on a document result opens it and closes palette", async () => {
    const onOpenDocument = vi.fn();
    const onClose = vi.fn();
    renderPalette({ onOpenDocument, onClose });
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "lease" } });
    await screen.findByText("Lease Contract");
    fireEvent.click(screen.getByRole("option", { name: /March Invoice/ }));
    expect(onOpenDocument).toHaveBeenCalledWith("doc-1");
    expect(onClose).toHaveBeenCalled();
  });

  test("empty query shows recent searches; Enter/click reruns and closes", async () => {
    const onRerunSavedSearch = vi.fn();
    const onClose = vi.fn();
    renderPalette({ onRerunSavedSearch, onClose });
    await screen.findByText("recent beta");
    fireEvent.click(screen.getByRole("option", { name: /recent alpha/ }));
    expect(onRerunSavedSearch).toHaveBeenCalledWith(RECENT[0]);
    expect(onClose).toHaveBeenCalled();

    onClose.mockClear();
    fireEvent.keyDown(screen.getByRole("combobox"), { key: "ArrowDown" });
    fireEvent.keyDown(screen.getByRole("combobox"), { key: "Enter" });
    expect(onRerunSavedSearch).toHaveBeenLastCalledWith(RECENT[1]);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  test("Commands tab navigates via click and keyboard and closes palette", async () => {
    const user = userEvent.setup();
    const onNavigate = vi.fn();
    const onClose = vi.fn();
    renderPalette({ onNavigate, onClose });

    await user.click(screen.getByRole("tab", { name: "Commands" }));
    const goHistory = screen.getByRole("option", { name: "Go to History" });
    await user.click(goHistory);
    expect(onNavigate).toHaveBeenCalledWith("history");
    expect(onClose).toHaveBeenCalledTimes(1);

    onClose.mockClear();
    await user.click(screen.getByRole("tab", { name: "Commands" }));
    const input = screen.getByRole("combobox");
    input.focus();
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onNavigate).toHaveBeenLastCalledWith("history");
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(input, { key: "Escape" });
  });

  test("tab buttons support ArrowLeft/ArrowRight switching", async () => {
    const user = userEvent.setup();
    renderPalette();
    const docsTab = screen.getByRole("tab", { name: "Documents" });
    const cmdTab = screen.getByRole("tab", { name: "Commands" });
    await user.click(docsTab);
    expect(screen.getByRole("combobox")).toHaveFocus();
    fireEvent.keyDown(docsTab, { key: "ArrowRight" });
    expect(cmdTab).toHaveAttribute("aria-selected", "true");
    expect(cmdTab).toHaveFocus();
    fireEvent.keyDown(cmdTab, { key: "ArrowLeft" });
    expect(docsTab).toHaveAttribute("aria-selected", "true");
    expect(docsTab).toHaveFocus();
  });
});
