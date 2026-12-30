import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, test, vi } from "vitest";

import { DocumentsFilterControls } from "./DocumentsFilterControls";
import type { CategorySummary, TagOut } from "./api";
import { defaultDocumentsUiPrefs, type DocumentsUiPrefs } from "./documentsState";

const MOBILE_QUERY = "(max-width: 48rem), (pointer: coarse)";

const CATEGORIES: CategorySummary[] = [
  { name: "Invoices", document_count: 4 },
  { name: "Receipts", document_count: 2 },
];

const TAG: TagOut = {
  id: "tag-1",
  tenant_id: "tenant-1",
  name: "Receipts",
  normalized: "receipts",
  description: "",
  color: "teal",
  status: "active",
  merged_into: null,
  scope: "tenant",
  owner_user_id: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: null,
  document_count: 2,
};

function prefs(overrides: Partial<DocumentsUiPrefs> = {}): DocumentsUiPrefs {
  return { ...defaultDocumentsUiPrefs(), ...overrides };
}

function renderControls(
  committed: DocumentsUiPrefs = prefs(),
  options: {
    count?: (draft: DocumentsUiPrefs, signal: AbortSignal) => Promise<number>;
    inlineSearchOnMobile?: boolean;
  } = {},
) {
  const onChange = vi.fn();
  const onClearAll = vi.fn();
  const count = vi.fn(
    options.count ?? (async () => 3),
  );
  function Controlled() {
    const [current, setCurrent] = useState(committed);
    return (
      <DocumentsFilterControls
        prefs={current}
        categories={CATEGORIES}
        tags={[TAG]}
        loading={false}
        inlineSearchOnMobile={options.inlineSearchOnMobile}
        onChange={(next) => {
          onChange(next);
          setCurrent(next);
        }}
        onClearAll={onClearAll}
        count={count}
      />
    );
  }
  render(<Controlled />);
  return { onChange, onClearAll, count };
}

function mobile() {
  vi.spyOn(window, "matchMedia").mockImplementation(
    (query: string) =>
      ({
        matches: query === MOBILE_QUERY,
        media: query,
        onchange: null,
        addEventListener: () => {},
        removeEventListener: () => {},
        addListener: () => {},
        removeListener: () => {},
        dispatchEvent: () => false,
      }) as MediaQueryList,
  );
}

