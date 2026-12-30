import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import {
  DEFAULT_SIMPLE_FILTER_GROUPS,
  DocumentsFilterControls,
  SIMPLE_FILTER_GROUPS_KEY,
} from "./DocumentsFilterControls";
import type { CategorySummary, TagOut } from "./api";
import { defaultDocumentsUiPrefs, type DocumentsUiPrefs } from "./documentsState";

const MOBILE_QUERY = "(max-width: 48rem), (pointer: coarse)";

const CATEGORIES: CategorySummary[] = [
  { name: "Ausweise", document_count: 3 },
  { name: "Versicherungen", document_count: 1 },
  { name: "Rechnungen", document_count: 2 },
  { name: "Verträge", document_count: 1 },
];

function makeTag(id: string, name: string, color: string, count: number): TagOut {
  return {
    id,
    tenant_id: "tenant-1",
    name,
    normalized: name.toLowerCase(),
    description: "",
    color,
    status: "active",
    merged_into: null,
    scope: "tenant",
    owner_user_id: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: null,
    document_count: count,
  };
}

const TAGS: TagOut[] = [
  makeTag("t1", "Ausweise", "blue", 3),
  makeTag("t2", "Körperschaft", "teal", 2),
  makeTag("t3", "Rechnung", "amber", 4),
];

function prefs(overrides: Partial<DocumentsUiPrefs> = {}): DocumentsUiPrefs {
  return { ...defaultDocumentsUiPrefs(), ...overrides };
}

