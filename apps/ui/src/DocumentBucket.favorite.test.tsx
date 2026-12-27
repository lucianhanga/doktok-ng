import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { AdvancedChatFavorite } from "./FavoriteInlineSelector";
import { DocumentBucket } from "./DocumentBucket";
import { getFavoriteBuckets } from "./chatBucketPrefs";
import type { Citation } from "./api";

const CS: Citation[] = [
  { index: 1, document_id: "d1", chunk_id: "c1", original_filename: "urkunde.pdf", title: "First U", snippet: "s1", relevance: 0.94, cited: true },
  { index: 2, document_id: "d2", chunk_id: "c2", original_filename: "best.pdf", title: "Second B", snippet: "s2", relevance: 0.89, cited: true },
  { index: 3, document_id: "d3", chunk_id: "c3", original_filename: "melde.pdf", title: "Third M", snippet: "s3", relevance: 0.58, cited: true },
  { index: 4, document_id: "d4", chunk_id: "c4", original_filename: "antrag.pdf", title: "Fourth A", snippet: "s4", relevance: 0.73, cited: false },
];
const ANSWER_TEXT = "Viviana became a German citizen on 14 March 2019 [1] and the certificate proves it [2].";

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("URL", {
    ...URL,
    createObjectURL: vi.fn(() => "blob:fav-test"),
    revokeObjectURL: vi.fn(),
  });
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200 })));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

function toggleButtons() {
  return screen.getAllByRole("button", { name: /Toggle .* for favorite/ });
}
function pressedCount() {
  return toggleButtons().filter((b) => b.getAttribute("aria-pressed") === "true").length;
}

test("DocumentBucket T1: cited pre-check, toggle sources, name & description, kept-only view, edit & Undo", () => {
  render(
    <DocumentBucket
      citations={CS}
      title="fallback"
      question="When did Viviana become a German citizen, and what proves it?"
      answer={ANSWER_TEXT}
    />,
  );

  // Clean unsaved bucket shows all 4 sources and Favorite button (not yet favorited).
  expect(screen.getByRole("button", { name: "Favorite" })).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(screen.getByRole("button", { name: "Favorite" }));

  // Inline editor open: 3 cited preselected, no modal dialog.
  expect(screen.queryByRole("dialog", { name: /Save/ })).toBeNull();
  expect(toggleButtons()).toHaveLength(4);
  expect(pressedCount()).toBe(3);
  expect(screen.getByRole("button", { name: /Save favorite \(3\)/ })).toBeInTheDocument();

  // Drop cited Tangential Third M, keep uncited Fourth A -> d1, d2, d4 (3 kept)
  fireEvent.click(screen.getByRole("button", { name: "Toggle antrag.pdf for favorite" })); // 4
  fireEvent.click(screen.getByRole("button", { name: "Toggle melde.pdf for favorite" })); // 3 (drops d3)
  expect(pressedCount()).toBe(3);

  // Name + description Preview/edit
  const nameIn = screen.getByRole("textbox", { name: "Favorite bucket name" });
  fireEvent.change(nameIn, { target: { value: "Citizenship proof only" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview / edit" }));
  const ta = screen.getByRole("textbox", { name: "Favorite description (answer)" });
  expect(ta).toHaveValue(ANSWER_TEXT);
  fireEvent.change(ta, { target: { value: "Custom answer description." } });

  fireEvent.click(screen.getByRole("button", { name: /Save favorite \(3\)/ }));
  let favs = getFavoriteBuckets();
  expect(favs).toHaveLength(1);
  expect(favs[0].docIds).toEqual(["d1", "d2", "d4"]);
  expect(favs[0].title).toBe("Citizenship proof only");
  expect(favs[0].description).toBe("Custom answer description.");

  // Post-save kept-only: Third M not shown in main grid; Show all reveals it; Hide hides again.
  expect(screen.queryByRole("button", { name: "Inspect melde.pdf" })).toBeNull();
  expect(screen.getByRole("button", { name: "Inspect antrag.pdf" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Show all 4" }));
  expect(screen.getByText(/Not in favorite/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Inspect melde.pdf" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Hide non-kept" }));
  expect(screen.queryByRole("button", { name: "Inspect melde.pdf" })).toBeNull();

  // Answer toggle shows description
  fireEvent.click(screen.getByRole("button", { name: "Answer" }));
  expect(screen.getByText("Custom answer description.")).toBeInTheDocument();

  // Edit favorite updates in place (no duplicate) and Undo restores prior title.
  fireEvent.click(screen.getByRole("button", { name: "Edit" }));
  const nameIn2 = screen.getByRole("textbox", { name: "Favorite bucket name" });
  fireEvent.change(nameIn2, { target: { value: "Renamed after save" } });
  fireEvent.click(screen.getByRole("button", { name: /Save favorite \(3\)/ }));
  favs = getFavoriteBuckets();
  expect(favs).toHaveLength(1);
  expect(favs[0].title).toBe("Renamed after save");
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(getFavoriteBuckets()[0].title).toBe("Citizenship proof only");
});

test("DocumentBucket Cancel does not save and create Undo removes favorite", () => {
  render(<DocumentBucket citations={CS} title="T" question="When?" answer={ANSWER_TEXT} />);
  fireEvent.click(screen.getByRole("button", { name: "Favorite" }));
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(getFavoriteBuckets()).toHaveLength(0);
  expect(screen.getByRole("button", { name: "Favorite" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Favorite" }));
  fireEvent.click(screen.getByRole("button", { name: /Save favorite \(3\)/ }));
  expect(getFavoriteBuckets()).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(getFavoriteBuckets()).toHaveLength(0);
});

test("AdvancedChatFavorite inline source rows select cited subset and save with answer description", () => {
  render(<AdvancedChatFavorite citations={CS} question="When?" answer={ANSWER_TEXT} />);
  fireEvent.click(screen.getByRole("button", { name: "Favorite" }));
  const boxes = screen.getAllByRole("checkbox") as HTMLInputElement[];
  expect(boxes).toHaveLength(4);
  expect(boxes.filter((b) => b.checked)).toHaveLength(3);

  // Uncheck first -> 2 sources saved
  fireEvent.click(boxes[0]);
  fireEvent.click(screen.getByRole("button", { name: /Save favorite \(2\)/ }));
  const favs = getFavoriteBuckets();
  expect(favs).toHaveLength(1);
  expect(favs[0].docIds).toHaveLength(2);
  expect(favs[0].description).toBe(ANSWER_TEXT);
  expect(document.querySelector(".fav-adv-saved-line")?.textContent).toContain("2 of 4");
});