function responsiveMobile(initial: boolean) {
  let matches = initial;
  const listeners = new Set<() => void>();
  const mediaQuery = {
    get matches() {
      return matches;
    },
    media: MOBILE_QUERY,
    onchange: null,
    addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
    addListener: (listener: () => void) => listeners.add(listener),
    removeListener: (listener: () => void) => listeners.delete(listener),
    dispatchEvent: () => false,
  } as unknown as MediaQueryList;
  vi.spyOn(window, "matchMedia").mockReturnValue(mediaQuery);
  return {
    set(value: boolean) {
      matches = value;
      act(() => listeners.forEach((listener) => listener()));
    },
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

afterEach(() => {
  vi.restoreAllMocks();
});

test("the trigger counts active facets and every applied value has a removable chip", () => {
  const { onClearAll } = renderControls(
    prefs({
      query: "invoice",
      statuses: ["active"],
      categories: ["Invoices"],
      tags: [TAG.id],
      needsAttention: true,
      unidentifiable: true,
      tokens: ["Acme"],
      tokenMatch: "any",
    }),
  );

  expect(screen.getByRole("button", { name: "Filters (7)" })).toBeInTheDocument();
  for (const name of [
    "Remove query: invoice",
    "Remove status: active",
    "Remove category: Invoices",
    "Remove tag: Receipts",
    "Remove needs attention filter",
    "Remove unidentifiable filter",
    "Remove token: Acme",
  ]) {
    expect(screen.getByRole("button", { name })).toBeInTheDocument();
  }
  fireEvent.click(screen.getByRole("button", { name: "Clear all" }));
  expect(onClearAll).toHaveBeenCalledTimes(1);
});

test.each([
  {
    name: "Remove query: invoice",
    initial: prefs({ query: "invoice" }),
    expected: prefs(),
  },
  {
    name: "Remove status: active",
    initial: prefs({ statuses: ["active", "failed"] }),
    expected: prefs({ statuses: ["failed"] }),
  },
  {
    name: "Remove category: Invoices",
    initial: prefs({ categories: ["Invoices", "Receipts"] }),
    expected: prefs({ categories: ["Receipts"] }),
  },
  {
    name: "Remove tag: Receipts",
    initial: prefs({ tags: [TAG.id], tagMatch: "any" }),
    expected: prefs({ tagMatch: "all" }),
  },
  {
    name: "Remove needs attention filter",
    initial: prefs({ needsAttention: true }),
    expected: prefs(),
  },
  {
    name: "Remove unidentifiable filter",
    initial: prefs({ unidentifiable: true }),
    expected: prefs(),
  },
  {
    name: "Remove token: Acme",
    initial: prefs({ tokens: ["Acme", "Bob"], tokenMatch: "any" }),
    expected: prefs({ tokens: ["Bob"], tokenMatch: "any" }),
  },
])("a chip commits only its own removal: $name", ({ name, initial, expected }) => {
  const { onChange } = renderControls(initial);
  fireEvent.click(screen.getByRole("button", { name }));
  expect(onChange).toHaveBeenCalledWith(expected);
});

test("desktop multi-select keeps OR within an attribute and AND across attributes", () => {
  const { onChange } = renderControls(
    prefs({ query: "invoice", statuses: ["active"], categories: ["Invoices"] }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Filters (3)" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Failed" }));
  expect(onChange).toHaveBeenLastCalledWith(
    prefs({ query: "invoice", statuses: ["active", "failed"], categories: ["Invoices"] }),
  );

  fireEvent.click(screen.getByRole("checkbox", { name: /Receipts 2/ }));
  expect(onChange).toHaveBeenLastCalledWith(
    prefs({
      query: "invoice",
      statuses: ["active", "failed"],
      categories: ["Invoices", "Receipts"],
    }),
  );
});

test("mobile Cancel discards the draft and Apply commits once with the debounced result count", async () => {
  mobile();
  const { onChange, count } = renderControls(prefs({ query: "before" }), {
    count: async () => 12,
  });

  fireEvent.click(screen.getByRole("button", { name: "Filters (1)" }));
  const dialog = screen.getByRole("dialog", { name: "Filters" });
  fireEvent.change(screen.getByLabelText("Search documents"), {
    target: { value: "discarded" },
  });
  await screen.findByRole("button", { name: "Show 12 documents" });
  expect(onChange).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(dialog).not.toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "Filters (1)" }));
  expect(screen.getByLabelText("Search documents")).toHaveValue("before");
  fireEvent.change(screen.getByLabelText("Search documents"), {
    target: { value: "after" },
  });
  fireEvent.click(await screen.findByRole("button", { name: "Show 12 documents" }));
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith(prefs({ query: "after" }));
  expect(count).toHaveBeenCalled();
});

test("a stale mobile count is aborted and cannot replace the newest draft count", async () => {
  mobile();
  const first = deferred<number>();
  const second = deferred<number>();
  const signals: AbortSignal[] = [];
  const { count } = renderControls(prefs(), {
    count: (_draft, signal) => {
      signals.push(signal);
      return signals.length === 1 ? first.promise : second.promise;
    },
  });

  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const query = screen.getByLabelText("Search documents");
  fireEvent.change(query, { target: { value: "a" } });
  await waitFor(() => expect(count).toHaveBeenCalledTimes(1));
  fireEvent.change(query, { target: { value: "ab" } });
  await waitFor(() => expect(count).toHaveBeenCalledTimes(2));
  expect(signals[0].aborted).toBe(true);

  second.resolve(2);
  await screen.findByRole("button", { name: "Show 2 documents" });
  first.resolve(9);
  await waitFor(() => expect(screen.getByRole("button", { name: "Show 2 documents" })).toBeInTheDocument());
});

