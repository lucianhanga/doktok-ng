import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { ThumbTagStack, sortSpecificFirst } from "./ThumbTagStack";

const TAGS = [
  { id: "broad", name: "lucian", color: "blue" },
  { id: "spec1", name: "steuer 2024", color: "green" },
  { id: "spec2", name: "lohn luci", color: "teal" },
  { id: "mid", name: "allianz", color: "violet" },
];
const COUNTS = { broad: 544, spec1: 172, spec2: 82, mid: 464 };

afterEach(() => vi.restoreAllMocks());

test("sortSpecificFirst orders by fewest docs ascending then name", () => {
  const out = sortSpecificFirst(TAGS, COUNTS).map((t) => t.name);
  expect(out).toEqual(["lohn luci", "steuer 2024", "allianz", "lucian"]);
});

test("default small/medium cap is 3 tags and badges use the unified neutral soft-square style", () => {
  render(<ThumbTagStack tags={TAGS} docCounts={COUNTS} />);
  const stack = screen.getByTestId("thumb-tag-stack");
  expect(stack.getAttribute("data-max")).toBe("3");
  expect(screen.getByRole("button", { name: "Show 1 more tags" })).toBeInTheDocument();
  const chip = within(stack).getAllByRole("button", { name: /Filter by tag/ })[0] as HTMLElement;
  expect(chip.className).toContain("tag-chip");
  expect(chip.style.borderColor).toBe("var(--border-strong)");
  expect(chip.style.backgroundColor).toBe("var(--surface)");
});

test("small/medium thumbnail stack: data-max cap, +N opens popover with all tags, +N hidden when forceAll (large)", () => {
  const { rerender } = render(<ThumbTagStack tags={TAGS} docCounts={COUNTS} maxOnSmall={2} />);
  const stack = screen.getByTestId("thumb-tag-stack");
  expect(stack.getAttribute("data-max")).toBe("2");
  expect(within(stack).getAllByRole("button", { name: /Filter by tag/ })).toHaveLength(4);
  expect(screen.getByRole("button", { name: "Show 2 more tags" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Show 2 more tags" }));
  const pop = screen.getByRole("dialog", { name: "All tags on document" });
  expect(within(pop).getAllByRole("button", { name: /Filter by tag/ })).toHaveLength(4);
  fireEvent.click(screen.getByRole("button", { name: "Close tags list" }));
  expect(screen.queryByRole("dialog")).toBeNull();

  rerender(<ThumbTagStack tags={TAGS} docCounts={COUNTS} forceAll />);
  const stackL = screen.getByTestId("thumb-tag-stack");
  expect(stackL.className).toContain("thumb-tstack-all");
  expect(screen.queryByRole("button", { name: /more tags/ })).toBeNull();
  expect(stackL.querySelectorAll(".tbs-slot")).toHaveLength(4);
});

test("clicking a badge filters by that tag and never bubbles to card open", () => {
  const onTagClick = vi.fn();
  const onCardOpen = vi.fn();
  render(
    <div onClick={onCardOpen}>
      <ThumbTagStack tags={TAGS} docCounts={COUNTS} maxOnSmall={2} onTagClick={onTagClick} />
    </div>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Filter by tag lohn luci" }));
  expect(onTagClick).toHaveBeenCalledWith("spec2");
  expect(onCardOpen).not.toHaveBeenCalled();

  // From +N popover too
  fireEvent.click(screen.getByRole("button", { name: "Show 2 more tags" }));
  const pop2 = screen.getByRole("dialog", { name: "All tags on document" });
  fireEvent.click(within(pop2).getByRole("button", { name: "Filter by tag lucian" }));
  expect(onTagClick).toHaveBeenLastCalledWith("broad");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(onCardOpen).not.toHaveBeenCalled();
});
