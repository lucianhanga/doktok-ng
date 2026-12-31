import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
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

test("DocumentBucket R2: Relevant tab default, All sources checkboxes, single named save & Update with Undo", () => {
  render(
    <DocumentBucket
      citations={CS}
      title="fallback"
      question="When did Viviana become a German citizen, and what proves it?"
      answer={ANSWER_TEXT}
      messageId="msg-fav-r2"
    />,
  );
  const bucket = screen.getByRole("group", { name: /Document bucket:/ });

  // Default Relevant tab shows cited sources only (d1, d2, d3); uncited d4 is hidden.
  expect(within(bucket).getByRole("tab", { name: "Relevant (3)" })).toHaveAttribute("aria-selected", "true");
  expect(within(bucket).getByRole("tab", { name: "All sources (4)" })).toHaveAttribute("aria-selected", "false");
  expect(screen.getByRole("button", { name: "Inspect urkunde.pdf" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Inspect antrag.pdf" })).toBeNull();

  // Exactly ONE favorite save button and an editable name input; no separate header Favorite button.
  expect(within(bucket).queryByRole("button", { name: "Favorite" })).toBeNull();
  expect(within(bucket).getAllByRole("button", { name: /^(Save|Update) favorite/ })).toHaveLength(1);

  // Switch to All sources: cited pre-ticked, uncited unticked; tick d4 and untick d3.
  fireEvent.click(within(bucket).getByRole("tab", { name: "All sources (4)" }));
  const boxes = within(bucket).getAllByRole("checkbox") as HTMLInputElement[];
  expect(boxes).toHaveLength(4);
  expect((within(bucket).getByRole("checkbox", { name: "Include urkunde.pdf" }) as HTMLInputElement).checked).toBe(true);
  expect((within(bucket).getByRole("checkbox", { name: "Include best.pdf" }) as HTMLInputElement).checked).toBe(true);
  expect((within(bucket).getByRole("checkbox", { name: "Include melde.pdf" }) as HTMLInputElement).checked).toBe(true);
  expect((within(bucket).getByRole("checkbox", { name: "Include antrag.pdf" }) as HTMLInputElement).checked).toBe(false);
  fireEvent.click(within(bucket).getByRole("checkbox", { name: "Include antrag.pdf" }));
  fireEvent.click(within(bucket).getByRole("checkbox", { name: "Include melde.pdf" }));

  const nameIn = within(bucket).getByRole("textbox", { name: "Favorite name" });
  fireEvent.change(nameIn, { target: { value: "Citizenship proof only" } });
  fireEvent.click(within(bucket).getByRole("button", { name: "Save favorite (3)" }));

  let favs = getFavoriteBuckets();
  expect(favs).toHaveLength(1);
  expect(favs[0].docIds).toEqual(["d1", "d2", "d4"]);
  expect(favs[0].title).toBe("Citizenship proof only");
  expect(favs[0].description).toContain("14 March 2019");

  // After save: still ONE favorite action button, now Update favorite (3); Undo removes favorite.
  expect(within(bucket).getByRole("button", { name: "Update favorite (3)" })).toBeInTheDocument();
  expect(within(bucket).getAllByRole("button", { name: /^(Save|Update) favorite/ })).toHaveLength(1);

  // Update favorite title via same name field
  fireEvent.change(within(bucket).getByRole("textbox", { name: "Favorite name" }), {
    target: { value: "Renamed after save" },
  });
  fireEvent.click(within(bucket).getByRole("button", { name: "Update favorite (3)" }));
  favs = getFavoriteBuckets();
  expect(favs).toHaveLength(1);
  expect(favs[0].title).toBe("Renamed after save");

  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(getFavoriteBuckets()[0].title).toBe("Citizenship proof only");
});

test("DocumentBucket R2 Unstar removes favorite with Undo restore", () => {
  render(<DocumentBucket citations={CS} title="T" question="When?" answer={ANSWER_TEXT} />);
  fireEvent.click(screen.getByRole("button", { name: "Save favorite (3)" }));
  expect(getFavoriteBuckets()).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Unstar" }));
  expect(getFavoriteBuckets()).toHaveLength(0);
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(getFavoriteBuckets()).toHaveLength(1);
});

test("AdvancedChatFavorite inline source rows select cited subset and save with answer description", () => {
  render(<AdvancedChatFavorite citations={CS} question="When?" answer={ANSWER_TEXT} />);
  fireEvent.click(screen.getByRole("button", { name: "Favorite" }));
  const boxes = screen.getAllByRole("checkbox") as HTMLInputElement[];
  expect(boxes).toHaveLength(4);
  expect(boxes.filter((b) => b.checked)).toHaveLength(3);

  fireEvent.click(boxes[0]);
  fireEvent.click(screen.getByRole("button", { name: /Save favorite \(2\)/ }));
  const favs = getFavoriteBuckets();
  expect(favs).toHaveLength(1);
  expect(favs[0].docIds).toHaveLength(2);
  expect(favs[0].description).toBe(ANSWER_TEXT);
  expect(document.querySelector(".fav-adv-saved-line")?.textContent).toContain("2 of 4");
});