test("selecting a suggestion adds an inline chip and clears q without a stale debounce restoring it", async () => {
  vi.useFakeTimers();
  try {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify([{ value: "Acme", document_count: 4 }]), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { onChange } = renderControls();

    const query = screen.getByRole("combobox", { name: "Search documents" });
    fireEvent.change(query, { target: { value: "Ac" } });
    await act(async () => vi.advanceTimersByTime(200));
    fireEvent.click(screen.getByRole("option", { name: /Acme/ }));

    const chip = screen.getByRole("button", { name: "Remove token: Acme" });
    expect(query).toHaveValue("");
    expect(query).toHaveFocus();
    expect(chip.closest(".docs-query-control")).not.toBeNull();
    expect(chip.closest(".docs-query-control")).toContainElement(query);
    expect(document.querySelector(".docs-applied-filters")).toBeNull();
    expect(onChange).toHaveBeenLastCalledWith(prefs({ tokens: ["Acme"], tokenMatch: "all" }));

    await act(async () => vi.advanceTimersByTime(400));
    expect(onChange).toHaveBeenLastCalledWith(prefs({ tokens: ["Acme"], tokenMatch: "all" }));
  } finally {
    vi.useRealTimers();
  }
});

test("consecutive selections start with an empty input and scope the next suggestions", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "http://x");
    const prefix = url.searchParams.get("prefix");
    const value = prefix === "Be" ? "Beta" : "Acme";
    return new Response(JSON.stringify([{ value, document_count: 4 }]), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  renderControls();
  const query = screen.getByRole("combobox", { name: "Search documents" });

  fireEvent.change(query, { target: { value: "Ac" } });
  fireEvent.click(await screen.findByRole("option", { name: /Acme/ }));
  fireEvent.change(query, { target: { value: "Be" } });
  fireEvent.click(await screen.findByRole("option", { name: /Beta/ }));

  const lastUrl = new URL(String(fetchMock.mock.calls.at(-1)?.[0]), "http://x");
  expect(lastUrl.searchParams.get("prefix")).toBe("Be");
  expect(lastUrl.searchParams.getAll("token")).toEqual(["Acme"]);
  expect(screen.getByRole("button", { name: "Remove token: Acme" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Remove token: Beta" })).toBeInTheDocument();
  expect(query).toHaveValue("");
});

test("mobile inline search (Simple mode) commits selected tokens and removals immediately", async () => {
  mobile();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), "http://x");
      const value = url.searchParams.get("prefix") === "Be" ? "Beta" : "Acme";
      return new Response(JSON.stringify([{ value, document_count: 4 }]), { status: 200 });
    }),
  );
  const { onChange } = renderControls(prefs(), { inlineSearchOnMobile: true });

  const query = screen.getByRole("combobox", { name: "Search documents" });
  fireEvent.change(query, { target: { value: "Ac" } });
  fireEvent.click(await screen.findByRole("option", { name: /Acme/ }));

  expect(onChange).toHaveBeenLastCalledWith(prefs({ tokens: ["Acme"], tokenMatch: "all" }));
  expect(screen.getByRole("button", { name: "Remove token: Acme" })).toBeInTheDocument();

  fireEvent.change(query, { target: { value: "Be" } });
  fireEvent.click(await screen.findByRole("option", { name: /Beta/ }));
  expect(screen.getByRole("button", { name: "Remove token: Beta" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Remove token: Acme" }));
  expect(onChange).toHaveBeenLastCalledWith(prefs({ tokens: ["Beta"], tokenMatch: "all" }));
  expect(screen.queryByRole("button", { name: "Remove token: Acme" })).toBeNull();

  fireEvent.change(query, { target: { value: "rechnung" } });
  await waitFor(() =>
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ query: "rechnung" }),
    ),
  );
});

test("clicking empty space in the query control focuses the input", () => {
  renderControls(prefs({ tokens: ["Acme"] }));
  const control = document.querySelector(".docs-query-control");
  expect(control).not.toBeNull();
  fireEvent.click(control!);
  expect(screen.getByRole("combobox", { name: "Search documents" })).toHaveFocus();
});

