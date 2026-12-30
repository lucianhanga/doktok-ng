import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { KnowledgeGraphBottomNav, MobileBottomNav, type SectionId } from "./MobileBottomNav";

// jsdom 25 has no PointerEvent class; testing-library then builds a plain Event that drops clientX.
if (typeof window.PointerEvent === "undefined") {
  window.PointerEvent = window.MouseEvent as unknown as typeof window.PointerEvent;
}

function renderNav(overrides: Partial<Parameters<typeof MobileBottomNav>[0]> = {}) {
  const onNavClick = vi.fn();
  const props = {
    view: "documents" as SectionId,
    openDocOpen: false,
    chatUnread: false,
    onNavClick,
    ...overrides,
  };
  const utils = render(<MobileBottomNav {...props} />);
  return { ...utils, onNavClick };
}

afterEach(() => {
  vi.restoreAllMocks();
});

test("renders 3 main anchor links + More button with aria-current and no role=tab (#1034)", () => {
  renderNav();
  const nav = screen.getByRole("navigation", { name: "Mobile sections" });
  for (const [name, href] of [
    ["Overview", "#/overview"],
    ["Documents", "#/documents"],
    ["Chat", "#/chat"],
  ] as const) {
    const link = within(nav).getByRole("link", { name });
    expect(link).toHaveAttribute("href", href);
  }
  // Activity moved into More (1-tap links stay Overview, Documents, Chat + More).
  expect(within(nav).queryByRole("link", { name: "Activity" })).not.toBeInTheDocument();
  expect(within(nav).getByRole("link", { name: "Documents" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(within(nav).getByRole("link", { name: "Overview" })).not.toHaveAttribute(
    "aria-current",
  );
  expect(within(nav).getByRole("button", { name: "More sections" })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  expect(screen.queryAllByRole("tab")).toHaveLength(0);
});

test("clears aria-current while detail is open and shows unread dot only when Chat inactive", () => {
  const { rerender } = renderNav({ openDocOpen: true, chatUnread: true });
  expect(screen.getByRole("link", { name: "Documents" })).not.toHaveAttribute("aria-current");
  expect(screen.getByLabelText("new answer")).toBeInTheDocument();

  rerender(
    <MobileBottomNav
      view="chat"
      openDocOpen={false}
      chatUnread={true}
      onNavClick={() => {}}
    />,
  );
  expect(screen.queryByLabelText("new answer")).not.toBeInTheDocument();
});

test("opens More sheet with Insights/Activity/Admin links and closes on item click", () => {
  const { container, onNavClick } = renderNav();
  fireEvent.click(screen.getByRole("button", { name: "More sections" }));
  const dialog = container.querySelector("dialog.mobile-more-sheet") as HTMLDialogElement;
  expect(dialog).not.toBeNull();
  expect(dialog.open).toBe(true);
  expect(screen.getByRole("button", { name: "More sections" })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(within(dialog).getByRole("link", { name: "Tags" })).toHaveAttribute("href", "#/tags");
  expect(within(dialog).getByRole("link", { name: "Knowledge Graph" })).toHaveAttribute("href", "#/graph");
  expect(within(dialog).getByRole("link", { name: "Memory" })).toHaveAttribute("href", "#/memory");
  expect(within(dialog).getByRole("link", { name: "Insights" })).toHaveAttribute(
    "href",
    "#/insights",
  );
  expect(within(dialog).getByRole("link", { name: "Activity" })).toHaveAttribute(
    "href",
    "#/activity",
  );
  expect(within(dialog).queryByRole("link", { name: "Settings" })).toBeNull();
  expect(within(dialog).getAllByRole("link")).toHaveLength(7);
  expect(within(dialog).getByRole("link", { name: "Admin" })).toHaveAttribute(
    "href",
    "#/admin",
  );

  fireEvent.click(within(dialog).getByRole("link", { name: "Insights" }));
  expect(onNavClick).toHaveBeenCalledTimes(1);
  expect(container.querySelector("dialog.mobile-more-sheet")).toBeNull();
});

test("closes More sheet via close button and native cancel with focus return", async () => {
  const { container } = renderNav();
  const moreBtn = screen.getByRole("button", { name: "More sections" });

  fireEvent.click(moreBtn);
  fireEvent.click(screen.getByRole("button", { name: "Close sections menu" }));
  await waitFor(() =>
    expect(container.querySelector("dialog.mobile-more-sheet")).toBeNull(),
  );
  expect(document.activeElement).toBe(moreBtn);

  fireEvent.click(moreBtn);
  const dialog = container.querySelector("dialog.mobile-more-sheet") as HTMLDialogElement;
  fireEvent(dialog, new Event("cancel", { cancelable: true }));
  await waitFor(() =>
    expect(container.querySelector("dialog.mobile-more-sheet")).toBeNull(),
  );
});

test("closes sheet on outside pointerdown+pointerup and when view prop changes", async () => {
  const { container, rerender } = renderNav();
  const moreBtn = screen.getByRole("button", { name: "More sections" });

  fireEvent.click(moreBtn);
  const dialog = container.querySelector("dialog.mobile-more-sheet") as HTMLDialogElement;
  dialog.getBoundingClientRect = () =>
    ({ left: 0, top: 200, right: 360, bottom: 700, width: 360, height: 500 }) as DOMRect;
  fireEvent.pointerDown(dialog, { clientX: 10, clientY: 10 });
  fireEvent.pointerUp(dialog, { clientX: 10, clientY: 10 });
  await waitFor(() =>
    expect(container.querySelector("dialog.mobile-more-sheet")).toBeNull(),
  );

  fireEvent.click(moreBtn);
  const reopened = container.querySelector("dialog.mobile-more-sheet") as HTMLDialogElement;
  reopened.close = vi.fn();
  rerender(
    <MobileBottomNav
      view="chat"
      openDocOpen={false}
      chatUnread={false}
      onNavClick={() => {}}
    />,
  );
  expect(reopened.close).toHaveBeenCalledTimes(1);
  expect(container.querySelector("dialog.mobile-more-sheet")).toBeNull();
});

test("More button carries active styling on secondary sections when sheet closed", () => {
  renderNav({ view: "admin" });
  expect(screen.getByRole("button", { name: "More sections" }).className).toContain(
    "active",
  );
});


test("More sheet Activity link navigates and More button is active while on Activity", () => {
  const { container, onNavClick } = renderNav({ view: "activity" });
  const moreBtn = screen.getByRole("button", { name: "More sections" });
  expect(moreBtn.className).toContain("active");
  expect(screen.getByRole("button", { name: "More sections" })).toHaveAttribute("aria-expanded", "false");

  fireEvent.click(moreBtn);
  const dialog = container.querySelector("dialog.mobile-more-sheet") as HTMLDialogElement;
  const actLink = within(dialog).getByRole("link", { name: "Activity" });
  expect(actLink).toHaveAttribute("href", "#/activity");
  expect(actLink.className).toContain("active");
  fireEvent.click(actLink);
  expect(onNavClick).toHaveBeenCalledTimes(1);
});

test("KnowledgeGraphBottomNav renders contextual 4-item links with active inner state (#1054)", () => {
  render(<KnowledgeGraphBottomNav inner="family" backHref="#/documents" />);
  const nav = screen.getByRole("navigation", { name: "Knowledge graph navigation" });
  expect(within(nav).getByRole("link", { name: "Back to previous section" })).toHaveAttribute("href", "#/documents");
  expect(within(nav).getByRole("link", { name: "Graph" })).toHaveAttribute("href", "#/graph");
  expect(within(nav).getByRole("link", { name: "Duplicates" })).toHaveAttribute("href", "#/graph/duplicates");
  expect(within(nav).getByRole("link", { name: "Family" })).toHaveAttribute("aria-current", "page");
});


test("More sheet pins Favorites at top with #/favorites link and active state (#1099)", () => {
  const { container } = renderNav({ view: "favorites" });
  fireEvent.click(screen.getByRole("button", { name: "More sections" }));
  const dialog = container.querySelector("dialog.mobile-more-sheet") as HTMLDialogElement;
  const links = within(dialog).getAllByRole("link");
  expect(links[0]).toHaveTextContent("Favorites");
  expect(links[0]).toHaveAttribute("href", "#/favorites");
  expect(links[0]).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("button", { name: "More sections" }).className).toContain("active");
});