function renderControls(
  committed = prefs(),
  options: {
    simpleBar?: boolean;
    advMobileBar?: boolean;
    count?: (draft: DocumentsUiPrefs, signal: AbortSignal) => Promise<number>;
  } = {},
) {
  const onChange = vi.fn();
  const onClearAll = vi.fn();
  const count = vi.fn(options.count ?? (async () => 7));
  function Controlled() {
    const [current, setCurrent] = useState(committed);
    return (
      <DocumentsFilterControls
        prefs={current}
        categories={CATEGORIES}
        tags={TAGS}
        loading={false}
        simpleBar={options.simpleBar}
        advMobileBar={options.advMobileBar}
        simpleViewIcon={<span data-testid="view-icon" />}
        renderSimplePanel={(panel) => <div data-testid={`simple-${panel}`} />}
        renderAdvMobilePanel={(panel) => <div data-testid={`adv-${panel}`} />}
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

function groupNames(dialog: HTMLElement): string[] {
  return within(dialog)
    .getAllByRole("group")
    .map((group) => group.getAttribute("aria-label") ?? "");
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

test("Tags icon button sits immediately before Filter in the same command row for Simple and Advanced mobile", () => {
  const { unmount } = render(
    <DocumentsFilterControls
      prefs={prefs()}
      categories={CATEGORIES}
      tags={TAGS}
      loading={false}
      simpleBar
      onChange={() => {}}
      onClearAll={() => {}}
      count={async () => 1}
    />,
  );
  const simpleRow = document.querySelector(".docs-simple-cmd-row") as HTMLElement;
  const tagsBtn = screen.getByRole("button", { name: "Tags" });
  const filterBtn = screen.getByRole("button", { name: "Filters" });
  expect(simpleRow.contains(tagsBtn)).toBe(true);
  expect(tagsBtn.parentElement).toBe(filterBtn.parentElement);
  expect(tagsBtn.nextElementSibling).toBe(filterBtn);
  expect(filterBtn.nextElementSibling).toBe(screen.getByRole("button", { name: "Sort" }));
  expect(tagsBtn).toHaveAttribute("title", "Tags");
  expect(tagsBtn.querySelector("svg")).toHaveAttribute("width", "16");
  unmount();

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
  render(
    <DocumentsFilterControls
      prefs={prefs({ tags: ["t1"] })}
      categories={CATEGORIES}
      tags={TAGS}
      loading={false}
      advMobileBar
      onChange={() => {}}
      onClearAll={() => {}}
      count={async () => 1}
    />,
  );
  const advRow = document.querySelector(".docs-adv-cmd-row") as HTMLElement;
  const advTags = screen.getByRole("button", { name: "Tags (1)" });
  const advFilter = screen.getByRole("button", { name: /^Filters/ });
  expect(advRow.contains(advTags)).toBe(true);
  expect(advTags.parentElement).toBe(advFilter.parentElement);
  expect(advTags.nextElementSibling).toBe(advFilter);
  expect(advTags.classList.contains("active")).toBe(true);
  expect(advFilter.nextElementSibling).toBe(screen.getByRole("button", { name: "Sort" }));
  expect(screen.getByRole("button", { name: "Tools" })).toBeInTheDocument();
});

test("Tags icon button on desktop Advanced sits right after Search and before Filter trigger", () => {
  renderControls(prefs());
  const tagsBtn = screen.getByRole("button", { name: "Tags" });
  const filterBtn = screen.getByRole("button", { name: "Filters" });
  const query = screen.getByLabelText("Search documents");
  expect(tagsBtn.parentElement?.className).toBe("docs-top-slot-contents");
  expect(tagsBtn.previousElementSibling).toContainElement(query as HTMLElement);
  expect(filterBtn.closest(".docs-filter-disclosure")).not.toBeNull();
  expect(tagsBtn.closest(".docs-filter-controls")).toBe(filterBtn.closest(".docs-filter-controls"));
});

test("Filter modal opens dialog aria-label Filters with no Tags group and default Simple order Category, Status, Health", () => {
  renderControls(prefs(), { simpleBar: true });
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const dialog = screen.getByRole("dialog", { name: "Filters" });
  expect(dialog.tagName).toBe("DIALOG");
  expect(dialog).toHaveAttribute("aria-label", "Filters");
  expect(groupNames(dialog)).toEqual(["Category", "Status", "Health"]);
  expect(within(dialog).queryByRole("group", { name: /tags/i })).toBeNull();
  expect(dialog.querySelector("legend")).toBeNull();
  expect(within(dialog).getByRole("button", { name: "⚙ Groups" })).toBeInTheDocument();
  expect(dialog.querySelector(".docs-fm-mode")).toHaveTextContent("Simple");

  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("dialog", { name: "Filters" })).toBeNull();
});

test("Simple modal respects stored order/visibility while Advanced shows all groups", () => {
  localStorage.setItem(
    SIMPLE_FILTER_GROUPS_KEY,
    JSON.stringify({
      order: ["health", "category", "status"],
      simpleVisible: { category: true, status: false, health: true },
    }),
  );
  const { unmount } = render(
    <DocumentsFilterControls
      prefs={prefs()}
      categories={CATEGORIES}
      tags={TAGS}
      loading={false}
      simpleBar
      onChange={() => {}}
      onClearAll={() => {}}
      count={async () => 1}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const simpleDialog = screen.getByRole("dialog", { name: "Filters" });
  expect(groupNames(simpleDialog)).toEqual(["Health", "Category"]);
  unmount();

  render(
    <DocumentsFilterControls
      prefs={prefs()}
      categories={CATEGORIES}
      tags={TAGS}
      loading={false}
      onChange={() => {}}
      onClearAll={() => {}}
      count={async () => 1}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const advDialog = screen.getByRole("dialog", { name: "Filters" });
  expect(groupNames(advDialog)).toEqual(["Health", "Category", "Status"]);
  expect(within(advDialog).queryByRole("button", { name: "⚙ Groups" })).toBeNull();
});

test("Customize view toggles visibility, reorders, persists live, and Reset defaults restores Option A defaults", () => {
  renderControls(prefs(), { simpleBar: true });
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const dialog = screen.getByRole("dialog", { name: "Filters" });

  fireEvent.click(within(dialog).getByRole("button", { name: "⚙ Groups" }));
  expect(within(dialog).getByRole("heading", { name: "Simple groups" })).toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "Clear all" })).toBeNull();
  expect(within(dialog).getByText(/Tags are not in filter groups/)).toBeInTheDocument();

  fireEvent.click(within(dialog).getByRole("checkbox", { name: "Health" }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Move Status up" }));

  const stored = JSON.parse(localStorage.getItem(SIMPLE_FILTER_GROUPS_KEY) ?? "{}");
  expect(stored).toEqual({
    order: ["status", "category", "health"],
    simpleVisible: { category: true, status: true, health: false },
  });

  fireEvent.click(within(dialog).getByRole("button", { name: "← Back" }));
  expect(groupNames(dialog)).toEqual(["Status", "Category"]);
  expect(dialog.querySelector(".docs-fm-mode")).toHaveTextContent("Simple");

  fireEvent.click(within(dialog).getByRole("button", { name: "⚙ Groups" }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Reset defaults" }));
  expect(JSON.parse(localStorage.getItem(SIMPLE_FILTER_GROUPS_KEY) ?? "{}")).toEqual(
    DEFAULT_SIMPLE_FILTER_GROUPS,
  );
  fireEvent.click(within(dialog).getByRole("button", { name: "Back to filters" }));
  expect(groupNames(dialog)).toEqual(["Category", "Status", "Health"]);
});

test("corrupted simple group config in localStorage is sanitized without crashing", () => {
  localStorage.setItem(
    SIMPLE_FILTER_GROUPS_KEY,
    JSON.stringify({
      order: ["bogus", "health", "health"],
      simpleVisible: { category: "yes", health: false },
    }),
  );
  renderControls(prefs(), { simpleBar: true });
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  expect(groupNames(screen.getByRole("dialog", { name: "Filters" }))).toEqual([
    "Category",
    "Status",
  ]);
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

  localStorage.setItem(SIMPLE_FILTER_GROUPS_KEY, "{not valid json");
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  expect(groupNames(screen.getByRole("dialog", { name: "Filters" }))).toEqual([
    "Category",
    "Status",
    "Health",
  ]);
});

test("modal Cancel discards draft and Show N documents commits statuses/categories preserving tags", async () => {
  const initial = prefs({ tags: ["t1"], tagMatch: "any", statuses: ["active"] });
  const { onChange, count } = renderControls(initial, { simpleBar: true, count: async () => 4 });

  fireEvent.click(screen.getByRole("button", { name: /^Filters/ }));
  let dialog = screen.getByRole("dialog", { name: "Filters" });
  fireEvent.click(within(dialog).getByRole("checkbox", { name: "Failed" }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(onChange).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: /^Filters/ }));
  dialog = screen.getByRole("dialog", { name: "Filters" });
  const failed = within(dialog).getByRole("checkbox", { name: "Failed" });
  expect(failed).not.toBeChecked();
  fireEvent.click(failed);
  fireEvent.click(within(dialog).getByRole("checkbox", { name: /Ausweise 3/ }));
  expect(onChange).not.toHaveBeenCalled();

  await screen.findByRole("button", { name: "Show 4 documents" });
  expect(count).toHaveBeenLastCalledWith(
    expect.objectContaining({
      tags: ["t1"],
      tagMatch: "any",
      statuses: ["active", "failed"],
      categories: ["Ausweise"],
    }),
    expect.any(AbortSignal),
  );
  fireEvent.click(screen.getByRole("button", { name: "Show 4 documents" }));
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith(
    expect.objectContaining({
      statuses: ["active", "failed"],
      categories: ["Ausweise"],
      tags: ["t1"],
      tagMatch: "any",
    }),
  );
  expect(screen.queryByRole("dialog", { name: "Filters" })).toBeNull();
});

test("Category group filter input narrows categories and shows selected count", () => {
  renderControls(prefs(), { simpleBar: true });
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const dialog = screen.getByRole("dialog", { name: "Filters" });
  const catGroup = within(dialog).getByRole("group", { name: "Category" });

  fireEvent.click(within(catGroup).getByRole("checkbox", { name: /Rechnungen 2/ }));
  expect(catGroup.querySelector(".docs-fm-sel-count")).toHaveTextContent("1 selected");
  fireEvent.change(within(catGroup).getByLabelText("Filter categories"), {
    target: { value: "versich" },
  });
  expect(within(catGroup).queryByRole("checkbox", { name: /Rechnungen/ })).toBeNull();
  expect(within(catGroup).getByRole("checkbox", { name: /Versicherungen/ })).toBeInTheDocument();
});

test("Tags picker opens separate dialog, closes Filter modal, filters diacritics-insensitively, and commits live", () => {
  const { onChange } = renderControls(prefs(), { simpleBar: true });

  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const filterDialog = screen.getByRole("dialog", { name: "Filters" });
  expect(screen.queryByRole("dialog", { name: "Tags" })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Tags" }));
  expect(filterDialog).not.toBeVisible();
  const tagsDialog = screen.getByRole("dialog", { name: "Tags" });
  expect(tagsDialog.classList.contains("docs-tag-dialog")).toBe(true);
  expect(tagsDialog).not.toBe(filterDialog);

  const search = within(tagsDialog).getByLabelText("Filter tags");
  expect(search).toHaveAttribute("placeholder", "Filter tags…");
  fireEvent.change(search, { target: { value: "korperschaft" } });
  expect(within(tagsDialog).queryByRole("button", { name: /Ausweise/ })).toBeNull();
  const row = within(tagsDialog).getByRole("button", { name: /Körperschaft/ });
  expect(row).toHaveAttribute("aria-pressed", "false");
  expect(row.querySelector(".docs-tag-pick-dot")).not.toBeNull();

  fireEvent.click(row);
  expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ tags: ["t2"], tagMatch: "all" }));
  expect(screen.getByRole("button", { name: "Tags (1)" })).toHaveAttribute("aria-label", "Tags (1)");

  fireEvent.click(within(tagsDialog).getByRole("button", { name: "Any" }));
  expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ tagMatch: "any" }));
  expect(screen.getByRole("button", { name: "Tags (1)" })).toHaveAttribute("aria-label", "Tags (1)");

  fireEvent.click(within(tagsDialog).getByRole("button", { name: "Clear tags" }));
  expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ tags: [] }));
  expect(screen.getByRole("button", { name: "Tags" })).toBeInTheDocument();

  fireEvent.click(within(tagsDialog).getByRole("button", { name: "Done" }));
  expect(screen.queryByRole("dialog", { name: "Tags" })).toBeNull();
  expect(tagsDialog).not.toBeVisible();
});

test("opening Filter modal from open Tags picker closes Tags dialog and Escape/cancel closes tag picker", () => {
  renderControls(prefs());
  fireEvent.click(screen.getByRole("button", { name: "Tags" }));
  const tagsDialog = screen.getByRole("dialog", { name: "Tags" });
  fireEvent(tagsDialog, new Event("cancel", { cancelable: true }));
  expect(tagsDialog).not.toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "Tags" }));
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  expect(tagsDialog).not.toBeVisible();
  expect(screen.getByRole("dialog", { name: "Filters" })).toBeVisible();
});

test("tag selection removal chip remains available and works with Tags button badge", async () => {
  renderControls(prefs({ tags: ["t1"] }));
  expect(screen.getByRole("button", { name: "Tags (1)" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Remove tag: Ausweise" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Tags" })).toBeInTheDocument());
});