test("the combobox supports manual keyboard selection and closes without implicit selection", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      new Response(JSON.stringify([{ value: "Acme", document_count: 4 }]), { status: 200 }),
    ),
  );
  renderControls();
  const query = screen.getByRole("combobox", { name: "Search documents" });
  expect(query).toHaveAttribute("aria-expanded", "false");

  fireEvent.change(query, { target: { value: "Ac" } });
  const list = await screen.findByRole("listbox");
  expect(query).toHaveAttribute("aria-expanded", "true");
  expect(query).toHaveAttribute("aria-controls", list.id);
  expect(query).not.toHaveAttribute("aria-activedescendant");

  fireEvent.keyDown(query, { key: "ArrowDown" });
  const activeId = query.getAttribute("aria-activedescendant");
  expect(activeId).toBeTruthy();
  expect(document.getElementById(activeId!)).toHaveAttribute("aria-selected", "true");
  fireEvent.keyDown(query, { key: "Enter" });
  expect(screen.getByRole("button", { name: "Remove token: Acme" })).toBeInTheDocument();
  expect(query).toHaveValue("");

  fireEvent.keyDown(query, { key: "Tab" });
  expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "Remove token: Acme" })).toHaveLength(1);
});

test("stale suggestions and IME Enter cannot select a value", async () => {
  const first = deferred<Response>();
  const second = deferred<Response>();
  const signals: AbortSignal[] = [];
  const fetchMock = vi.fn((_url: string, options?: { signal?: AbortSignal }) => {
    if (options?.signal) signals.push(options.signal);
    return signals.length === 1 ? first.promise : second.promise;
  });
  vi.stubGlobal("fetch", fetchMock);
  renderControls();
  const query = screen.getByRole("combobox", { name: "Search documents" });

  fireEvent.change(query, { target: { value: "a" } });
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
  fireEvent.change(query, { target: { value: "ab" } });
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  expect(signals[0].aborted).toBe(true);
  second.resolve(new Response(JSON.stringify([{ value: "Acme", document_count: 4 }]), { status: 200 }));
  await screen.findByRole("option", { name: /Acme/ });
  first.resolve(new Response(JSON.stringify([{ value: "Old", document_count: 1 }]), { status: 200 }));
  await waitFor(() => expect(screen.queryByRole("option", { name: /Old/ })).not.toBeInTheDocument());

  fireEvent.compositionStart(query);
  fireEvent.keyDown(query, { key: "Enter" });
  expect(screen.queryByRole("button", { name: "Remove token: Acme" })).not.toBeInTheDocument();
  fireEvent.compositionEnd(query);
  fireEvent.keyDown(query, { key: "Escape" });
  expect(query).toHaveValue("ab");
  expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
});


test("stale options cannot be selected during replacement or after dismissal", async () => {
  const requests = [deferred<Response>(), deferred<Response>(), deferred<Response>()];
  const fetchMock = vi.fn(() => requests.shift()!.promise);
  vi.stubGlobal("fetch", fetchMock);
  renderControls();
  const query = screen.getByRole("combobox", { name: "Search documents" });

  const first = requests[0];
  const second = requests[1];
  const third = requests[2];
  fireEvent.change(query, { target: { value: "a" } });
  first.resolve(new Response(JSON.stringify([{ value: "Acme", document_count: 4 }]), { status: 200 }));
  await screen.findByRole("option", { name: /Acme/ });

  fireEvent.change(query, { target: { value: "ab" } });
  fireEvent.keyDown(query, { key: "ArrowDown" });
  fireEvent.keyDown(query, { key: "Enter" });
  expect(screen.queryByRole("button", { name: "Remove token: Acme" })).not.toBeInTheDocument();
  second.resolve(new Response(JSON.stringify([{ value: "Beta", document_count: 2 }]), { status: 200 }));
  await screen.findByRole("option", { name: /Beta/ });

  fireEvent.keyDown(query, { key: "Escape" });
  fireEvent.change(query, { target: { value: "c" } });
  third.resolve(new Response(JSON.stringify([{ value: "Gamma", document_count: 1 }]), { status: 200 }));
  await waitFor(() => expect(screen.queryByRole("listbox")).not.toBeInTheDocument());

  fireEvent.change(query, { target: { value: "d" } });
  const fourth = deferred<Response>();
  (fetchMock as ReturnType<typeof vi.fn>).mockImplementationOnce(() => fourth.promise);
  fireEvent.blur(query);
  fourth.resolve(new Response(JSON.stringify([{ value: "Delta", document_count: 1 }]), { status: 200 }));
  await waitFor(() => expect(screen.queryByRole("listbox")).not.toBeInTheDocument());
});

test("keyboard navigation stays within the visible suggestions and announces results", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      new Response(
        JSON.stringify(
          Array.from({ length: 10 }, (_, index) => ({
            value: `Value ${index + 1}`,
            document_count: index + 1,
          })),
        ),
        { status: 200 },
      ),
    ),
  );
  renderControls();
  const query = screen.getByRole("combobox", { name: "Search documents" });
  fireEvent.change(query, { target: { value: "Value" } });
  await screen.findByRole("listbox");
  expect(document.querySelector("[aria-live='polite']")).toHaveTextContent("10 suggestions available");
  expect(document.querySelector("mark")).toHaveTextContent("Value");

  fireEvent.keyDown(query, { key: "End" });
  const activeId = query.getAttribute("aria-activedescendant");
  expect(activeId).toBeTruthy();
  expect(document.getElementById(activeId!)).toHaveTextContent("Value 8");
  fireEvent.keyDown(query, { key: "Enter" });
  expect(screen.getByRole("button", { name: "Remove token: Value 8" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Remove token: Value 9" })).not.toBeInTheDocument();
});


test("duplicate tokens are idempotent and removal resets match mode and focus", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      new Response(JSON.stringify([{ value: "Acme", document_count: 4 }]), { status: 200 }),
    ),
  );
  const { onChange } = renderControls(
    prefs({ query: "Ac", tokens: ["acme"], tokenMatch: "any" }),
  );
  const query = screen.getByRole("combobox", { name: "Search documents" });
  fireEvent.change(query, { target: { value: "Acme" } });
  fireEvent.click(await screen.findByRole("option", { name: /Acme/ }));
  expect(screen.getAllByRole("button", { name: "Remove token: Acme" })).toHaveLength(1);

  fireEvent.click(screen.getByRole("button", { name: "Remove token: Acme" }));
  expect(onChange).toHaveBeenLastCalledWith(prefs());
  expect(query).toHaveFocus();
  expect(query).toHaveValue("");
});

test("Backspace in an empty input removes the last token and announces it", () => {
  const { onChange } = renderControls(prefs({ tokens: ["Acme", "Beta"], tokenMatch: "any" }));
  const query = screen.getByRole("combobox", { name: "Search documents" });

  fireEvent.keyDown(query, { key: "Backspace" });

  expect(onChange).toHaveBeenLastCalledWith(prefs({ tokens: ["Acme"], tokenMatch: "any" }));
  expect(screen.getByRole("button", { name: "Remove token: Acme" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Remove token: Beta" })).not.toBeInTheDocument();
  expect(query).toHaveFocus();
  expect(document.querySelector("[aria-live='polite']")).toHaveTextContent("Token removed: Beta");
});

test.each([
  { value: "Ac", composing: false, name: "non-empty text" },
  { value: "", composing: true, name: "IME composition" },
])("Backspace does not remove tokens with $name", ({ value, composing }) => {
  const { onChange } = renderControls(prefs({ query: value, tokens: ["Acme"] }));
  const query = screen.getByRole("combobox", { name: "Search documents" });
  if (composing) fireEvent.compositionStart(query);

  fireEvent.keyDown(query, { key: "Backspace" });

  expect(onChange).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Remove token: Acme" })).toBeInTheDocument();
});

test("chip removal does not submit or open suggestions and broadens the next request", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) =>
    new Response(JSON.stringify([{ value: String(input).includes("prefix=Be") ? "Beta" : "Other", document_count: 8 }]), { status: 200 }),
  );
  vi.stubGlobal("fetch", fetchMock);
  renderControls(prefs({ tokens: ["Acme", "Beta"] }));
  const form = document.querySelector(".docs-query")!;
  const submit = vi.fn();
  form.addEventListener("submit", submit);

  fireEvent.click(screen.getByRole("button", { name: "Remove token: Beta" }));
  expect(submit).not.toHaveBeenCalled();
  expect(screen.queryByRole("listbox")).not.toBeInTheDocument();

  const query = screen.getByRole("combobox", { name: "Search documents" });
  fireEvent.change(query, { target: { value: "Be" } });
  await screen.findByRole("option", { name: /Beta/ });
  const lastUrl = new URL(String(fetchMock.mock.calls.at(-1)?.[0]), "http://x");
  expect(lastUrl.searchParams.getAll("token")).toEqual(["Acme"]);
});

test("mobile token chips stay in the draft until Apply", async () => {
  mobile();
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      new Response(JSON.stringify([{ value: "Acme", document_count: 4 }]), { status: 200 }),
    ),
  );
  const { onChange } = renderControls();
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const query = screen.getByRole("combobox", { name: "Search documents" });
  fireEvent.change(query, { target: { value: "Ac" } });
  fireEvent.click(await screen.findByRole("option", { name: /Acme/ }));
  expect(screen.getByRole("button", { name: "Remove token: Acme" })).toBeInTheDocument();
  expect(onChange).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(onChange).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  expect(screen.queryByRole("button", { name: "Remove token: Acme" })).not.toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "Search documents" })).toHaveValue("");

  fireEvent.change(screen.getByRole("combobox", { name: "Search documents" }), {
    target: { value: "Ac" },
  });
  fireEvent.click(await screen.findByRole("option", { name: /Acme/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Show 3 documents" }));
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith(prefs({ tokens: ["Acme"], tokenMatch: "all" }));
});


test("desktop grouped filter panel has structured groups, actions, and focus restoration", () => {
  renderControls();
  const trigger = screen.getByRole("button", { name: "Filters" });
  fireEvent.click(trigger);
  const dialog = screen.getByRole("dialog", { name: "Filters" });

  expect(within(dialog).getByRole("heading", { name: "Filters" })).toBeInTheDocument();
  expect(within(dialog).getByText("Refine the current document set")).toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "Close filters" })).toBeInTheDocument();
  expect(within(dialog).getByRole("group", { name: "Status" })).toBeInTheDocument();
  expect(within(dialog).getByRole("group", { name: "Category" })).toBeInTheDocument();
  expect(within(dialog).getByRole("group", { name: "Tags" })).toBeInTheDocument();
  expect(within(dialog).getByRole("group", { name: "Document health" })).toBeInTheDocument();

  const footer = document.querySelector<HTMLElement>(".docs-filter-panel-footer");
  expect(footer).not.toBeNull();
  expect(within(footer!).getByRole("button", { name: "Clear all" })).toBeInTheDocument();
  expect(within(footer!).getByRole("button", { name: "Done" })).toBeInTheDocument();

  fireEvent.click(within(footer!).getByRole("button", { name: "Done" }));
  expect(dialog).toHaveAttribute("data-open", "false");
  expect(trigger).toHaveFocus();
});

test("native popover toggle events synchronize state and allow one-click reopen", () => {
  const prototype = HTMLElement.prototype;
  const names = ["popover", "showPopover", "hidePopover"] as const;
  const originals = names.map((name) => Object.getOwnPropertyDescriptor(prototype, name));
  let nativeOpen = false;
  Object.defineProperty(prototype, "popover", { configurable: true, value: "auto" });
  Object.defineProperty(prototype, "showPopover", { configurable: true, value: vi.fn(() => { nativeOpen = true; }) });
  Object.defineProperty(prototype, "hidePopover", { configurable: true, value: vi.fn(() => { nativeOpen = false; }) });

  try {
    renderControls();
    const trigger = screen.getByRole("button", { name: "Filters" });
    fireEvent.click(trigger);
    const dialog = document.querySelector<HTMLElement>(".docs-filter-popover")!;
    Object.defineProperty(dialog, "matches", {
      configurable: true,
      value: (selector: string) => selector === ":popover-open" ? nativeOpen : false,
    });

    nativeOpen = false;
    fireEvent(dialog, new Event("toggle"));
    expect(dialog).toHaveAttribute("data-open", "false");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(within(dialog).queryByRole("heading", { name: "Filters" })).not.toBeInTheDocument();

    fireEvent.click(trigger);
    expect(dialog).toHaveAttribute("data-open", "true");
    expect(trigger).toHaveAttribute("aria-expanded", "true");
  } finally {
    names.forEach((name, index) => {
      const descriptor = originals[index];
      if (descriptor) Object.defineProperty(prototype, name, descriptor);
      else delete (prototype as unknown as Record<string, unknown>)[name];
    });
  }
});

test("desktop uses the native Popover API when it is available", () => {
  const prototype = HTMLElement.prototype;
  const names = ["popover", "showPopover", "hidePopover"] as const;
  const originals = names.map((name) => Object.getOwnPropertyDescriptor(prototype, name));
  const showPopover = vi.fn();
  const hidePopover = vi.fn();
  Object.defineProperty(prototype, "popover", { configurable: true, value: "auto" });
  Object.defineProperty(prototype, "showPopover", { configurable: true, value: showPopover });
  Object.defineProperty(prototype, "hidePopover", { configurable: true, value: hidePopover });

  try {
    renderControls();
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    expect(showPopover).toHaveBeenCalledTimes(1);
    expect(document.querySelector(".docs-filter-popover")).toHaveAttribute("data-fallback", "false");
  } finally {
    names.forEach((name, index) => {
      const descriptor = originals[index];
      if (descriptor) Object.defineProperty(prototype, name, descriptor);
      else delete (prototype as unknown as Record<string, unknown>)[name];
    });
  }
});


test("Escape closes the mobile draft and aborts its pending count", async () => {
  mobile();
  const pending = deferred<number>();
  let signal: AbortSignal | undefined;
  const { count } = renderControls(prefs(), {
    count: (_draft, requestSignal) => {
      signal = requestSignal;
      return pending.promise;
    },
  });

  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  fireEvent.change(screen.getByLabelText("Search documents"), { target: { value: "draft" } });
  await waitFor(() => expect(count).toHaveBeenCalledTimes(1));
  const dialog = screen.getByRole("dialog", { name: "Filters" });
  fireEvent(dialog, new Event("cancel", { cancelable: true }));

  expect(dialog).not.toBeVisible();
  expect(signal?.aborted).toBe(true);
});

test("media-query transitions reset open overlays and abort the mobile count", async () => {
  const media = responsiveMobile(true);
  const pending = deferred<number>();
  let signal: AbortSignal | undefined;
  const { count } = renderControls(prefs(), {
    count: (_draft, requestSignal) => {
      signal = requestSignal;
      return pending.promise;
    },
  });

  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  fireEvent.change(screen.getByLabelText("Search documents"), { target: { value: "draft" } });
  await waitFor(() => expect(count).toHaveBeenCalledTimes(1));

  media.set(false);
  expect(signal?.aborted).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  expect(screen.getByRole("checkbox", { name: "Failed" })).toBeInTheDocument();

  media.set(true);
  expect(screen.getByRole("button", { name: "Filters" })).toHaveAttribute("aria-expanded", "false");
  expect(document.querySelector(".docs-filter-dialog")).not.toBeVisible();

  media.set(false);
  expect(screen.getByRole("button", { name: "Filters" })).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("checkbox", { name: "Failed" })).not.toBeInTheDocument();
});


test("desktop fallback Done restores focus to the Filters trigger", () => {
  renderControls();
  const trigger = screen.getByRole("button", { name: "Filters" });
  fireEvent.click(trigger);
  fireEvent.click(screen.getByRole("button", { name: "Done" }));

  expect(screen.queryByRole("button", { name: "Done" })).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
});

test("mobile fallback Cancel restores focus to the Filters trigger", async () => {
  mobile();
  renderControls();
  const trigger = screen.getByRole("button", { name: "Filters" });
  fireEvent.click(trigger);
  const dialog = await screen.findByRole("dialog", { name: "Filters" });
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

  expect(dialog).not.toBeVisible();
  expect(trigger).toHaveFocus();
});


test("compact desktop search has a visible label and an accessible scope hint", () => {
  renderControls();

  const input = screen.getByLabelText("Search documents");
  expect(screen.getByText("Search documents", { selector: "label span" })).toBeVisible();
  expect(input).toHaveAccessibleDescription("Title, filename, or entities");
});

test("desktop fallback Escape closes Filters and restores trigger focus", () => {
  renderControls();
  const trigger = screen.getByRole("button", { name: "Filters" });
  fireEvent.click(trigger);
  const dialog = screen.getByRole("dialog", { name: "Filters" });
  expect(dialog).toHaveAttribute("data-fallback", "true");
  screen.getByRole("checkbox", { name: "Failed" }).focus();

  fireEvent.keyDown(dialog, { key: "Escape" });

  expect(screen.queryByRole("button", { name: "Done" })).not.toBeInTheDocument();
  expect(trigger).toHaveAttribute("aria-expanded", "false");
  expect(trigger).toHaveFocus();
});

test("filter panel uses mockup option-list wrappers and right-aligned count badges (#892)", () => {
  renderControls();
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));

  const optionLists = document.querySelectorAll(".docs-filter-option-list");
  expect(optionLists.length).toBeGreaterThanOrEqual(3);
  const counts = [...document.querySelectorAll(".docs-filter-count")].map((el) => el.textContent);
  expect(counts).toContain("2");
  expect(screen.getByRole("checkbox", { name: /Receipts 2/ })).toBeInTheDocument();
});


test("Status filter offers Processing and commits status=processing (#894)", () => {
  const { onChange } = renderControls(prefs({}));
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Processing" }));
  expect(onChange).toHaveBeenLastCalledWith(prefs({ statuses: ["processing"] }));
});

test("desktop popover footer Clear all clears and closes the panel with focus back on Filters (#881)", () => {
  const onClearAll = vi.fn();
  render(
    <DocumentsFilterControls
      prefs={prefs({ categories: ["Receipts"] })}
      categories={CATEGORIES}
      tags={[TAG]}
      loading={false}
      onChange={() => undefined}
      onClearAll={onClearAll}
      count={async () => 1}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Filters (1)" }));
  const popover = document.querySelector(".docs-filter-popover")!;
  fireEvent.click(within(popover as HTMLElement).getByRole("button", { name: "Clear all" }));
  expect(onClearAll).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: /Filters/ })).toHaveAttribute("aria-expanded", "false");
  expect(popover).toHaveAttribute("data-open", "false");
});

test("token-only filtering shows removable token chips in the search input (#881)", () => {
  renderControls(prefs({ tokens: ["Acme"] }));
  expect(screen.getByRole("button", { name: "Remove token: Acme" })).toBeInTheDocument();
});

test("removing an applied chip restores focus to the next chip or Filters trigger (#884)", async () => {
  renderControls(prefs({ statuses: ["active"], categories: ["Receipts"] }));
  fireEvent.click(screen.getByRole("button", { name: "Remove status: active" }));
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Remove category: Receipts" })).toHaveFocus(),
  );
  fireEvent.click(screen.getByRole("button", { name: "Remove category: Receipts" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Filters" })).toHaveFocus());
});

test("focus moving outside the open desktop filter popover closes it without stealing focus (#884)", () => {
  renderControls();
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const outside = document.querySelector(".docs-query-control input") as HTMLElement;
  act(() => outside.focus());
  expect(document.querySelector(".docs-filter-popover")).toHaveAttribute("data-open", "false");
  expect(outside).toHaveFocus();
});

test("Needs attention sits in the Status section so it is visible without scrolling", () => {
  const { onChange } = renderControls();
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const statusFieldset = screen.getByText("Status", { selector: "legend" }).closest("fieldset")!;
  const checkbox = within(statusFieldset).getByRole("checkbox", { name: "Needs attention" });
  expect(checkbox).not.toBeChecked();
  fireEvent.click(checkbox);
  expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ needsAttention: true }));
});
